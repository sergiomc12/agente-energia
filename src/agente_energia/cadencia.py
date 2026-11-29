"""Cadencia de muestreo: cada cuántos minutos hay una lectura.

Los datos de otro local pueden venir cada minuto, cada 5, cada 15 o cada hora; nada debe suponer un minuto.
"""

import numpy as np
import pandas as pd

from agente_energia.errores import ErrorDatos

PERCENTIL_CADENCIA = 25


def inferir_cadencia(indice: pd.DatetimeIndex | pd.Series) -> float:
    """Separación típica, en minutos, entre marcas de tiempo consecutivas (percentil 25 de los pasos).

    Se usa el percentil 25 y no la mediana: con más de la mitad de las lecturas ausentes, la mediana de los
    pasos ya es un hueco y no la cadencia. Es robusta a huecos sueltos, a marcas repetidas (se descartan) y a
    etiquetas de minuto salteadas (un analizador que muestrea cada 62 s da 1 minuto).
    """
    tiempos = pd.DatetimeIndex(pd.Series(indice).dropna().drop_duplicates().sort_values())
    if len(tiempos) < 2:
        raise ErrorDatos(
            "ERROR: no se puede inferir la cadencia con menos de dos marcas de tiempo.\n"
            "WHY: sin la cadencia no se sabe cuántas lecturas esperar en un intervalo ni qué es un hueco.\n"
            "FIX: pasar una serie con al menos dos lecturas."
        )
    pasos_min = np.diff(tiempos.to_numpy()).astype("timedelta64[s]").astype(float) / 60
    return float(np.percentile(pasos_min, PERCENTIL_CADENCIA, method="lower"))


def cadencia_del_conjunto(df: pd.DataFrame) -> float:
    """Cadencia típica de una tabla con columnas `punto` y `ts`: la mediana de la de cada punto (1 si no hay)."""
    cadencias = [inferir_cadencia(g) for _, g in df.groupby("punto")["ts"] if g.nunique() > 1]
    return float(np.median(cadencias)) if cadencias else 1.0
