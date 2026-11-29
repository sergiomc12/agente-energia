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


def cadencias_por_punto(df: pd.DataFrame) -> dict:
    """Cadencia inferida de cada punto de una tabla con columnas `punto` y `ts` (se omiten los de una sola marca)."""
    return {punto: inferir_cadencia(ts) for punto, ts in df.groupby("punto")["ts"] if ts.nunique() > 1}


def cadencia_del_conjunto(df: pd.DataFrame) -> float:
    """La cadencia más frecuente entre los puntos (a igualdad, la menor); 1 si no hay ninguna.

    Es siempre la cadencia real de algún punto: un promedio o una mediana entre puntos de 1 y 15 minutos daría
    8, que no corresponde a ninguno. Para opinar sobre un punto hay que usar `cadencias_por_punto`.
    """
    valores = pd.Series(list(cadencias_por_punto(df).values()), dtype=float)
    if valores.empty:
        return 1.0
    frecuencias = valores.value_counts()
    return float(min(frecuencias[frecuencias == frecuencias.max()].index))
