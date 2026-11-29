"""Base de cada punto para las anomalías: perfil por hora del día y tipo de día, con mediana y MAD de los demás días.

Nada se compara con un umbral fijo en kW: cada punto se mide contra SU propia base. Una base de un tipo de día
(laborable, sábado, domingo-feriado) solo se forma con al menos `min_dias_base` días de ese tipo; con menos, esos
días quedan «no determinables» y se avisa, en vez de adivinar. Este módulo no conoce los tipos de hallazgo: solo
construye perfiles, bases, el horario cerrado del local y los tramos consecutivos que se salen de la base.
"""

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from agente_energia.cadencia import inferir_cadencia
from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.energia import CalendarioPunta

TIPOS_DE_DIA = ("laborable", "sabado", "domingo_feriado")
MIN_DIAS_BASE = 7  # días de un mismo tipo para formar una base: con menos no se opina
MIN_DIAS_BASE_ABSOLUTO = 5  # por debajo, «los demás días» son menos de 4 y ni la mediana ni el MAD son robustos
ANCHOS_TRAMO_MIN = (15, 30, 60)  # el tramo mínimo del perfil; todos dividen 1440 y respetan 18:00 y 23:00
MAD_A_SIGMA = 1.4826  # MAD * 1,4826 estima la desviación estándar de una normal
FRACCION_PISO_SIGMA = 0.03  # la escala mínima de un tramo es el 3 % de la potencia alta (p95) del propio punto
PISO_SIGMA_KW = 0.1  # y nunca menos de 0,1 kW: debajo de eso es ruido de medición
BASE_MINIMA_KWH_DIA = PISO_SIGMA_KW * 24  # una energía diaria normal menor que esta es «casi nula»
VECINOS_SIGMA = 2  # la escala de un tramo no baja de la mediana de la de sus vecinos (±2 tramos, ±30 min)
FACTOR_RUIDO_TIPICO = 0.5  # ni de la mitad del ruido típico del punto con carga: un MAD bajo por azar no es silencio
FRACCION_MIN_LECTURAS = 0.5  # un tramo exige la mitad de las lecturas que le tocan según la cadencia
COBERTURA_MIN_DIA = 0.5  # fracción de tramos con datos para que un día cuente en la base
PERCENTIL_ESCALA = 95
CONTRASTE_MIN_CIERRE = 0.2  # el perfil del local debe variar al menos 20 % de su nivel alto para haber un cierre
FRACCION_CIERRE = 0.10  # una hora está «cerrada» si su actividad está en el décimo inferior del rango (noche profunda)
MIN_HORAS_CERRADO = 2
MARGEN_CIERRE_H = 1.0  # al cerrar y al abrir hay variación diaria: las horas de borde del cierre inferido no se evalúan
LIMITE_ELEMENTOS_BLOQUE = 4_000_000  # tope de memoria del cálculo «sin el propio día»


class AvisoAnomalias(UserWarning):
    """Algo no se pudo determinar: se dice en voz alta en vez de adivinar."""


def nanmediana(a: np.ndarray, axis: int) -> np.ndarray:
    """Mediana ignorando NaN; NaN donde todo es NaN (sin el aviso global de numpy, que no es seguro entre hilos)."""
    sin_datos = np.all(np.isnan(a), axis=axis)
    relleno = np.where(np.expand_dims(sin_datos, axis), 0.0, a)
    return np.where(sin_datos, np.nan, np.nanmedian(relleno, axis=axis))


def nanmedia(a: np.ndarray, axis: int) -> np.ndarray:
    """Media ignorando NaN; NaN donde todo es NaN (sin el aviso global de numpy)."""
    sin_datos = np.all(np.isnan(a), axis=axis)
    relleno = np.where(np.expand_dims(sin_datos, axis), 0.0, a)
    return np.where(sin_datos, np.nan, np.nanmean(relleno, axis=axis))


def escala_de_potencia(kw: np.ndarray) -> float:
    """Potencia alta (p95) del punto; si es 0 (una carga que opera poco), la p95 de sus lecturas positivas."""
    escala = float(np.percentile(kw, PERCENTIL_ESCALA))
    if escala > 0:
        return escala
    positivas = kw[kw > 0]
    return float(np.percentile(positivas, PERCENTIL_ESCALA)) if positivas.size else 0.0


@dataclass(frozen=True)
class Perfil:
    """Potencia media (kW) de un punto por día y tramo del día, lista para compararla con su base."""

    punto: str
    ancho_min: int
    dias: pd.DatetimeIndex  # medianoche de cada fila
    matriz: np.ndarray  # (días, tramos por día); NaN donde no hay suficientes lecturas
    tipos: np.ndarray  # tipo de día de cada fila
    escala_kw: float  # percentil 95 de la potencia del punto (de la potencia positiva si ese percentil es 0)

    @property
    def con_carga(self) -> bool:
        return self.escala_kw > 0

    def marcas(self) -> pd.DatetimeIndex:
        """Inicio de cada tramo, en el mismo orden cronológico que `matriz.ravel()`."""
        return pd.date_range(self.dias[0], periods=self.matriz.size, freq=f"{self.ancho_min}min")

    def piso_sigma_kw(self) -> float:
        return max(FRACCION_PISO_SIGMA * self.escala_kw, PISO_SIGMA_KW)


@dataclass(frozen=True)
class Base:
    mediana: np.ndarray  # misma forma que la matriz del perfil; NaN donde no hay base
    sigma: np.ndarray  # 1,4826 * MAD con el piso aplicado; NaN donde no hay base
    dias_por_tipo_insuficiente: dict[str, int]  # tipo de día -> días disponibles (menos de los necesarios)


def exigir_tabla(df: pd.DataFrame, columnas: tuple[str, ...], alguna_de: tuple[str, ...] = ()) -> None:
    """Falla con un error accionable si la tabla está vacía o le faltan columnas."""
    if df.empty:
        raise ErrorDatos(
            "ERROR: la tabla de lecturas no tiene filas.\n"
            "WHY: sin lecturas no hay nada que comparar con una base.\n"
            "FIX: pasar la salida de datos.carga.normalizar o cargar_csv."
        )
    faltan = [c for c in columnas if c not in df.columns]
    if alguna_de and not any(c in df.columns for c in alguna_de):
        faltan.append(" o ".join(alguna_de))
    if faltan:
        raise ErrorDatos(
            f"ERROR: a la tabla le falta la columna {faltan[0]!r} (faltan: {faltan}).\n"
            "WHY: la detección de anomalías necesita la marca de tiempo, el punto y las lecturas de cada punto.\n"
            "FIX: pasar la salida de datos.carga.normalizar o cargar_csv, que ya trae esas columnas."
        )
    if not pd.api.types.is_datetime64_any_dtype(df["ts"]):
        raise ErrorDatos(
            "ERROR: la columna 'ts' no contiene fechas.\n"
            "WHY: sin marcas de tiempo no se puede armar el perfil por hora del día.\n"
            "FIX: pasar la salida de datos.carga.normalizar o cargar_csv."
        )
    if df["ts"].dt.tz is not None:
        raise ErrorDatos(
            "ERROR: la columna 'ts' trae zona horaria.\n"
            "WHY: el perfil por hora del día usa la hora local del medidor y una conversión de zona la movería.\n"
            "FIX: pasar marcas de tiempo sin zona horaria (la salida de datos.carga.normalizar ya lo es)."
        )
    if df["ts"].isna().any():
        raise ErrorDatos(
            f"ERROR: {int(df['ts'].isna().sum())} filas tienen la marca de tiempo vacía.\n"
            "WHY: una lectura sin hora no se puede ubicar en ningún día ni tramo del día.\n"
            "FIX: quitar esas filas o pasar la salida de datos.carga.normalizar, que ya las valida."
        )


def exigir_en_rango(nombre: str, valor: float, minimo: float, maximo: float | None, ejemplo: str) -> None:
    """Falla con un error accionable si `valor` queda fuera de [minimo, maximo] (maximo=None: sin tope)."""
    if valor >= minimo and (maximo is None or valor <= maximo):
        return
    tope = "" if maximo is None else f" y {maximo}"
    raise ErrorDatos(
        f"ERROR: {nombre} vale {valor} y debe estar entre {minimo}{tope}.\n"
        "WHY: fuera de ese rango el detector no tiene el significado que se le pide (o no marcaría nada).\n"
        f"FIX: usar un valor dentro del rango, por ejemplo {ejemplo}."
    )


def exigir_parametros(umbral_z: float, min_dias_base: int, duracion_minima_min: float) -> None:
    if not umbral_z > 0:
        raise ErrorDatos(
            f"ERROR: umbral_z vale {umbral_z} y debe ser mayor que 0.\n"
            "WHY: es el número de desviaciones robustas sobre la base que hace anómalo un tramo.\n"
            "FIX: usar un valor positivo, por ejemplo 4."
        )
    if min_dias_base < MIN_DIAS_BASE_ABSOLUTO:
        raise ErrorDatos(
            f"ERROR: min_dias_base vale {min_dias_base} y el mínimo es {MIN_DIAS_BASE_ABSOLUTO}.\n"
            "WHY: con menos días la mediana y el MAD de la base no son robustos.\n"
            f"FIX: usar min_dias_base >= {MIN_DIAS_BASE_ABSOLUTO} (por defecto {MIN_DIAS_BASE})."
        )
    if not duracion_minima_min > 0:
        raise ErrorDatos(
            f"ERROR: duracion_minima_min vale {duracion_minima_min} y debe ser mayor que 0.\n"
            "WHY: sin una duración mínima cualquier lectura aislada sería un evento.\n"
            "FIX: usar una duración en minutos, por ejemplo 30."
        )


def serie_del_punto(grupo: pd.DataFrame, columna: str, punto: str) -> pd.Series:
    """Una columna de UN punto como serie ordenada por tiempo; falla si hay marcas de tiempo repetidas."""
    serie = grupo.set_index("ts")[columna].astype(float).sort_index()
    if not serie.index.is_unique:
        raise ErrorDatos(
            f"ERROR: el punto {punto!r} tiene marcas de tiempo repetidas.\n"
            "WHY: dos lecturas del mismo instante harían que una promedie con la otra y falsearían la base.\n"
            "FIX: pasar la salida de datos.carga.normalizar, que ya une los duplicados."
        )
    return serie


def tipo_de_dia(dias: pd.DatetimeIndex, calendario: CalendarioPunta) -> np.ndarray:
    """laborable (lunes a viernes), sabado, o domingo_feriado (domingos y los feriados del calendario)."""
    semana = dias.day_of_week.to_numpy()
    if calendario.feriados:
        feriado = np.isin(dias.normalize(), pd.DatetimeIndex(list(calendario.feriados)))
    else:
        feriado = np.zeros(len(dias), dtype=bool)
    return np.where(feriado | (semana == 6), "domingo_feriado", np.where(semana == 5, "sabado", "laborable"))


def ancho_de_tramo(cadencia_min: float) -> int | None:
    """El tramo más corto que contiene al menos una lectura; None si la cadencia pasa de una hora."""
    return next((a for a in ANCHOS_TRAMO_MIN if a >= cadencia_min - 1e-9), None)


def construir_perfil(punto: str, grupo: pd.DataFrame, calendario: CalendarioPunta) -> tuple[Perfil | None, str | None]:
    """Perfil de un punto o, si no se puede, el motivo (para avisarlo): nunca se inventan lecturas."""
    if "kw" not in grupo.columns:
        return None, f"El punto {punto!r} no trae la columna de potencia (kw): no se puede armar su perfil."
    kw = serie_del_punto(grupo, "kw", punto).dropna()
    if len(kw) < 2:
        return None, f"El punto {punto!r} tiene menos de dos lecturas de potencia: no se puede evaluar."
    cadencia = inferir_cadencia(kw.index)
    ancho = ancho_de_tramo(cadencia)
    if ancho is None:
        return None, (
            f"El punto {punto!r} mide cada {cadencia:g} min (cadencia mayor que una hora): con tan pocas lecturas "
            "no se puede formar un perfil por hora del día."
        )
    primero = kw.index.min().normalize()
    dias = pd.date_range(primero, kw.index.max().normalize(), freq="D")
    malla = pd.date_range(primero, periods=len(dias) * 1440 // ancho, freq=f"{ancho}min")
    remuestreo = kw.resample(f"{ancho}min", origin=primero)
    minimo = max(1, math.ceil(FRACCION_MIN_LECTURAS * ancho / cadencia))
    medias = remuestreo.mean().where(remuestreo.count() >= minimo).reindex(malla)
    perfil = Perfil(
        punto=punto,
        ancho_min=ancho,
        dias=dias,
        matriz=medias.to_numpy(dtype=float).reshape(len(dias), 1440 // ancho),
        tipos=tipo_de_dia(dias, calendario),
        escala_kw=escala_de_potencia(kw.to_numpy()),
    )
    return perfil, None


def _mediana_y_mad_sin_el_dia(matriz: np.ndarray, n_minimo: int) -> tuple[np.ndarray, np.ndarray]:
    """Mediana y MAD de cada fila calculadas con TODAS LAS DEMÁS filas (así un día anómalo no se compara consigo)."""
    n, tramos = matriz.shape
    mediana = np.full((n, tramos), np.nan)
    mad = np.full((n, tramos), np.nan)
    todas = np.arange(n)
    por_bloque = max(1, LIMITE_ELEMENTOS_BLOQUE // max(1, n * tramos))
    for desde in range(0, n, por_bloque):
        filas = todas[desde : desde + por_bloque]
        otros = np.stack([matriz[np.delete(todas, i)] for i in filas])
        mediana_bloque = nanmediana(otros, axis=1)
        mad_bloque = nanmediana(np.abs(otros - mediana_bloque[:, None, :]), axis=1)
        suficiente = np.sum(~np.isnan(otros), axis=1) >= n_minimo
        mediana[filas] = np.where(suficiente, mediana_bloque, np.nan)
        mad[filas] = np.where(suficiente, mad_bloque, np.nan)
    return mediana, mad


def _suavizar_sigma(sigma: np.ndarray, vecinos: int) -> np.ndarray:
    """La escala de cada tramo sube, si hace falta, hasta la mediana de la de sus vecinos del mismo día (y tipo).

    Con pocos días el MAD de un tramo es muy ruidoso: un valor bajo por azar convertiría una variación normal en
    «muchas desviaciones». La mediana de los vecinos estabiliza la escala sin esconder lo que de verdad se sale.
    """
    if vecinos == 0 or sigma.shape[1] < 2:
        return sigma
    ventana = 2 * vecinos + 1
    vecina = pd.DataFrame(sigma.T).rolling(ventana, center=True, min_periods=1).median().to_numpy().T
    return np.where(np.isnan(sigma), np.nan, np.fmax(sigma, vecina))


def _con_ruido_tipico(mediana: np.ndarray, sigma: np.ndarray, factor: float) -> np.ndarray:
    """La escala no baja de `factor` veces la típica del propio punto en los tramos con carga (> 10 % de su nivel)."""
    if factor == 0.0 or sigma.shape[1] < 2 or not np.isfinite(mediana).any():
        return sigma
    activos = np.isfinite(mediana) & (mediana > 0.1 * np.nanmax(mediana))
    if not activos.any():
        return sigma
    piso = factor * float(np.nanmedian(sigma[activos]))
    return np.where(np.isnan(sigma), np.nan, np.fmax(sigma, piso))


def base_robusta(
    matriz: np.ndarray,
    tipos: np.ndarray,
    min_dias_base: int,
    piso_abs: float,
    piso_rel: float = 0.0,
    vecinos: int = 0,
    factor_ruido: float = 0.0,
) -> Base:
    """Base de cada (día, columna): mediana y sigma robusta de los demás días de su mismo tipo.

    `sigma = max(1,4826 * MAD, piso_abs, piso_rel * mediana)`: con un MAD de cero (un equipo apagado de noche, un
    punto que no varía) el piso evita que cualquier ruido sea «infinitas desviaciones». Con `vecinos` y
    `factor_ruido` (solo para perfiles por hora del día) la escala se estabiliza con la de los tramos vecinos y con
    el ruido típico del punto.
    """
    mediana = np.full(matriz.shape, np.nan)
    sigma = np.full(matriz.shape, np.nan)
    insuficientes: dict[str, int] = {}
    usable = np.mean(~np.isnan(matriz), axis=1) >= COBERTURA_MIN_DIA
    n_minimo = max(MIN_DIAS_BASE_ABSOLUTO + 1, min_dias_base - 3)
    for tipo in TIPOS_DE_DIA:
        filas = np.flatnonzero((tipos == tipo) & usable)
        if 0 < filas.size < min_dias_base:
            insuficientes[tipo] = int(filas.size)
        if filas.size < min_dias_base:
            continue
        med, mad = _mediana_y_mad_sin_el_dia(matriz[filas], n_minimo)
        mediana[filas] = med
        sigma[filas] = np.maximum(np.maximum(MAD_A_SIGMA * mad, piso_abs), piso_rel * np.abs(med))
    sigma = _con_ruido_tipico(mediana, _suavizar_sigma(sigma, vecinos), factor_ruido)
    return Base(mediana, sigma, insuficientes)


def avisos_de_base_insuficiente(insuficientes: dict[str, dict[str, int]], min_dias_base: int) -> list[str]:
    """Un aviso por (tipo de día, número de días) con los puntos afectados: `insuficientes` es punto -> {tipo: días}."""
    grupos: dict[tuple[str, int], list[str]] = {}
    for punto, por_tipo in insuficientes.items():
        for tipo, n in por_tipo.items():
            grupos.setdefault((tipo, n), []).append(punto)
    avisos = []
    for (tipo, n), puntos in sorted(grupos.items()):
        nombres = ", ".join(sorted(puntos)[:5]) + (f" y {len(puntos) - 5} más" if len(puntos) > 5 else "")
        avisos.append(
            f"Solo hay {n} días de tipo «{tipo}» (se necesitan al menos {min_dias_base} para formar la base) en: "
            f"{nombres}. Esos días no se evalúan: no determinable."
        )
    return avisos


def _tramo_circular_mas_largo(mascara: np.ndarray) -> tuple[int, int] | None:
    """(inicio, largo) del tramo de Verdaderos más largo de un ciclo de 24 horas; None si no hay o todo es cierto."""
    n = len(mascara)
    if not mascara.any() or mascara.all():
        return None
    giro = int(np.argmin(mascara))  # primera hora «abierta»: ahí el ciclo no se corta un tramo cerrado
    girada = np.roll(mascara, -giro)
    mejor_inicio, mejor_largo, i = 0, 0, 0
    while i < n:
        if not girada[i]:
            i += 1
            continue
        j = i
        while j < n and girada[j]:
            j += 1
        if j - i > mejor_largo:
            mejor_inicio, mejor_largo = i, j - i
        i = j
    return (mejor_inicio + giro) % n, mejor_largo


def _actividad_horaria(perfil: Perfil, min_dias_base: int) -> np.ndarray:
    """Potencia mediana por hora del día (24 valores) del punto, entre su potencia alta (p95)."""
    laborables = perfil.tipos == "laborable"
    filas = laborables if laborables.sum() >= min_dias_base else np.ones(len(perfil.tipos), dtype=bool)
    if filas.sum() < min_dias_base:  # con tan pocos días el perfil de las horas no es confiable
        return np.full(24, np.nan)
    por_tramo = nanmediana(perfil.matriz[filas], axis=0) / perfil.escala_kw
    return nanmedia(por_tramo.reshape(24, -1), axis=1)


def inferir_horario_cerrado(perfiles: list[Perfil], min_dias_base: int) -> tuple[tuple[float, float] | None, str]:
    """Horas en que el local está cerrado, aprendidas del perfil agregado (mediana entre puntos, cada uno normalizado).

    Devuelve ((desde, hasta), "") o (None, motivo). Cierra el local de `desde` a `hasta` (puede cruzar medianoche).
    """
    con_carga = [p for p in perfiles if p.con_carga]
    if not con_carga:
        return None, "ningún punto tiene carga con la que inferir el horario"
    horaria = nanmediana(np.stack([_actividad_horaria(p, min_dias_base) for p in con_carga]), axis=0)
    if np.isnan(horaria).all():
        return None, f"hay menos de {min_dias_base} días para armar el perfil por hora del local"
    alto, bajo = float(np.nanmax(horaria)), float(np.nanmin(horaria))
    if alto - bajo < CONTRASTE_MIN_CIERRE * alto:
        return None, "el consumo del local casi no cambia entre el día y la noche (parece abierto las 24 horas)"
    cerrada = np.nan_to_num(horaria, nan=alto) <= bajo + FRACCION_CIERRE * (alto - bajo)
    tramo = _tramo_circular_mas_largo(cerrada)
    if tramo is None or tramo[1] < MIN_HORAS_CERRADO:
        return None, f"no hay un periodo continuo de al menos {MIN_HORAS_CERRADO} horas de bajo consumo"
    inicio, largo = tramo
    return (float(inicio), float((inicio + largo) % 24)), ""


def sin_horas_de_borde(horario: tuple[float, float], margen_h: float = MARGEN_CIERRE_H) -> tuple[float, float]:
    """El horario cerrado sin su primera y su última hora: ahí cae la variación diaria de cuándo se cierra y se abre.

    Si el cierre es tan corto que no sobra nada, el margen se reduce para dejar al menos una hora.
    """
    desde, hasta = horario
    largo = (hasta - desde) % 24
    margen = min(margen_h, max(0.0, (largo - 1) / 2))
    return (desde + margen) % 24, (hasta - margen) % 24


def exigir_horario_cerrado(horario: tuple[float, float]) -> None:
    desde, hasta = horario
    if not (0 <= desde <= 24 and 0 <= hasta <= 24) or desde % 24 == hasta % 24:
        raise ErrorDatos(
            f"ERROR: horario_cerrado={horario} no es un horario válido.\n"
            "WHY: debe indicar de qué hora a qué hora está cerrado el local (horas de 0 a 24, distintas entre sí).\n"
            "FIX: pasar, por ejemplo, (22, 6) para cerrado de las 22:00 a las 06:00 del día siguiente."
        )


def mascara_de_horario(ancho_min: int, horario: tuple[float, float]) -> np.ndarray:
    """Qué tramos del día (por su hora de inicio) caen dentro del horario (desde, hasta); puede cruzar medianoche."""
    desde, hasta = horario
    hora = np.arange(1440 // ancho_min) * ancho_min / 60
    if desde < hasta:
        return (hora >= desde) & (hora < hasta)
    return (hora >= desde) | (hora < hasta)


def tramos_consecutivos(marcados: np.ndarray, min_tramos: int, huecos_tolerados: int) -> list[tuple[int, int]]:
    """Posiciones (primera, última) de cada racha de tramos marcados; admite huecos cortos y exige un largo mínimo."""
    posiciones = np.flatnonzero(marcados)
    if posiciones.size == 0:
        return []
    cortes = np.flatnonzero(np.diff(posiciones) > huecos_tolerados + 1)
    primeras = np.concatenate(([posiciones[0]], posiciones[cortes + 1]))
    ultimas = np.concatenate((posiciones[cortes], [posiciones[-1]]))
    return [(int(a), int(b)) for a, b in zip(primeras, ultimas, strict=True) if b - a + 1 >= min_tramos]


def aviso_de_calendario(primer_dia: pd.Timestamp, ultimo_dia: pd.Timestamp, calendario: CalendarioPunta) -> str | None:
    """Aviso si los datos llegan a años que el calendario no cubre: sus feriados se tratarían como días laborables."""
    if not calendario.feriados:
        return None  # sin feriados es una decisión explícita de quien llama
    anios_del_calendario = {pd.Timestamp(f).year for f in calendario.feriados}
    sin_cubrir = sorted(set(range(primer_dia.year, ultimo_dia.year + 1)) - anios_del_calendario)
    if not sin_cubrir:
        return None
    return (
        f"El calendario trae feriados de {sorted(anios_del_calendario)} y los datos incluyen {sin_cubrir}: los de esos "
        "años se tratan como días laborables y pueden dar desviaciones falsas. "
        "Pase `calendario` con los feriados de ese año."
    )
