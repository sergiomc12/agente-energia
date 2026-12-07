"""Tablas para comparar periodos: energía por día, días con datos suficientes y energía por franja horaria.

Todo sale de los mismos contadores que el consumo mensual; el modelo de lenguaje no calcula nada de esto.
"""

import pandas as pd

from agente_energia.herramientas.energia import energia_por_periodo, incrementos_por_minuto

FRANJAS = ("00 a 06 h", "06 a 12 h", "12 a 18 h", "18 a 24 h")
HORAS_POR_FRANJA = 6
MINUTOS_DEL_DIA = 1440
COBERTURA_MINIMA_DIA = 0.8  # un día con menos lecturas no representa un día de consumo
HUECO_MAXIMO_MIN = (1 - COBERTURA_MINIMA_DIA) * MINUTOS_DEL_DIA  # lo que ya puede faltarle a un día completo


def energia_diaria(df: pd.DataFrame) -> pd.DataFrame:
    """kWh por día (índice) y punto (columnas); un día sin lecturas queda en NaN."""
    diaria = energia_por_periodo(df, "kwh_adelante", freq="D")
    diaria.index = diaria.index.to_timestamp()
    return diaria


def diaria_completa(df: pd.DataFrame, diaria: pd.DataFrame, cadencia_min: float) -> pd.DataFrame:
    """La energía diaria dejando solo los días en que cada punto tiene al menos el 80 % de sus lecturas y ninguna
    llega tras un hueco largo: el contador trae de golpe lo consumido mientras no se leyó y parecería un pico.

    La cadencia es la de cada medidor (pueden convivir lecturas de 1 y de 15 minutos); `cadencia_min` solo se usa
    para un medidor con una única lectura."""
    validas = df.loc[df["kwh_adelante"] > 0, ["punto", "ts"]].sort_values(["punto", "ts"])
    salto = validas.groupby("punto")["ts"].diff().dt.total_seconds() / 60
    paso = salto.groupby(validas["punto"]).median().reindex(diaria.columns).fillna(cadencia_min).clip(lower=1.0)
    dia = validas["ts"].dt.normalize()
    lecturas = validas.groupby([dia, "punto"]).size().unstack("punto")
    lecturas = lecturas.reindex(index=diaria.index, columns=diaria.columns).fillna(0)
    completos = lecturas.ge(COBERTURA_MINIMA_DIA * MINUTOS_DEL_DIA / paso, axis=1)
    tras_hueco = salto > validas["punto"].map((2 * paso).clip(lower=HUECO_MAXIMO_MIN))
    for fecha, punto in zip(dia[tras_hueco], validas.loc[tras_hueco, "punto"], strict=True):
        if fecha in completos.index and punto in completos.columns:
            completos.at[fecha, punto] = False
    return diaria.where(completos)


def energia_por_franja(contador: pd.Series) -> pd.DataFrame:
    """kWh por mes (índice) y franja de seis horas (columnas) a partir del contador de UN punto."""
    incrementos = incrementos_por_minuto(contador)
    if incrementos.empty:
        return pd.DataFrame(columns=list(FRANJAS), dtype=float)
    franja = incrementos.index.hour // HORAS_POR_FRANJA
    tabla = incrementos.groupby([incrementos.index.to_period("M"), franja]).sum().unstack(fill_value=0.0)
    tabla = tabla.reindex(columns=range(len(FRANJAS)), fill_value=0.0)
    tabla.columns = list(FRANJAS)
    return tabla
