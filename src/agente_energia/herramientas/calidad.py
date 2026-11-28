"""Calidad de los datos: huecos en la serie y lecturas físicamente imposibles."""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from agente_energia.modelos import Hallazgo

HUECO_LARGO_MIN = 60
CORRIENTE_MINIMA_A = 20.0
UMBRAL_P_SOBRE_KVA = 1.05
MIN_FILAS_P_KVA = 60  # lecturas válidas necesarias para opinar sobre un punto o un día


@dataclass(frozen=True)
class ResumenHuecos:
    n_huecos: int
    minutos_faltantes: int
    huecos_largos: int
    maximo_min: int
    pct_faltante: float


def resumen_huecos(indice: pd.DatetimeIndex, largo_min: int = HUECO_LARGO_MIN) -> ResumenHuecos:
    """Describe los minutos que faltan entre lecturas de un punto (se espera una por minuto)."""
    tiempos = pd.Series(indice).sort_values()
    if len(tiempos) < 2:
        return ResumenHuecos(0, 0, 0, 0, 0.0)
    pasos = tiempos.diff().dt.total_seconds().div(60).iloc[1:]
    faltantes = (pasos[pasos > 1] - 1).round().astype(int)
    esperado = (tiempos.iloc[-1] - tiempos.iloc[0]).total_seconds() / 60 + 1
    return ResumenHuecos(
        n_huecos=len(faltantes),
        minutos_faltantes=int(faltantes.sum()),
        huecos_largos=int((faltantes >= largo_min).sum()),
        maximo_min=int(faltantes.max()) if len(faltantes) else 0,
        pct_faltante=100 * float(faltantes.sum()) / esperado,
    )


def _relacion_por_fila(df: pd.DataFrame, corriente_min: float) -> pd.Series:
    """kW / kVA por fila (kVA = raíz(3) * V * I); NaN si no se puede evaluar (poca corriente o kW <= 0)."""
    tension = df[["v_rs", "v_st", "v_rt"]].mean(axis=1)
    corriente = df[["i_r", "i_s", "i_t"]].mean(axis=1)
    kva = np.sqrt(3) * tension * corriente / 1000
    valido = (corriente >= corriente_min) & (df["kw"] > 0) & kva.notna()
    return (df["kw"] / kva).where(valido)


def relacion_p_kva(df: pd.DataFrame, corriente_min: float = CORRIENTE_MINIMA_A) -> pd.Series:
    """Mediana de kW / kVA por punto. Una relación mayor que 1 es físicamente imposible."""
    return _relacion_por_fila(df, corriente_min).groupby(df["punto"]).median()


def relacion_p_kva_diaria(df: pd.DataFrame, corriente_min: float = CORRIENTE_MINIMA_A) -> pd.DataFrame:
    """Mediana de kW / kVA y número de lecturas válidas por punto y día."""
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
    """Un hallazgo por tramo de días consecutivos en que un punto tuvo más kW que kVA (física imposible).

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
                        "La potencia activa medida (kW) supera a la aparente calculada con tensión y "
                        "corriente (kVA), lo cual es físicamente imposible: probable error de escala o de "
                        "transformador de corriente. Sus kWh no son confiables en ese tramo."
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
