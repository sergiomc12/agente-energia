"""Calidad de los datos: huecos, lecturas físicamente imposibles y fases muertas."""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from agente_energia.modelos import Hallazgo

HUECO_LARGO_MIN = 60
CORRIENTE_MINIMA_A = 20.0
UMBRAL_P_SOBRE_KVA = 1.05
MIN_FILAS_P_KVA = 60  # lecturas válidas necesarias para opinar sobre un punto o un día
FRACCION_FASE_BAJA = 0.3  # una fase por debajo de esta fracción de la mediana de las tres está «muerta»
FRACCION_FILAS_FASE_MUERTA = 0.5  # y debe estarlo en al menos esta parte de las filas con carga
FASES = {"i_r": "R", "i_s": "S", "i_t": "T"}


@dataclass(frozen=True)
class ResumenHuecos:
    n_huecos: int
    minutos_faltantes: int
    huecos_largos: int
    maximo_min: int
    pct_faltante: float
    # Un analizador que muestrea cada ~62 s deja una etiqueta de minuto sin fila cada 31 min: esos huecos
    # de un minuto NO son pérdida de datos (el contador acumulado sigue cuadrando). Las pérdidas reales
    # son los huecos de 2 o más minutos.
    huecos_de_un_minuto: int = 0
    minutos_perdidos: int = 0
    pct_perdido: float = 0.0


def resumen_huecos(indice: pd.DatetimeIndex, largo_min: int = HUECO_LARGO_MIN) -> ResumenHuecos:
    """Describe los minutos que faltan entre lecturas de un punto, separando cadencia de pérdida real."""
    tiempos = pd.Series(indice).sort_values()
    if len(tiempos) < 2:
        return ResumenHuecos(0, 0, 0, 0, 0.0)
    pasos = tiempos.diff().dt.total_seconds().div(60).iloc[1:]
    faltantes = (pasos[pasos > 1] - 1).round().astype(int)
    esperado = (tiempos.iloc[-1] - tiempos.iloc[0]).total_seconds() / 60 + 1
    perdidos = int(faltantes[faltantes >= 2].sum())
    return ResumenHuecos(
        n_huecos=len(faltantes),
        minutos_faltantes=int(faltantes.sum()),
        huecos_largos=int((faltantes >= largo_min).sum()),
        maximo_min=int(faltantes.max()) if len(faltantes) else 0,
        pct_faltante=100 * float(faltantes.sum()) / esperado,
        huecos_de_un_minuto=int((faltantes == 1).sum()),
        minutos_perdidos=perdidos,
        pct_perdido=100 * perdidos / esperado,
    )


def _relacion_por_fila(df: pd.DataFrame, corriente_min: float) -> pd.Series:
    """√(kW² + kvar²) / kVA calculada (kVA = raíz(3) * V * I) por fila.

    Usa la potencia aparente medida (con la reactiva) y no solo los kW: con un factor de potencia bajo,
    kW / kVA se ve normal aunque la corriente esté mal medida. NaN si no se puede evaluar (poca corriente
    o kW <= 0). Sin columna kvar se compara solo la activa.
    """
    tension = df[["v_rs", "v_st", "v_rt"]].mean(axis=1)
    corriente = df[["i_r", "i_s", "i_t"]].mean(axis=1)
    kva = np.sqrt(3) * tension * corriente / 1000
    kvar = df["kvar"] if "kvar" in df.columns else 0.0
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


def puntos_no_determinables(df: pd.DataFrame, min_filas: int = MIN_FILAS_P_KVA) -> list[str]:
    """Puntos con muy pocas lecturas evaluables: no se sabe si están sanos y no deben figurar como tales."""
    validas = _relacion_por_fila(df, CORRIENTE_MINIMA_A).groupby(df["punto"]).count()
    return sorted(str(p) for p, n in validas.items() if n < min_filas)


def hallazgos_p_kva(
    df: pd.DataFrame, umbral: float = UMBRAL_P_SOBRE_KVA, min_filas: int = MIN_FILAS_P_KVA
) -> list[Hallazgo]:
    """Un hallazgo por tramo de días consecutivos en que la potencia aparente medida superó a la calculada.

    Se evalúa por día: una mediana de todo el periodo ocultaría un error que dura un solo día.
    """
    diaria = relacion_p_kva_diaria(df)
    malos = diaria[(diaria["n_validas"] >= min_filas) & (diaria["relacion"] > umbral)]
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
    df: pd.DataFrame, corriente_min: float = CORRIENTE_MINIMA_A, min_filas: int = MIN_FILAS_P_KVA
) -> list[Hallazgo]:
    """Un hallazgo por punto en que una fase mide casi cero corriente mientras las otras dos llevan carga.

    Las corrientes fantasma de una sola fase con el equipo parado (kW <= 0) no cuentan: no hay carga.
    """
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
        if n_carga < min_filas or n_muerta / n_carga < FRACCION_FILAS_FASE_MUERTA:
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
