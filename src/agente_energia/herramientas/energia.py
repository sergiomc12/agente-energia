"""Energía y demanda: contadores robustos, hora punta y demanda de 15 minutos.

Convenciones (validadas contra facturas reales de un local):
- La demanda de 15 min se etiqueta con el FINAL del intervalo, como hace la factura: las lecturas de
  10:00 a 10:14 forman el intervalo "10:15".
- La hora punta es de lunes a sábado de 18:00 a 23:00, EXCLUYENDO los feriados nacionales (la factura
  los cobra como fuera de punta). Con eso la participación de la energía en punta coincide con la
  facturada en un local real.
- La energía de un hueco largo del contador se reparte de forma uniforme entre los minutos del hueco
  (incrementos_por_minuto). Atribuirla a la fila posterior al hueco sesga el reparto punta / fuera de punta.
"""

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from agente_energia.cadencia import inferir_cadencia
from agente_energia.errores import ErrorDatos

INTERVALO_DEMANDA_MIN = 15
FACTOR_TOPE_POR_DEFECTO = 3.0
POTENCIA_DE_CADA_CONTADOR = {
    "kwh_adelante": "kw",
    "kwh_atras": "kw",
    "kvarh_adelante": "kvar",
    "kvarh_atras": "kvar",
}
# Feriados nacionales de 2026 que caen de lunes a sábado (los de domingo ya van fuera de punta). Los de 2026-07-23 y
# 2026-08-06 se confirmaron porque, al tratarlos como fuera de punta, la energía en punta de la factura cuadra.
FERIADOS_2026 = (
    "2026-01-01",
    "2026-04-02",
    "2026-04-03",
    "2026-05-01",
    "2026-06-29",
    "2026-07-23",
    "2026-07-28",
    "2026-07-29",
    "2026-08-06",
    "2026-10-08",
    "2026-12-08",
    "2026-12-09",
    "2026-12-25",
)


@dataclass(frozen=True)
class CalendarioPunta:
    dias: tuple[int, ...] = (0, 1, 2, 3, 4, 5)  # lunes=0 ... domingo=6
    desde: int = 18
    hasta: int = 23
    feriados: tuple[str, ...] = ()  # fechas AAAA-MM-DD que se cobran como fuera de punta


CALENDARIO_2026 = CalendarioPunta(feriados=FERIADOS_2026)


@dataclass(frozen=True)
class DemandaMaxima:
    valor_kw: float
    intervalo: pd.Timestamp | None  # final del intervalo de 15 min
    intervalos_validos: int
    intervalos_descartados: int  # intervalos con menos lecturas válidas que el mínimo exigido
    pct_descartado: float


def es_hora_punta(
    indice: pd.DatetimeIndex,
    calendario: CalendarioPunta = CalendarioPunta(),  # noqa: B008
) -> np.ndarray:
    hora = indice.hour
    feriado = np.isin(indice.normalize(), pd.DatetimeIndex(list(calendario.feriados)))
    en_horario = np.isin(indice.day_of_week, calendario.dias) & (hora >= calendario.desde) & (hora < calendario.hasta)
    return en_horario & ~feriado


def _exigir_serie_ordenada(serie: pd.Series) -> None:
    if not serie.index.is_monotonic_increasing or not serie.index.is_unique:
        raise ErrorDatos(
            "ERROR: la serie no está ordenada por tiempo o tiene marcas de tiempo repetidas.\n"
            "WHY: los incrementos de un contador solo valen entre lecturas consecutivas de UN punto.\n"
            "FIX: pasar una sola serie por punto, ordenada y sin duplicados (usar datos.carga.normalizar "
            "y agrupar por punto)."
        )


def quitar_glitches(serie: pd.Series) -> pd.Series:
    """Marca como NaN las lecturas aisladas que rompen la monotonía y regresan (picos hacia arriba o abajo).

    Un contador acumulado no decrece: una lectura que cae por debajo de la anterior y la siguiente vuelve a
    su nivel, o que sube por encima de la siguiente, es un error de lectura. Un descenso que se mantiene es
    un reinicio real y no se toca.
    """
    valida = serie.where(serie > 0).dropna()
    previa, siguiente = valida.shift(1), valida.shift(-1)
    glitch = ((valida < previa) & (siguiente >= previa)) | ((valida > siguiente) & (previa <= siguiente))
    return serie.where(~serie.index.isin(valida.index[glitch.to_numpy()]))


def incrementos_contador(serie: pd.Series, tope_kw: float | None = None) -> pd.Series:
    """Energía consumida en cada fila a partir de un contador acumulado (la serie debe ser de UN punto).

    Los valores no positivos o ausentes son faltantes y el incremento se acumula a través del hueco, así
    que no se pierde energía. Un descenso (reinicio real) no suma nada y el conteo sigue del nuevo valor.
    Con `tope_kw`, un incremento mayor que tope_kw por el tiempo transcurrido se descarta por imposible.
    """
    _exigir_serie_ordenada(serie)
    valido = quitar_glitches(serie).where(lambda s: s > 0)
    incremento = (valido - valido.ffill().shift(1)).clip(lower=0)
    if tope_kw is not None:
        tiempos = pd.Series(serie.index, index=serie.index)
        anterior = tiempos.where(valido.notna()).ffill().shift(1)
        horas = (tiempos - anterior).dt.total_seconds() / 3600
        incremento = incremento.where(incremento <= tope_kw * horas, 0.0)
    return incremento.fillna(0.0)


def incrementos_por_minuto(serie: pd.Series) -> pd.Series:
    """Incrementos en una malla de 1 minuto, repartiendo la energía de los huecos de forma uniforme.

    Usar esta función (y no incrementos_contador) para repartir energía entre hora punta y fuera de punta.
    """
    _exigir_serie_ordenada(serie)
    valida = quitar_glitches(serie).where(lambda s: s > 0).dropna()
    if valida.empty:
        return pd.Series(dtype=float)
    malla = pd.date_range(valida.index.min().floor("min"), valida.index.max().ceil("min"), freq="min")
    interpolada = valida.reindex(malla.union(valida.index)).interpolate(method="time").reindex(malla)
    return interpolada.diff().clip(lower=0).fillna(0.0)


def energia_por_periodo(
    df: pd.DataFrame,
    columna: str = "kwh_adelante",
    freq: str = "M",
    factor_tope: float | None = FACTOR_TOPE_POR_DEFECTO,
) -> pd.DataFrame:
    """Energía (kWh o kvarh) por periodo y punto, calculada con incrementos del contador.

    Un periodo sin ninguna lectura válida de un punto queda en NaN (no en 0). Si hay potencia disponible,
    cada incremento se limita a `factor_tope` veces la potencia máxima del punto por el tiempo transcurrido.
    """
    potencia = POTENCIA_DE_CADA_CONTADOR.get(columna)
    topes = None
    if factor_tope is not None and potencia in df.columns:
        topes = df.groupby("punto")[potencia].agg(lambda s: s.abs().max()) * factor_tope
    partes = []
    for punto, grupo in df.sort_values(["punto", "ts"]).groupby("punto"):
        serie = grupo.set_index("ts")[columna]
        tope = None if topes is None or pd.isna(topes[punto]) else float(topes[punto])
        partes.append(
            pd.DataFrame(
                {
                    "punto": punto,
                    "incremento": incrementos_contador(serie, tope).to_numpy(),
                    "valida": (serie > 0).to_numpy(),
                },
                index=serie.index,
            )
        )
    todo = pd.concat(partes)
    claves = [todo.index.to_period(freq), todo["punto"]]
    energia = todo.groupby(claves)["incremento"].sum().unstack("punto")
    lecturas = todo.groupby(claves)["valida"].sum().unstack("punto")
    return energia.where(lecturas > 0)


def energia_hp_hfp(
    incrementos: pd.Series,
    calendario: CalendarioPunta = CALENDARIO_2026,
) -> pd.DataFrame:
    """Reparte incrementos por minuto (ver incrementos_por_minuto) entre punta y fuera de punta, por mes."""
    _exigir_serie_ordenada(incrementos)
    saltos = incrementos.index.to_series().diff().dropna()
    if (saltos > pd.Timedelta(minutes=1)).any():
        raise ErrorDatos(
            "ERROR: los incrementos tienen huecos de más de un minuto.\n"
            "WHY: la energía de un hueco caería entera en la fila siguiente y sesgaría el reparto entre "
            "hora punta y fuera de punta.\n"
            "FIX: construir los incrementos con incrementos_por_minuto(contador), que reparte los huecos."
        )
    en_punta = es_hora_punta(incrementos.index, calendario)
    periodo = incrementos.index.to_period("M")
    hp = incrementos[en_punta].groupby(periodo[en_punta]).sum()
    hfp = incrementos[~en_punta].groupby(periodo[~en_punta]).sum()
    tabla = pd.DataFrame({"hp_kwh": hp, "hfp_kwh": hfp}).fillna(0.0)
    tabla["hp_pct"] = 100 * tabla["hp_kwh"] / (tabla["hp_kwh"] + tabla["hfp_kwh"])
    return tabla


def _minimo_validos(serie: pd.Series, min_validos: int | None) -> int:
    """Lecturas válidas exigidas por intervalo de 15 min: dos tercios de las esperadas según la cadencia."""
    if min_validos is not None:
        return min_validos
    cadencia = inferir_cadencia(serie.index)
    if cadencia > INTERVALO_DEMANDA_MIN:
        raise ErrorDatos(
            f"ERROR: la cadencia de los datos es de {cadencia:g} min y la demanda se mide cada "
            f"{INTERVALO_DEMANDA_MIN} min.\n"
            "WHY: con una lectura cada hora no se puede reconstruir el pico de 15 min que se factura.\n"
            "FIX: usar datos con cadencia de 15 min o menos, o informar solo la potencia media por hora."
        )
    esperadas = INTERVALO_DEMANDA_MIN / cadencia
    return max(1, math.ceil(round(esperadas * 2 / 3, 9)))


def _demanda_y_conteo(serie: pd.Series) -> tuple[pd.Series, pd.Series]:
    remuestreo = serie.resample("15min", closed="left", label="right")
    return remuestreo.mean(), remuestreo.count()


def demanda_15min(serie: pd.Series, min_validos: int | None = None) -> pd.Series:
    """Potencia media por intervalo de 15 min (kW), etiquetada con el final del intervalo.

    Un intervalo con menos de `min_validos` lecturas válidas queda en NaN: no se inventa demanda. Si no se
    indica, se exigen dos tercios de las lecturas esperadas según la cadencia de la serie (10 con datos de
    un minuto, 2 con datos de cinco).
    """
    minimo = _minimo_validos(serie, min_validos)
    media, cuenta = _demanda_y_conteo(serie)
    return media.where(cuenta >= minimo)


def demanda_maxima(serie: pd.Series, min_validos: int | None = None) -> DemandaMaxima:
    """Demanda máxima de 15 min e información de cuántos intervalos se descartaron por falta de lecturas.

    Si el verdadero pico cayó en un intervalo descartado, el valor está subestimado: por eso se informa.
    """
    min_validos = _minimo_validos(serie, min_validos)
    media, cuenta = _demanda_y_conteo(serie)
    validos = media.where(cuenta >= min_validos)
    descartados = int((cuenta < min_validos).sum())
    total = len(cuenta)
    pct = 100 * descartados / total if total else 0.0
    if validos.notna().any():
        return DemandaMaxima(float(validos.max()), validos.idxmax(), int(validos.notna().sum()), descartados, pct)
    return DemandaMaxima(float("nan"), None, 0, descartados, pct)


def serie_total(df: pd.DataFrame, puntos: list[str], columna: str) -> pd.Series:
    """Suma de varios puntos minuto a minuto; solo hay valor cuando están presentes todos.

    OJO: es la suma de ESOS puntos, no el total del local. Los medidores generales ven carga que ningún
    submedidor ve; nunca presentar una suma de submedidores como el consumo total.
    """
    if len(set(puntos)) != len(puntos):
        raise ErrorDatos(
            f"ERROR: hay puntos repetidos en {puntos}.\n"
            "WHY: contar dos veces un punto duplicaría su consumo en el total.\n"
            "FIX: pasar cada punto una sola vez."
        )
    existentes = set(df["punto"])
    faltan = [p for p in puntos if p not in existentes]
    if faltan:
        raise ErrorDatos(
            f"ERROR: no existen los puntos {faltan}.\n"
            "WHY: la suma de un total con puntos ausentes subestimaría el consumo.\n"
            f"FIX: usar nombres de punto existentes, por ejemplo: {sorted(existentes)[:5]}."
        )
    sin_datos = [p for p in puntos if df.loc[df["punto"] == p, columna].notna().sum() == 0]
    if sin_datos:
        raise ErrorDatos(
            f"ERROR: los puntos {sin_datos} no tienen ningún valor en '{columna}'.\n"
            "WHY: sumar un punto sin datos haría que el total no exista en ningún minuto.\n"
            "FIX: quitar esos puntos de la suma o revisar el archivo de origen."
        )
    ancho = df[df["punto"].isin(puntos)].pivot_table(index="ts", columns="punto", values=columna, aggfunc="mean")
    return ancho[list(puntos)].sum(axis=1, min_count=len(puntos))
