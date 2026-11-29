"""Calidad de los datos: huecos, lecturas físicamente imposibles y fases muertas."""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from agente_energia.cadencia import cadencias_por_punto, inferir_cadencia
from agente_energia.modelos import Hallazgo

HUECO_LARGO_MIN = 60
CORRIENTE_MINIMA_A = 20.0  # por debajo, los transformadores de corriente grandes miden mal: no se opina
UMBRAL_P_SOBRE_KVA = 1.05
MIN_MINUTOS_P_KVA = 60  # minutos de lecturas válidas necesarios para opinar sobre un punto o un día
MIN_FILAS_PISO = 4  # con cadencias largas, nunca opinar con menos de estas lecturas
FRACCION_FASE_BAJA = 0.3  # una fase por debajo de esta fracción de la mediana de las tres está «muerta»
FRACCION_FILAS_FASE_MUERTA = 0.5  # y debe estarlo en al menos esta parte de las filas con carga
CADENCIA_MAX_ETIQUETAS_MIN = 2.0  # solo cadencias de 1 a 2 min pueden tener etiquetas de minuto salteadas
FRACCION_MAX_ETIQUETAS = 0.05  # y solo si esos huecos de una muestra son raros (≤ 5 % de los pasos)
FASES = {"i_r": "R", "i_s": "S", "i_t": "T"}


@dataclass(frozen=True)
class ResumenHuecos:
    n_huecos: int
    minutos_faltantes: int
    huecos_largos: int
    maximo_min: int
    pct_faltante: float
    # Un analizador que muestrea cada ~62 s deja una etiqueta de minuto sin fila cada 31 min: esos huecos
    # de una muestra NO son pérdida de datos (el contador acumulado sigue cuadrando). Solo se tratan así con
    # cadencias de 1 a 2 min y si son raros; en cualquier otro caso una muestra ausente es pérdida real.
    huecos_de_un_minuto: int = 0  # huecos de una sola muestra (de una cadencia, sea de 1, 5 o 15 min)
    minutos_perdidos: int = 0
    pct_perdido: float = 0.0
    cadencia_min: float = 1.0


def resumen_huecos(indice: pd.DatetimeIndex, largo_min: int = HUECO_LARGO_MIN) -> ResumenHuecos:
    """Describe los minutos que faltan entre lecturas de un punto, separando cadencia de pérdida real.

    La cadencia se infiere de los propios datos (1 minuto, 5, 15...): un hueco es un salto de más de una vez y
    media la cadencia, y se mide en minutos. Un hueco de una sola muestra es un artefacto de cadencia (no
    pérdida) solo si la cadencia es de 1 a 2 min y esos huecos son menos del 5 % de los pasos; con cadencias
    mayores o con mucha pérdida al azar, cada muestra ausente cuenta como pérdida.
    """
    tiempos = pd.Series(indice).dropna().drop_duplicates().sort_values()
    if len(tiempos) < 2:
        return ResumenHuecos(0, 0, 0, 0, 0.0)
    pasos = tiempos.diff().dt.total_seconds().div(60).iloc[1:]
    cadencia = inferir_cadencia(tiempos)
    muestras = ((pasos / cadencia).round() - 1)[pasos > 1.5 * cadencia].astype(int)
    minutos = muestras * cadencia
    esperado = (tiempos.iloc[-1] - tiempos.iloc[0]).total_seconds() / 60 + cadencia
    una_muestra = muestras == 1
    es_artefacto = (
        cadencia <= CADENCIA_MAX_ETIQUETAS_MIN and int(una_muestra.sum()) / len(pasos) < FRACCION_MAX_ETIQUETAS
    )
    perdidos = float(minutos[(muestras >= 2) | (una_muestra & (not es_artefacto))].sum())
    return ResumenHuecos(
        n_huecos=len(muestras),
        minutos_faltantes=int(round(minutos.sum())),
        huecos_largos=int((minutos >= largo_min).sum()),
        maximo_min=int(round(minutos.max())) if len(muestras) else 0,
        pct_faltante=100 * float(minutos.sum()) / esperado,
        huecos_de_un_minuto=int(una_muestra.sum()),
        minutos_perdidos=int(round(perdidos)),
        pct_perdido=100 * perdidos / esperado,
        cadencia_min=cadencia,
    )


def _indice_unico(df: pd.DataFrame) -> pd.DataFrame:
    """La misma tabla con un índice único (dos tablas concatenadas sin reiniciarlo repiten etiquetas)."""
    return df if df.index.is_unique else df.reset_index(drop=True)


def _relacion_por_fila(df: pd.DataFrame, corriente_min: float) -> pd.Series:
    """√(kW² + kvar²) / kVA calculada (kVA = raíz(3) * V * I) por fila.

    Usa la potencia aparente medida (con la reactiva) y no solo los kW: con un factor de potencia bajo,
    kW / kVA se ve normal aunque la corriente esté mal medida. NaN si no se puede evaluar (poca corriente
    o kW <= 0). Donde falta la reactiva se compara solo la activa, que es una cota inferior de la aparente:
    si ya los kW superan a los kVA, es imposible con o sin reactiva.
    """
    tension = df[["v_rs", "v_st", "v_rt"]].mean(axis=1)
    corriente = df[["i_r", "i_s", "i_t"]].mean(axis=1)
    kva = np.sqrt(3) * tension * corriente / 1000
    kvar = df["kvar"].fillna(0.0) if "kvar" in df.columns else 0.0
    aparente = np.sqrt(df["kw"] ** 2 + kvar**2)
    valido = (corriente >= corriente_min) & (df["kw"] > 0) & kva.notna() & aparente.notna()
    return (aparente / kva).where(valido)


def relacion_p_kva(df: pd.DataFrame, corriente_min: float = CORRIENTE_MINIMA_A) -> pd.Series:
    """Mediana por punto de la potencia aparente medida sobre la calculada con V e I (debería ser <= 1)."""
    return _relacion_por_fila(df, corriente_min).groupby(df["punto"]).median()


def relacion_p_kva_diaria(df: pd.DataFrame, corriente_min: float = CORRIENTE_MINIMA_A) -> pd.DataFrame:
    """Mediana de la relación y número de lecturas válidas por punto y día."""
    relacion = _relacion_por_fila(df, corriente_min)
    grupos = relacion.groupby([df["punto"], df["ts"].dt.normalize().rename("dia")])
    return pd.DataFrame({"relacion": grupos.median(), "n_validas": grupos.count()}).reset_index()


def filas_minimas(df: pd.DataFrame) -> dict:
    """Lecturas válidas necesarias para opinar sobre cada punto: una hora de SUS datos (mínimo 4).

    Se calcula con la cadencia de cada punto y no con la del conjunto: con puntos de 1 y de 60 minutos juntos,
    exigir 60 lecturas por día a los horarios los dejaría fuera de toda evaluación.
    """
    cadencias = cadencias_por_punto(df)
    return {
        punto: max(MIN_FILAS_PISO, round(MIN_MINUTOS_P_KVA / cadencias.get(punto, 1.0)))
        for punto in df["punto"].unique()
    }


def _minimos(df: pd.DataFrame, min_filas: int | None) -> dict:
    return filas_minimas(df) if min_filas is None else dict.fromkeys(df["punto"].unique(), min_filas)


def puntos_no_determinables(
    df: pd.DataFrame, min_filas: int | None = None, corriente_min: float = CORRIENTE_MINIMA_A
) -> list[str]:
    """Puntos en los que ningún día reúne las lecturas evaluables necesarias: no deben figurar como sanos.

    Un punto cuyo mejor día no llega al mínimo (carga intermitente, poca corriente, pocas lecturas) no puede
    producir un hallazgo; declararlo «no determinable» evita presentar como sano algo que nunca se evaluó.
    `min_filas` por defecto equivale a una hora de datos del propio punto según su cadencia.
    """
    df = _indice_unico(df)
    minimos = _minimos(df, min_filas)
    mejor_dia = relacion_p_kva_diaria(df, corriente_min).groupby("punto")["n_validas"].max()
    return sorted(str(p) for p, n in mejor_dia.items() if n < minimos[p])


def hallazgos_p_kva(
    df: pd.DataFrame,
    umbral: float = UMBRAL_P_SOBRE_KVA,
    min_filas: int | None = None,
    corriente_min: float = CORRIENTE_MINIMA_A,
) -> list[Hallazgo]:
    """Un hallazgo por tramo de días consecutivos en que la potencia aparente medida superó a la calculada.

    Se evalúa por día: una mediana de todo el periodo ocultaría un error que dura un solo día. `min_filas`
    por defecto equivale a una hora de datos del propio punto según su cadencia (no se exige lo mismo a datos
    de 15 minutos que a datos de un minuto, ni a un punto lento que está junto a uno rápido).
    """
    df = _indice_unico(df)
    minimos = _minimos(df, min_filas)
    diaria = relacion_p_kva_diaria(df, corriente_min)
    suficientes = diaria["n_validas"] >= diaria["punto"].map(minimos)
    malos = diaria[suficientes & (diaria["relacion"] > umbral)]
    hallazgos = []
    for punto, dias in malos.sort_values("dia").groupby("punto"):
        tramo = (dias["dia"].diff() != pd.Timedelta(days=1)).cumsum()
        for _, dias_del_tramo in dias.groupby(tramo):
            hallazgos.append(
                Hallazgo(
                    tipo="lectura_imposible",
                    punto=str(punto),
                    severidad="alta",
                    explicacion=(
                        "La potencia aparente medida (con kW y kvar) supera a la calculada con tensión y "
                        "corriente, lo cual es físicamente imposible: probable error de escala, de "
                        "transformador de corriente o una fase sin medir. Sus kWh no son confiables en "
                        "ese tramo."
                    ),
                    evidencia={
                        "p_sobre_kva": round(float(dias_del_tramo["relacion"].max()), 2),
                        "dias": len(dias_del_tramo),
                    },
                    inicio=dias_del_tramo["dia"].min(),
                    fin=dias_del_tramo["dia"].max() + pd.Timedelta(days=1),
                )
            )
    return hallazgos


def hallazgos_fase_muerta(
    df: pd.DataFrame, corriente_min: float = CORRIENTE_MINIMA_A, min_filas: int | None = None
) -> list[Hallazgo]:
    """Un hallazgo por punto en que una fase mide casi cero corriente mientras las otras dos llevan carga.

    Las corrientes fantasma de una sola fase con el equipo parado (kW <= 0) no cuentan: no hay carga.
    `min_filas` por defecto equivale a una hora de datos del propio punto según su cadencia.
    """
    df = _indice_unico(df)
    minimos = _minimos(df, min_filas)
    columnas = list(FASES)
    corrientes = df[columnas]
    mediana = corrientes.median(axis=1)
    con_carga = (
        corrientes.notna().all(axis=1)
        & (corrientes.max(axis=1) >= corriente_min)
        & (df["kw"] > 0)
        & (mediana >= corriente_min)
    )
    muerta = con_carga & (corrientes.min(axis=1) < FRACCION_FASE_BAJA * mediana)
    hallazgos = []
    for punto, grupo in df.groupby("punto"):
        n_carga = int(con_carga[grupo.index].sum())
        n_muerta = int(muerta[grupo.index].sum())
        if n_carga < minimos[punto] or n_muerta / n_carga < FRACCION_FILAS_FASE_MUERTA:
            continue
        filas_muertas = grupo.index[muerta[grupo.index].to_numpy()]
        columna = corrientes.loc[filas_muertas].idxmin(axis=1).mode().iloc[0]
        hallazgos.append(
            Hallazgo(
                tipo="fase_muerta",
                punto=str(punto),
                severidad="alta",
                explicacion=(
                    f"La corriente de la fase {FASES[columna]} mide casi cero mientras las otras dos llevan "
                    "carga: transformador de corriente desconectado o mal configurado. La potencia aparente "
                    "calculada con V e I sale baja y los kW y kWh del punto pueden estar subestimados."
                ),
                evidencia={
                    "fase": FASES[columna],
                    "fraccion_filas": round(n_muerta / n_carga, 2),
                    "filas_con_carga": n_carga,
                },
            )
        )
    return hallazgos
