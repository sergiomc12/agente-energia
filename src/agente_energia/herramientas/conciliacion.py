"""Conciliación de los medidores contra la factura, y ganancia de un medidor padre frente a sus hijos.

Criterio de producto: **el consumo que manda es el medido por el sistema**, no el de la factura. Medidor y factura
nunca coinciden al 100 %, y al cliente le sirve conocer la diferencia para revisarla con su proveedor. Este módulo no
corrige ninguna lectura ni la sustituye por la factura.

En la práctica un medidor puede estar mal escalado (relación de transformador de corriente mal programada, una rama en
paralelo sin medir...). El total del local no se da por la suma de los medidores: se contrasta con la factura y, cuando
la diferencia es grande y estable, se estima un factor de escala por medidor como HIPÓTESIS que la explica, declarada
como estimada y con su causa probable sin verificar.

Dos fuentes de evidencia independientes:
- `conciliar`: compara la energía (o la demanda) mensual de los medidores de entrada con la de la factura.
- `estimar_ganancia_padre`: mide cuánto de la variación de los hijos aparece en el medidor padre. Un padre bien
  calibrado responde con ganancia 1; uno que marca la mitad, con ganancia 0,5. No usa la factura.
"""

import itertools
import math
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import pandas as pd

from agente_energia.cadencia import inferir_cadencia
from agente_energia.errores import ErrorDatos

TOLERANCIA_CONSISTENTE_PCT = 3.0
TOLERANCIA_RESIDUAL_PCT = 5.0
MIN_MESES = 3
CONDICION_AVISO = 30.0
CONDICION_MAXIMA = 100.0
RIDGE_RELATIVO = 1e-4  # empuje débil hacia factor 1: estabiliza sin sesgar cuando los datos son buenos
PREFERENCIA_SIMPLE = 1.25  # se prefiere el modelo más simple si no es claramente peor
MARGEN_SIMPLE_PCT = 0.2
MEJORA_POR_MEDIDOR = 0.75  # el ajuste libre debe bajar el error al menos un 25 % ...
MEJORA_POR_MEDIDOR_PUNTOS = 1.0  # ... y al menos un punto porcentual
MESES_EXTRA_POR_MEDIDOR = 2  # el ajuste libre exige k + 2 meses (k = número de medidores)
FACTOR_PERDIDAS_PLAUSIBLE = (0.95, 1.15)
VECES_RESIDUO_ATIPICO = 2.5  # un mes se aparta más de 2,5 veces la tolerancia: atípico
DIFERENCIA_FACTORES_AMBIGUA = 0.2
TOLERANCIA_TC = 0.04
MAX_RELACIONES_TC = 12  # un local tiene unas pocas; más es ruido y las parejas crecen con el cuadrado
FACTOR_PLAUSIBLE = (0.5, 3.0)
MIN_DIAS = 20
MIN_FILAS_POR_DIA = 4  # piso del número de lecturas por día; el mínimo real se adapta a la cadencia
FRACCION_FILAS_POR_DIA = 0.8
R2_MINIMO = 0.25
MARGEN_CONSISTENTE = 0.10  # «consistente» exige que todo el intervalo de confianza esté en 1 +/- este margen
MIN_DIAS_ABSOLUTO = 5  # con menos días la regresión no tiene grados de libertad, se pida lo que se pida
REZAGOS_MINIMOS = 7  # error estándar robusto (Newey-West): al menos una semana, por el ciclo semanal
MIN_DIAS_EFECTIVOS = 10  # días independientes equivalentes necesarios para afirmar algo (simulado: ver AGENTS.md)
MAX_AUTOCORRELACION = 0.95


@dataclass(frozen=True)
class ModeloConciliacion:
    nombre: str
    factores: dict[str, float]
    error_medio_pct: float
    variacion_pct: float
    error_validacion_pct: float  # dejando un mes fuera cada vez


@dataclass(frozen=True)
class ResultadoConciliacion:
    estado: Literal["consistente", "con_factor", "no_determinable"]
    elegido: ModeloConciliacion
    alternativas: tuple[ModeloConciliacion, ...]
    causas_probables: tuple[str, ...]
    advertencias: tuple[str, ...]
    meses_usados: tuple[str, ...] = ()
    meses_descartados: tuple[str, ...] = ()
    residuos_pct: dict[str, float] = field(default_factory=dict)  # por mes, con el modelo elegido (con signo)


@dataclass(frozen=True)
class GananciaPadre:
    ganancia: float
    error_estandar: float
    r2: float
    n_dias: int
    factor_padre: float  # 1 / ganancia, solo cuando el padre marca de menos; NaN en otro caso
    interpretacion: Literal["consistente", "padre_subestima", "padre_mayor_que_hijos", "no_determinable"]
    motivo: str = ""
    n_efectivo: float = float("nan")  # días independientes equivalentes (descontada la autocorrelación)


def _ajustar_no_negativo(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Mínimos cuadrados con factores >= 0 y un empuje débil hacia 1 (conjunto activo; pocos medidores)."""
    k = x.shape[1]
    activo = list(range(k))
    ridge = RIDGE_RELATIVO * float(np.mean(np.einsum("ij,ij->j", x, x)))
    while True:
        xa = x[:, activo]
        factores = np.linalg.solve(xa.T @ xa + ridge * np.eye(len(activo)), xa.T @ y + ridge * np.ones(len(activo)))
        if (factores >= 0).all() or len(activo) == 1:
            break
        activo.pop(int(np.argmin(factores)))
    completo = np.zeros(k)
    completo[activo] = np.clip(factores, 0, None)
    return completo


def _ajustar_comun(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    suma = x.sum(axis=1)
    return np.full(x.shape[1], float(suma @ y / (suma @ suma)))


def _ajustar_solo(columna: int):
    """Modelo de un solo parámetro: solo el medidor `columna` está desviado y los demás valen 1."""

    def ajustar(x: np.ndarray, y: np.ndarray) -> np.ndarray:
        resto = np.delete(np.arange(x.shape[1]), columna)
        denominador = float(x[:, columna] @ x[:, columna])
        factor = float(x[:, columna] @ (y - x[:, resto].sum(axis=1)) / denominador) if denominador > 0 else 1.0
        factores = np.ones(x.shape[1])
        factores[columna] = max(factor, 0.0)
        return factores

    return ajustar


def _errores_pct(y: np.ndarray, prediccion: np.ndarray) -> np.ndarray:
    return 100 * np.abs(prediccion / y - 1)


def _evaluar(nombre: str, columnas: list[str], x: np.ndarray, y: np.ndarray, ajustar) -> ModeloConciliacion:
    factores = ajustar(x, y)
    razon = y / (x @ factores)
    validacion = []
    for i in range(len(y)):
        resto = np.arange(len(y)) != i
        validacion.append(_errores_pct(y[i : i + 1], x[i : i + 1] @ ajustar(x[resto], y[resto]))[0])
    return ModeloConciliacion(
        nombre=nombre,
        factores={c: round(float(f), 4) for c, f in zip(columnas, factores, strict=True)},
        error_medio_pct=float(_errores_pct(y, x @ factores).mean()),
        variacion_pct=float(100 * np.std(razon, ddof=1) / np.mean(razon)) if len(y) > 1 else 0.0,
        error_validacion_pct=float(np.mean(validacion)),
    )


def _causas(factores: dict[str, float], relaciones_tc: tuple[float, ...], tolerancia_pct: float) -> tuple[str, ...]:
    causas = []
    for punto, f in factores.items():
        if abs(f - 1) * 100 <= tolerancia_pct:
            continue
        for instalada, programada in itertools.permutations(relaciones_tc[:MAX_RELACIONES_TC], 2):
            if abs(f - instalada / programada) / (instalada / programada) <= TOLERANCIA_TC:
                causas.append(
                    f"{punto}: el factor {f:.2f} coincide con la razón {instalada:g}/{programada:g} entre "
                    f"relaciones de transformador de corriente (instalada {instalada:g}/5 y programada "
                    f"{programada:g}/5 en el analizador)."
                )
        if 1.8 <= f <= 2.2:
            causas.append(
                f"{punto}: el factor {f:.2f} sugiere que marca la mitad (relación de TC a la mitad o una rama "
                "en paralelo sin medir)."
            )
        elif abs(f - math.sqrt(3)) <= 0.08:
            causas.append(f"{punto}: el factor {f:.2f} se parece a raíz(3): ¿tensión de fase en lugar de línea?")
        elif 1.0 < f <= 1.06:
            causas.append(f"{punto}: el factor {f:.2f} es pequeño y compatible con pérdidas de transformador o de red.")
        elif f < 0.9:
            causas.append(
                f"{punto}: el factor {f:.2f} indica que marca de más (relación de TC mayor que la instalada o "
                "carga contada dos veces)."
            )
    return tuple(causas) or (
        ("El factor no coincide con ninguna causa conocida: confirmar la configuración del analizador.",)
        if any(abs(f - 1) * 100 > tolerancia_pct for f in factores.values())
        else ()
    )


def _avisos_de_plausibilidad(factores: dict[str, float], origen: str = "El factor") -> list[str]:
    """Un factor muy lejos de 1 casi nunca es una calibración: suele ser topología equivocada o carga sin medir."""
    avisos = []
    for punto, f in factores.items():
        if f < FACTOR_PLAUSIBLE[0]:
            avisos.append(
                f"{origen} de {punto} ({f:.2f}) es implausible: lo más probable es que su carga ya está dentro de "
                "otro medidor (topología equivocada: no sumarlo aparte)."
            )
        elif f > FACTOR_PLAUSIBLE[1]:
            avisos.append(
                f"{origen} de {punto} ({f:.2f}) es implausible: sugiere mucha carga sin medir o un error de unidades."
            )
    return avisos


def _avisos_del_ajuste_libre(libre: ModeloConciliacion | None, elegido: ModeloConciliacion) -> list[str]:
    """Si el ajuste libre reproduce mejor la factura que el modelo elegido pero con factores implausibles, avisar.

    Un modelo simple puede ganar por parsimonia y ocultar que un medidor no debería sumarse aparte.
    """
    if libre is None or libre is elegido or libre.error_validacion_pct >= elegido.error_validacion_pct:
        return []
    return _avisos_de_plausibilidad(
        libre.factores, "El factor del ajuste libre por medidor, que reproduce mejor la factura,"
    )


def _validar_factor_perdidas(factor_perdidas: float) -> None:
    minimo, maximo = FACTOR_PERDIDAS_PLAUSIBLE
    if not (math.isfinite(factor_perdidas) and minimo <= factor_perdidas <= maximo):
        raise ErrorDatos(
            f"ERROR: factor_perdidas={factor_perdidas} fuera del rango plausible {minimo}-{maximo}.\n"
            "WHY: la factura cuenta de más solo las pérdidas de la red (típicamente 1-2 %); un valor lejano "
            "se tragaría un error de calibración y lo presentaría como pérdidas.\n"
            "FIX: pasar el cociente real entre factura y medidor del cliente (p. ej. 1.02), o 1.0 si no se conoce."
        )


def _alinear(entradas: pd.DataFrame, referencia: pd.Series) -> tuple[pd.DataFrame, tuple[str, ...]]:
    """Meses con todos los medidores y la factura, y los meses descartados por faltar algún dato."""
    todos = entradas.index.union(referencia.index)
    meses = entradas.index.intersection(referencia.index)
    datos = pd.concat([entradas.loc[meses], referencia.loc[meses].rename("__ref__")], axis=1).dropna()
    descartados = tuple(str(m) for m in todos if m not in datos.index)
    return datos, descartados


def _error_sin_modelo(x: np.ndarray, y: np.ndarray) -> float:
    """Mejor error medio entre «sin factores» y «factor común» (para comparar alineaciones de la factura)."""
    suma = x.sum(axis=1)
    return float(min(_errores_pct(y, suma).mean(), _errores_pct(y, suma * float(suma @ y / (suma @ suma))).mean()))


def _aviso_desfase(
    entradas: pd.DataFrame, referencia: pd.Series, factor_perdidas: float, error_alineado: float, tolerancia_pct: float
) -> str | None:
    """Avisa si la factura cuadra mucho mejor corrida un mes (periodo de facturación distinto del calendario)."""
    if error_alineado <= tolerancia_pct or not isinstance(referencia.index, pd.PeriodIndex):
        return None
    for paso in (-1, 1):
        datos, _ = _alinear(entradas, referencia.set_axis(referencia.index + paso))
        if len(datos) < MIN_MESES:
            continue
        x = datos[list(entradas.columns)].to_numpy(dtype=float)
        error = _error_sin_modelo(x, datos["__ref__"].to_numpy(dtype=float) / factor_perdidas)
        if error <= tolerancia_pct and error < error_alineado / 2:
            lado = "del mes siguiente" if paso < 0 else "del mes anterior"
            return (
                f"Posible desfase de un mes: la factura cuadra con los medidores ({error:.1f} % de error) si se "
                f"toma {lado}, y mucho peor sin corrimiento ({error_alineado:.1f} %). Revisar el periodo de "
                "facturación y las fechas de lectura."
            )
    return None


def _avisos_de_residuos(residuos: dict[str, float], tolerancia_pct: float) -> list[str]:
    return [
        f"El mes {mes} es atípico: el modelo se aparta {r:+.1f} % de la factura (más de "
        f"{VECES_RESIDUO_ATIPICO * tolerancia_pct:.1f} %). Revisar si ese mes incluye otro cargo o periodo."
        for mes, r in residuos.items()
        if abs(r) > VECES_RESIDUO_ATIPICO * tolerancia_pct
    ]


def _elegir_modelo(
    comun: ModeloConciliacion,
    solos: list[ModeloConciliacion],
    por_medidor: ModeloConciliacion | None,
) -> tuple[ModeloConciliacion, list[ModeloConciliacion]]:
    """El modelo más simple que cuadra, y los de un parámetro que ajustan casi igual (explicaciones rivales)."""
    uno = [comun, *solos]
    mejor = min(uno, key=lambda m: m.error_validacion_pct)
    margen = mejor.error_validacion_pct * PREFERENCIA_SIMPLE + MARGEN_SIMPLE_PCT
    rivales = [m for m in uno if m.error_validacion_pct <= margen]
    if comun in rivales:
        mejor = comun
    if (
        por_medidor is not None
        and por_medidor.error_validacion_pct <= MEJORA_POR_MEDIDOR * mejor.error_validacion_pct
        and mejor.error_validacion_pct - por_medidor.error_validacion_pct >= MEJORA_POR_MEDIDOR_PUNTOS
    ):
        mejor = por_medidor
    return mejor, rivales


def _aviso_ambiguedad(rivales: list[ModeloConciliacion]) -> str | None:
    if len(rivales) < 2:
        return None
    nombres = list(rivales[0].factores)
    distintos = any(
        abs(a.factores[c] - b.factores[c]) > DIFERENCIA_FACTORES_AMBIGUA
        for a, b in itertools.combinations(rivales, 2)
        for c in nombres
    )
    if not distintos:
        return None
    return (
        "Hay varias explicaciones que ajustan igual de bien ("
        + ", ".join(m.nombre for m in rivales)
        + ") con factores distintos: con estos datos no se puede decir qué medidor está desviado."
    )


def conciliar(
    entradas: pd.DataFrame,
    referencia: pd.Series,
    *,
    factor_perdidas: float = 1.0,
    relaciones_tc: tuple[float, ...] = (),
    tolerancia_pct: float = TOLERANCIA_CONSISTENTE_PCT,
    residual_max_pct: float = TOLERANCIA_RESIDUAL_PCT,
) -> ResultadoConciliacion:
    """Estima un factor de escala por medidor para que la suma ponderada reproduzca la factura.

    `entradas`: columnas = medidores que se suman para dar el total (los de entrada, sin contar dos veces
    uno aguas abajo de otro); filas = meses. `referencia`: factura de los mismos meses (misma magnitud).
    `factor_perdidas`: lo que la factura cuenta de más frente al medidor del cliente (p. ej. 1,02); se
    exige entre 0,95 y 1,15. Se comparan modelos de menos a más parámetros con validación dejando un mes fuera
    (sin factores, factor común, un solo medidor desviado y, si hay meses de sobra, un factor por medidor) y
    se elige el más simple que cuadra.
    """
    _validar_factor_perdidas(factor_perdidas)
    if (referencia <= 0).any():
        raise ErrorDatos(
            "ERROR: la factura de referencia tiene valores no positivos.\n"
            "WHY: no se puede comparar un medidor con una factura en cero o negativa.\n"
            "FIX: pasar solo los meses con factura válida."
        )
    datos, descartados = _alinear(entradas, referencia)
    columnas = list(entradas.columns)
    if len(datos) == 0:
        raise ErrorDatos(
            "ERROR: los medidores y la factura no comparten ningún mes con datos completos.\n"
            "WHY: sin meses en común no se puede conciliar.\n"
            "FIX: revisar que ambos usen el mismo periodo (AAAA-MM) y que no falte ningún medidor."
        )
    avisos: list[str] = []
    if descartados:
        avisos.append(f"Meses descartados por faltar algún medidor o la factura: {', '.join(descartados)}.")
    x = datos[columnas].to_numpy(dtype=float)
    y = datos["__ref__"].to_numpy(dtype=float) / factor_perdidas
    usados = tuple(str(m) for m in datos.index)
    avisos += _avisos_de_medidores_sin_energia(columnas, x)
    sin_factores = _evaluar("sin factores", columnas, x, y, lambda a, b: np.ones(a.shape[1]))
    if len(datos) < MIN_MESES:
        avisos.append(f"Solo hay {len(datos)} meses en común y se necesitan al menos {MIN_MESES} para conciliar.")
        return ResultadoConciliacion(
            "no_determinable", sin_factores, (sin_factores,), (), tuple(avisos), usados, descartados
        )

    comun = _evaluar("factor común", columnas, x, y, _ajustar_comun)
    solos = (
        [_evaluar(f"solo {c} desviado", columnas, x, y, _ajustar_solo(i)) for i, c in enumerate(columnas)]
        if len(columnas) > 1
        else []
    )
    por_medidor, avisos_condicion = _modelo_por_medidor(columnas, x, y, len(datos))
    modelos = [sin_factores, comun, *solos, *([por_medidor] if por_medidor else [])]
    avisos += avisos_condicion

    mejor, rivales = _elegir_modelo(comun, solos, por_medidor)
    error_alineado = _error_sin_modelo(x, y)
    desfase = _aviso_desfase(entradas, referencia, factor_perdidas, error_alineado, tolerancia_pct)
    if sin_factores.error_validacion_pct <= tolerancia_pct:
        elegido, estado = sin_factores, "consistente"
    else:
        elegido = mejor
        estado = "con_factor" if mejor.error_validacion_pct <= residual_max_pct else "no_determinable"
    residuos = _residuos_pct(elegido, columnas, x, y, usados)
    avisos += _avisos_de_residuos(residuos, tolerancia_pct)
    avisos += [a for a in (desfase, _aviso_ambiguedad(rivales) if estado != "consistente" else None) if a]
    causas: tuple[str, ...] = ()
    if estado == "con_factor":
        causas = _causas(elegido.factores, relaciones_tc, tolerancia_pct)
        avisos += _avisos_de_plausibilidad(elegido.factores)
        avisos += _avisos_del_ajuste_libre(por_medidor, elegido)
        avisos.append(
            f"El factor sale solo de {len(datos)} meses de una magnitud: su incertidumbre real es mayor que el "
            f"error de validación ({elegido.error_validacion_pct:.1f} %), que solo mide la consistencia mensual. "
            "Contrastarlo con otra magnitud (demanda máxima, participación en punta) antes de usarlo para dinero."
        )
    elif estado == "no_determinable":
        avisos.append(
            "Ningún modelo reproduce la factura dentro de la tolerancia: faltan medidores o hay otro problema."
        )
    return ResultadoConciliacion(estado, elegido, tuple(modelos), causas, tuple(avisos), usados, descartados, residuos)


def _avisos_de_medidores_sin_energia(columnas: list[str], x: np.ndarray) -> list[str]:
    muertos = [c for c, norma in zip(columnas, np.linalg.norm(x, axis=0), strict=True) if norma == 0]
    if not muertos:
        return []
    return [
        f"Medidor sin energía en todos los meses: {', '.join(map(str, muertos))} (¿contador congelado o "
        "desconectado?). No aporta nada al ajuste, no se le puede estimar un factor y queda fuera del ajuste "
        "libre por medidor."
    ]


def _modelo_por_medidor(
    columnas: list[str], x: np.ndarray, y: np.ndarray, n_meses: int
) -> tuple[ModeloConciliacion | None, list[str]]:
    """Ajuste libre de un factor por medidor, solo con meses de sobra y medidores distinguibles."""
    k = len(columnas)
    if k < 2 or (np.linalg.norm(x, axis=0) == 0).any():  # sin energía: ver _avisos_de_medidores_sin_energia
        return None, []
    if n_meses < k + MESES_EXTRA_POR_MEDIDOR:
        return None, [
            f"Con {n_meses} meses y {k} medidores no se estima un factor por cada uno "
            f"(se necesitan al menos {k + MESES_EXTRA_POR_MEDIDOR}): se sobreajustaría."
        ]
    condicion = float(np.linalg.cond(x / np.linalg.norm(x, axis=0)))
    if condicion > CONDICION_MAXIMA:
        return None, [
            "Los medidores son prácticamente colineales: solo se puede estimar un factor común, no uno por medidor."
        ]
    modelo = _evaluar("factor por medidor", columnas, x, y, _ajustar_no_negativo)
    avisos = []
    if condicion > CONDICION_AVISO:
        avisos.append(
            f"Los medidores varían casi a la par (condición {condicion:.0f}): "
            "los factores individuales son poco precisos."
        )
    return modelo, avisos


def _residuos_pct(
    modelo: ModeloConciliacion, columnas: list[str], x: np.ndarray, y: np.ndarray, meses: tuple[str, ...]
) -> dict[str, float]:
    factores = np.array([modelo.factores[c] for c in columnas])
    return {mes: float(100 * ((x[i] @ factores) / y[i] - 1)) for i, mes in enumerate(meses)}


def _sin_resultado(n: int, motivo: str) -> GananciaPadre:
    nan = float("nan")
    return GananciaPadre(nan, nan, nan, n, nan, "no_determinable", motivo)


def _exigir_puntos_y_columna(df: pd.DataFrame, padre: str, hijos: list[str], columna: str) -> None:
    repetidos = sorted({h for h in hijos if hijos.count(h) > 1})
    if not hijos or padre in hijos or repetidos:
        if not hijos:
            problema = "la lista de hijos está vacía"
        elif padre in hijos:
            problema = f"el padre {padre!r} figura entre sus hijos"
        else:
            problema = f"hay hijos repetidos: {repetidos}"
        raise ErrorDatos(
            f"ERROR: {problema}.\n"
            "WHY: un hijo repetido cuenta doble y el padre entre sus hijos se compararía consigo mismo: la "
            "ganancia saldría falsa sin ningún aviso.\n"
            "FIX: pasar el padre y, aparte, una lista de hijos distintos y no vacía."
        )
    if columna not in df.columns:
        raise ErrorDatos(
            f"ERROR: no existe la columna '{columna}'.\n"
            "WHY: sin ella no se puede medir la respuesta del padre.\n"
            f"FIX: usar una de las columnas existentes, por ejemplo: {sorted(df.columns)[:6]}."
        )
    existentes = set(df["punto"])
    faltan = [p for p in [padre, *hijos] if p not in existentes]
    if faltan:
        raise ErrorDatos(
            f"ERROR: no existen los puntos {faltan}.\n"
            "WHY: sin el padre y todos sus hijos no se puede comparar su respuesta.\n"
            f"FIX: usar nombres de punto existentes, por ejemplo: {sorted(existentes)[:5]}."
        )


def _minimo_lecturas_por_dia(ts: pd.Series, horas: tuple[int, int]) -> int:
    """Lecturas que debe tener un medidor en la ventana de un día: 80 % de las esperadas según SU cadencia."""
    cadencia = inferir_cadencia(ts) if ts.nunique() > 1 else 1.0
    esperadas = (horas[1] - horas[0]) * 60 / cadencia
    return max(MIN_FILAS_POR_DIA, round(FRACCION_FILAS_POR_DIA * esperadas))


def _medias_diarias(df: pd.DataFrame, padre: str, hijos: list[str], horas: tuple[int, int], columna: str):
    """Media diaria de cada medidor en la ventana horaria, solo de días en que TODOS tienen lecturas suficientes.

    Cada medidor promedia sus propias lecturas (no se descartan filas porque otro medidor no tenga lectura en ese
    minuto: con analizadores que muestrean a ~62 s eso eliminaría casi todo) y su mínimo depende de su cadencia.
    Devuelve (medias, mínimo del padre) o None si no hay ninguna lectura.
    """
    columnas = [padre, *hijos]
    sub = df[df["punto"].isin(columnas)]
    ancho = sub.pivot_table(index="ts", columns="punto", values=columna, aggfunc="mean")
    if ancho.empty:
        return None
    ancho = ancho.reindex(columns=columnas)
    ventana = ancho[(ancho.index.hour >= horas[0]) & (ancho.index.hour < horas[1])]
    minimos = {c: _minimo_lecturas_por_dia(sub.loc[sub["punto"] == c, "ts"], horas) for c in columnas}
    dia = ventana.index.normalize()
    lecturas = ventana.groupby(dia).count()
    suficientes = pd.concat([lecturas[c] >= minimos[c] for c in columnas], axis=1).all(axis=1)
    return ventana.groupby(dia).mean()[suficientes], minimos[padre]


def estimar_ganancia_padre(
    df: pd.DataFrame,
    padre: str,
    hijos: list[str],
    *,
    horas: tuple[int, int] = (11, 20),
    columna: str = "kw",
    min_dias: int = MIN_DIAS,
) -> GananciaPadre:
    """Ganancia del medidor padre frente a la suma de sus hijos, con medias diarias en una ventana plana.

    Regresión `padre = ganancia x suma(hijos) + constante` sobre las medias diarias de la ventana horaria.
    La carga sin medir que no varíe junto con los hijos no sesga la ganancia; solo añade ruido. Si la carga sin
    medir varía a la par que los hijos (p. ej. por el horario comercial), la ganancia queda sesgada.

    Se decide con el intervalo de confianza (ganancia ± el valor crítico de Student por el error estándar robusto:
    ~2 con muchos días independientes, más con pocos): «consistente» si TODO el
    intervalo queda en 1 +/- 0,10; «padre_subestima» si queda por debajo de 0,90; «padre_mayor_que_hijos» si
    queda por encima de 1,10 (puede ser carga sin medir: no implica mala calibración); en otro caso, o con
    datos degenerados, «no_determinable» con su `motivo`. El mínimo de lecturas por día se adapta a la cadencia.
    """
    _exigir_puntos_y_columna(df, padre, hijos, columna)
    min_dias = max(min_dias, MIN_DIAS_ABSOLUTO)
    medias = _medias_diarias(df, padre, hijos, horas, columna)
    if medias is None:
        return _sin_resultado(0, f"ninguno de los medidores tiene lecturas válidas de '{columna}'")
    diario, minimo = medias
    n = len(diario)
    if n < min_dias:
        return _sin_resultado(
            n,
            f"solo {n} días con lecturas suficientes en todos los medidores (el padre, al menos {minimo}); "
            f"se necesitan {min_dias}",
        )
    return _ganancia_diaria(diario[hijos].sum(axis=1).to_numpy(), diario[padre].to_numpy())


def _varianza_robusta(diseno: np.ndarray, residuos: np.ndarray) -> np.ndarray:
    """Covarianza de los coeficientes con errores estándar de Newey-West (robusta a la autocorrelación)."""
    n = len(residuos)
    rezagos = min(max(REZAGOS_MINIMOS, int(4 * (n / 100) ** (2 / 9))), n // 3)
    scores = diseno * residuos[:, None]
    medio = scores.T @ scores
    for j in range(1, rezagos + 1):
        gamma = scores[j:].T @ scores[:-j]
        medio += (1 - j / (rezagos + 1)) * (gamma + gamma.T)
    inversa = np.linalg.inv(diseno.T @ diseno)
    return inversa @ medio @ inversa * n / (n - 2)


def _valor_critico(grados: float) -> float:
    """Valor crítico de Student al 95 % (aproximación de Cornish-Fisher, buena para 3 o más grados de libertad)."""
    return 1.96 + 2.37 / grados + 2.8 / grados**2


def _ganancia_diaria(x: np.ndarray, y: np.ndarray) -> GananciaPadre:
    """Regresión `y = ganancia x + c` sobre medias diarias, con intervalo robusto a la autocorrelación.

    Los días de un local no son independientes (clima, semanas): con el error estándar ordinario un padre bien
    calibrado salía «descalibrado» hasta en el 13-18 % de las simulaciones. Se usa Newey-West, un valor crítico
    de Student con los días independientes equivalentes, y no se afirma nada si equivalen a muy pocos.
    """
    n = len(x)
    if np.ptp(x) <= 1e-9 * max(1.0, float(np.abs(x).mean())) or np.ptp(y) <= 1e-9 * max(1.0, float(np.abs(y).mean())):
        quien = "los hijos" if np.ptp(x) <= np.ptp(y) else "el padre"
        return _sin_resultado(n, f"{quien} no varía entre días: no hay con qué estimar la respuesta")
    diseno = np.column_stack([x, np.ones(n)])
    beta, *_ = np.linalg.lstsq(diseno, y, rcond=None)
    residuos = y - diseno @ beta
    suma_cuadrados = float(residuos @ residuos)
    error = math.sqrt(max(float(_varianza_robusta(diseno, residuos)[0, 0]), 0.0))
    r2 = 1 - suma_cuadrados / float(((y - y.mean()) ** 2).sum())
    rho = min(max(float(residuos[1:] @ residuos[:-1]) / suma_cuadrados, 0.0), MAX_AUTOCORRELACION)
    n_efectivo = n * (1 - rho) / (1 + rho)
    critico = _valor_critico(max(n_efectivo - 2, 3.0))
    ganancia = float(beta[0])
    if n_efectivo < MIN_DIAS_EFECTIVOS:
        interpretacion, motivo = (
            "no_determinable",
            f"los días no son independientes (autocorrelación {rho:.2f}): {n} días equivalen a ~{n_efectivo:.0f} "
            f"independientes y se necesitan {MIN_DIAS_EFECTIVOS}",
        )
    else:
        interpretacion, motivo = _interpretar(ganancia, error, r2, critico)
    factor_padre = 1 / ganancia if interpretacion == "padre_subestima" else float("nan")
    return GananciaPadre(ganancia, error, r2, n, factor_padre, interpretacion, motivo, n_efectivo)


def _interpretar(ganancia: float, error: float, r2: float, critico: float) -> tuple[str, str]:
    inferior, superior = ganancia - critico * error, ganancia + critico * error
    intervalo = f"intervalo de confianza {inferior:.2f} a {superior:.2f}"
    if r2 < R2_MINIMO or ganancia <= 0:
        return "no_determinable", f"el padre casi no responde a los hijos (R² {r2:.2f}, ganancia {ganancia:.2f})"
    if inferior >= 1 - MARGEN_CONSISTENTE and superior <= 1 + MARGEN_CONSISTENTE:
        return "consistente", f"{intervalo}, dentro de 1 +/- {MARGEN_CONSISTENTE:g}"
    if superior < 1 - MARGEN_CONSISTENTE:
        return "padre_subestima", f"{intervalo}, por debajo de {1 - MARGEN_CONSISTENTE:g}"
    if inferior > 1 + MARGEN_CONSISTENTE:
        return "padre_mayor_que_hijos", f"{intervalo}, por encima de {1 + MARGEN_CONSISTENTE:g}"
    return (
        "no_determinable",
        f"{intervalo}: incluye a la vez valores calibrados y descalibrados; faltan días o hay ruido",
    )
