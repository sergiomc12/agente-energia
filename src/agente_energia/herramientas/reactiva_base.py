"""Núcleo de F07: regla de cobro, energía por mes (incrementos de contador) y medidor de facturación virtual.

Convenciones (validadas con un solo local: son valores por defecto configurables, no verdades universales):
- La energía activa y la reactiva (inductiva y capacitiva) de cada mes salen de INCREMENTOS de contador
  (`energia_por_periodo`), nunca de último menos primero: un reinicio del contador no pierde la energía.
- Regla de cobro SUPUESTA, declarada en cada resultado: exceso = máx(0, inductiva - tan φ objetivo × activa) por
  mes, con el registro inductivo y SIN restarle la capacitiva (salvo `restar_capacitiva=True`). El objetivo por
  defecto es tan φ 0,30 (convención peruana vista en un local): confirmarlo con el recibo.
- Un mes es «completo» si las lecturas cubren al menos el 95 % de su duración; los incompletos se marcan y su
  exceso se proyecta aparte (`exceso_kvarh_mes_equivalente`), nunca se mezcla con los completos sin decirlo.
- Nada aquí conoce un local concreto: los puntos, la jerarquía y las capacidades los da quien llama.

La API pública es `herramientas/reactiva.py`; este módulo, `reactiva_banco.py` y `reactiva_simulador.py` son
sus piezas (separadas para que ninguna pase de 800 líneas).
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import pandas as pd

from agente_energia.errores import ErrorDatos
from agente_energia.formato import numero_es
from agente_energia.herramientas.energia import energia_por_periodo

TAN_PHI_OBJETIVO = 0.30
COBERTURA_MINIMA_PCT = 95.0  # un mes con menos cobertura es «incompleto»
FRACCION_CARGA_PROPIA = 0.20  # «con carga propia»: más del 20 % de la potencia máxima del propio equipo
TOLERANCIA_NEUTRO = 0.02  # |tan φ| por debajo de esto es una carga sin reactiva apreciable
FRACCION_MESETA = 0.50  # la meseta del banco usa las filas con al menos esta parte de su p99
UMBRAL_BANCO_ACTIVO_KVAR = 5.0  # por debajo, la diferencia hijos-padre no muestra un banco
USO_BAJO_PCT = 50.0  # un banco que opera a menos de esta parte de su capacidad «opera muy por debajo»
FRACCION_PENDIENTE_MINIMA = 0.05  # reactiva pendiente que importa: al menos 5 % de la capacidad (y 5 kvar)
MIN_LECTURAS_BANCO = 24
MIN_DIAS_BANCO = 2
TOLERANCIA_SERIE = 0.10  # el perfil instantáneo puede ampliarse hasta 10 % para cuadrar con el contador
AVISO_ESCALA_SERIE = 1.005
MIN_FILAS_SIMULACION = 10
EXCESO_DESPRECIABLE_KVARH = 1e-6
FRACCION_EXCESO_ALTA, FRACCION_EXCESO_MEDIA = 0.50, 0.20  # parte del inductivo que es exceso: severidad
TOLERANCIA_FLOTANTE = 1e-9
NAN = float("nan")
COLUMNAS_OBLIGATORIAS = ("ts", "punto", "kwh_adelante")
COLUMNAS_OPCIONALES = ("tablero", "kw", "kvar", "kvarh_adelante", "kvarh_atras")
Evidencia = dict[str, float | int | str]


def fallo(que: str, por_que: str, arreglo: str) -> ErrorDatos:
    return ErrorDatos(f"ERROR: {que}\nWHY: {por_que}\nFIX: {arreglo}")


def numero_valido(valor: object) -> bool:
    return not isinstance(valor, bool) and isinstance(valor, int | float) and math.isfinite(valor)


def como_lista(valor: str | Sequence[str]) -> list[str]:
    """Lista de nombres; un nombre suelto (str) cuenta como una lista de uno y no se parte en letras."""
    return [valor] if isinstance(valor, str) else list(valor)


def validar_tan_phi(valor: float) -> float:
    if not numero_valido(valor) or valor < 0:
        raise fallo(
            f"tan_phi_objetivo debe ser un número finito mayor o igual que 0 y llegó {valor!r}.",
            "el objetivo fija cuánta reactiva se tolera por kWh: uno negativo o no numérico no tiene sentido físico.",
            "usar el valor del recibo o del contrato (0,30 por defecto en el caso peruano visto).",
        )
    return float(valor)


def validar_kvar(valor: float, nombre: str, *, positivo: bool) -> float:
    if not numero_valido(valor) or valor < 0 or (positivo and valor == 0):
        exigencia = "mayor que 0" if positivo else "mayor o igual que 0"
        raise fallo(
            f"{nombre} debe ser un número finito {exigencia} (en kvar) y llegó {valor!r}.",
            "una capacidad o un tope negativos, nulos o no numéricos falsearían cuánta compensación queda libre.",
            "usar la capacidad de placa o del unifilar, o los kvar libres medidos en campo.",
        )
    return float(valor)


def describir_regla(tan_phi_objetivo: float, restar_capacitiva: bool = False) -> str:
    """Texto de la regla de cobro que se está suponiendo (para declararla junto a cada cifra)."""
    tratamiento = "restando la capacitiva" if restar_capacitiva else "sin restar la capacitiva"
    return (
        f"exceso = máx(0, reactiva inductiva - {numero_es(tan_phi_objetivo, 2)} × energía activa), por mes, "
        f"{tratamiento}"
    )


# ---------- selección y energías por mes ----------


def seleccionar(df: pd.DataFrame, puntos: Sequence[str] | None = None) -> pd.DataFrame:
    """Subtabla de los puntos pedidos con todas las columnas que usa F07 (las opcionales ausentes, en NaN)."""
    faltan = [c for c in COLUMNAS_OBLIGATORIAS if c not in df.columns]
    if faltan:
        raise fallo(
            f"al DataFrame le faltan las columnas {faltan}.",
            "F07 calcula energía por incrementos de contador y necesita el tiempo, el punto y el contador activo.",
            "pasar el resultado de datos.carga.normalizar (columnas canónicas).",
        )
    if puntos is not None:
        pedidos = como_lista(puntos)
        existentes = set(df["punto"])
        desconocidos = [p for p in pedidos if p not in existentes]
        if desconocidos:
            raise fallo(
                f"no existen los puntos {desconocidos}.",
                "calcular con un punto ausente daría una tabla vacía que parecería «sin exceso».",
                f"usar nombres de punto existentes, por ejemplo: {sorted(existentes)[:5]}.",
            )
        df = df[df["punto"].isin(pedidos)]
    if df.empty:
        raise fallo(
            "no hay filas para analizar.",
            "sin lecturas no hay energía ni reactiva que calcular.",
            "verificar el archivo de origen y los puntos pedidos.",
        )
    df = df if df.index.is_unique else df.reset_index(drop=True)
    ausentes = {c: NAN for c in COLUMNAS_OPCIONALES if c not in df.columns}
    return df.assign(**ausentes) if ausentes else df


def energias_mensuales(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Energía activa (kWh), reactiva inductiva y capacitiva (kvarh) por mes (filas) y punto (columnas)."""
    return tuple(  # type: ignore[return-value]
        energia_por_periodo(df, columna) for columna in ("kwh_adelante", "kvarh_adelante", "kvarh_atras")
    )


def _cobertura_de_un_punto(ts: pd.Series) -> pd.Series:
    """% de cada mes que cubren las lecturas: de la lectura previa (o la primera del mes) a la última del mes."""
    ts = ts.sort_values().reset_index(drop=True)
    periodo = ts.dt.to_period("M")
    primero, ultimo = ts.groupby(periodo).min(), ts.groupby(periodo).max()
    inicio_mes = pd.Series(primero.index.to_timestamp(), index=primero.index)
    fin_mes = pd.Series((primero.index + 1).to_timestamp(), index=primero.index)
    inicio = ultimo.shift(1).fillna(primero)  # la energía desde la lectura previa se acumula en este mes
    inicio = inicio.where(inicio > inicio_mes, inicio_mes)
    return 100 * (ultimo - inicio) / (fin_mes - inicio_mes)


def _cobertura_mensual(df: pd.DataFrame) -> pd.DataFrame:
    validas = df.loc[df["kwh_adelante"] > 0, ["punto", "ts"]]
    return pd.DataFrame({p: _cobertura_de_un_punto(g["ts"]) for p, g in validas.groupby("punto")})


@dataclass(frozen=True)
class ReactivaMensual:
    """Energía y exceso de reactiva de un punto en un mes (kWh y kvarh de incrementos de contador).

    `exceso_kvarh` es lo que se mide en las lecturas del mes; `exceso_kvarh_mes_equivalente` lo lleva a un mes
    completo (igual al medido si el mes está completo). NaN significa «no determinable», nunca cero.
    """

    punto: str
    mes: str
    activa_kwh: float
    inductiva_kvarh: float
    capacitiva_kvarh: float
    exceso_kvarh: float
    exceso_kvarh_mes_equivalente: float
    tan_phi: float
    factor_potencia: float
    cobertura_pct: float
    completo: bool
    tan_phi_objetivo: float
    restando_capacitiva: bool

    @property
    def reactiva_disponible(self) -> bool:
        return not math.isnan(self.inductiva_kvarh)

    @property
    def exceso_determinable(self) -> bool:
        return not math.isnan(self.exceso_kvarh)


def _reactiva_cobrable(inductiva: float, capacitiva: float, restar_capacitiva: bool) -> float:
    if math.isnan(inductiva) or (restar_capacitiva and math.isnan(capacitiva)):
        return NAN
    return inductiva - capacitiva if restar_capacitiva else inductiva


def tan_y_factor(activa: float, reactiva: float) -> tuple[float, float]:
    if math.isnan(activa) or math.isnan(reactiva) or activa <= 0:
        return NAN, NAN
    return reactiva / activa, activa / math.hypot(activa, reactiva)


def _fila_mensual(punto, periodo, energias, cobertura, tan_phi_objetivo, restar_capacitiva) -> ReactivaMensual:
    activa, inductiva, capacitiva = energias
    reactiva = _reactiva_cobrable(inductiva, capacitiva, restar_capacitiva)
    hay_dato = not (math.isnan(activa) or math.isnan(reactiva))
    exceso = max(0.0, reactiva - tan_phi_objetivo * activa) if hay_dato else NAN
    completo = bool(cobertura >= COBERTURA_MINIMA_PCT)  # una cobertura NaN no es completa
    proyectable = not completo and not math.isnan(exceso) and cobertura > 0
    equivalente = exceso / (cobertura / 100) if proyectable else (exceso if completo else NAN)
    tan_phi, factor = tan_y_factor(activa, reactiva)
    return ReactivaMensual(
        punto=str(punto),
        mes=str(periodo),
        activa_kwh=activa,
        inductiva_kvarh=inductiva,
        capacitiva_kvarh=capacitiva,
        exceso_kvarh=exceso,
        exceso_kvarh_mes_equivalente=equivalente,
        tan_phi=tan_phi,
        factor_potencia=factor,
        cobertura_pct=float(cobertura),
        completo=completo,
        tan_phi_objetivo=tan_phi_objetivo,
        restando_capacitiva=restar_capacitiva,
    )


def reactiva_mensual(
    df: pd.DataFrame,
    puntos: Sequence[str] | None = None,
    *,
    tan_phi_objetivo: float = TAN_PHI_OBJETIVO,
    restar_capacitiva: bool = False,
) -> tuple[ReactivaMensual, ...]:
    """Energía activa, reactiva y exceso por mes y punto, con incrementos de contador (sin modificar `df`).

    Un punto sin registro de reactiva queda con NaN (no determinable), no con exceso cero. Un mes sin ninguna
    lectura válida del punto no aparece. El exceso sigue la regla de `describir_regla`, que debe declararse.
    """
    tan_phi_objetivo = validar_tan_phi(tan_phi_objetivo)
    sub = seleccionar(df, puntos)
    activa, inductiva, capacitiva = energias_mensuales(sub)
    cobertura = _cobertura_mensual(sub).reindex(index=activa.index, columns=activa.columns)
    filas = []
    for punto in activa.columns:
        for periodo in activa.index:
            energias = tuple(float(t.at[periodo, punto]) for t in (activa, inductiva, capacitiva))
            if all(math.isnan(e) for e in energias):
                continue
            cob = float(cobertura.at[periodo, punto])
            filas.append(_fila_mensual(punto, periodo, energias, cob, tan_phi_objetivo, restar_capacitiva))
    return tuple(filas)


# ---------- medidor de facturación virtual ----------


def _validar_factores(puntos: list[str], factores: Mapping[str, float] | None) -> dict[str, float]:
    factores = dict(factores or {})
    ajenos = [p for p in factores if p not in puntos]
    invalidos = {p: f for p, f in factores.items() if not numero_valido(f) or f < 0}
    if ajenos or invalidos:
        raise fallo(
            f"factores inválidos: puntos que no se suman {ajenos}, valores no válidos {invalidos}.",
            "un factor de escala negativo o de un punto ausente cambiaría el total sin que se note.",
            "dar un factor >= 0 solo para los puntos que se suman (los de la conciliación contra la factura).",
        )
    return {p: float(factores.get(p, 1.0)) for p in puntos}


def punto_total(
    df: pd.DataFrame,
    puntos: Sequence[str],
    *,
    factores: Mapping[str, float] | None = None,
    nombre: str = "Total",
) -> pd.DataFrame:
    """Tabla de UN punto virtual que suma los `puntos` (cada uno por su factor): el medidor que mide la factura.

    El exceso de reactiva se cobra sobre lo que mide el punto de facturación, que puede ser la suma de varios
    medidores generales y no uno solo; el exceso de un medidor aislado puede ser mucho mayor (o menor) que el
    facturado. Los contadores y los kW se suman instante a instante (solo donde están todos los puntos) y la
    reactiva suma la parte inductiva de cada medidor (como suman sus registros inductivos). Los factores vienen de
    la conciliación contra la factura (herramientas/conciliacion.py) y son ESTIMADOS: sin ellos, 1 para todos.
    Devuelve las columnas canónicas (`ts`, `punto`, `tablero`, `kw`, `kvar`, contadores), lista para pasarla a
    `reactiva_mensual`, `simular_ahorro` o `hallazgos_reactiva`.
    """
    lista = como_lista(puntos)
    if not lista or len(set(lista)) != len(lista):
        raise fallo(
            f"los puntos a sumar deben ser una lista no vacía y sin repetidos y llegó {lista}.",
            "sumar dos veces el mismo medidor duplicaría su reactiva y su energía en el total.",
            "pasar cada medidor general una sola vez, y nunca un padre junto con sus hijos.",
        )
    pesos = pd.Series(_validar_factores(lista, factores))
    sub = seleccionar(df, lista)

    def sumar(columna: str, solo_positivo: bool = False) -> pd.Series:
        ancho = sub.pivot_table(index="ts", columns="punto", values=columna, aggfunc="mean").reindex(columns=lista)
        ancho = ancho.clip(lower=0) if solo_positivo else ancho
        return (ancho * pesos).sum(axis=1, min_count=len(lista))

    tabla = pd.DataFrame(
        {
            "kw": sumar("kw"),
            "kvar": sumar("kvar", solo_positivo=True),
            "kwh_adelante": sumar("kwh_adelante"),
            "kvarh_adelante": sumar("kvarh_adelante"),
            "kvarh_atras": sumar("kvarh_atras"),
        }
    ).dropna(how="all")
    tabla = tabla.rename_axis("ts").reset_index()
    return tabla.assign(punto=nombre, tablero="(total)")[
        ["ts", "punto", "tablero", "kw", "kvar", "kwh_adelante", "kvarh_adelante", "kvarh_atras"]
    ]
