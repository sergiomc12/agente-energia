"""CSV de «otros locales» fabricados a partir del generador sintético: los mismos datos con otros encabezados,
unidades y formato. Nada de esto viene de datos de terceros: el origen es `sintetico.generador`.

El generador mezcla unidades por aparato (los «4000A» dan la activa en MW y los «600A» la reactiva en var), como el
local de ejemplo; un archivo con encabezados que declaran UNA unidad por columna necesita datos homogéneos, y de eso
se ocupa `homogeneo`.
"""

import numpy as np
import pandas as pd

from agente_energia.sintetico.generador import ConfigSintetica, generar

CONFIG = ConfigSintetica(sedes=1, dias=3, semilla=5)

ORIGINAL_A_CANONICO = {
    "Fecha": "fecha",
    "Hora": "hora",
    "Tablero": "tablero",
    "Punto de Medicion": "punto",
    "Dispositivo": "dispositivo",
    "Potencia activa total": "p_raw",
    "Potencia reactiva total": "q_raw",
    "Consumo de energía activa hacia adelante": "kwh_adelante",
    "Consumo de energía activa hacia atras": "kwh_atras",
    "Consumo de energía reactiva hacia adelante": "kvarh_adelante",
    "Consumo de energía reactiva hacia atras": "kvarh_atras",
    "Voltaje entre RS": "v_rs",
    "Voltaje entre ST": "v_st",
    "Voltaje entre RT": "v_rt",
    "Corriente de la fase R": "i_r",
    "Corriente de la fase S": "i_s",
    "Corriente de la fase T": "i_t",
}
COLUMNAS_POTENCIA = ("Potencia activa total",)
COLUMNAS_REACTIVA = ("Potencia reactiva total",)
COLUMNAS_ENERGIA_ACTIVA = ("Consumo de energía activa hacia adelante", "Consumo de energía activa hacia atras")
COLUMNAS_ENERGIA_REACTIVA = ("Consumo de energía reactiva hacia adelante", "Consumo de energía reactiva hacia atras")
COLUMNAS_TENSION = ("Voltaje entre RS", "Voltaje entre ST", "Voltaje entre RT")
COLUMNAS_CORRIENTE = ("Corriente de la fase R", "Corriente de la fase S", "Corriente de la fase T")


def crudo_sintetico() -> pd.DataFrame:
    crudo, _, _ = generar(CONFIG)
    return crudo


def homogeneo(crudo: pd.DataFrame) -> pd.DataFrame:
    """Los mismos datos con la activa en kW y la reactiva en kvar para todos los aparatos (nueva tabla)."""
    es_4000a = crudo["Dispositivo"].str.contains("4000A")
    p = crudo["Potencia activa total"].where(~es_4000a, crudo["Potencia activa total"] * 1000)
    q = crudo["Potencia reactiva total"].where(es_4000a, crudo["Potencia reactiva total"] * 0.001)
    return crudo.assign(**{"Potencia activa total": p, "Potencia reactiva total": q})


def reescalar(crudo: pd.DataFrame, p=1.0, q=1.0, energia=1.0, energia_reactiva=1.0, v=1.0, i=1.0) -> pd.DataFrame:
    """Multiplica por columna (nueva tabla): para pasar de kW a W, de V a kV, etc."""
    factores = {
        **dict.fromkeys(COLUMNAS_POTENCIA, p),
        **dict.fromkeys(COLUMNAS_REACTIVA, q),
        **dict.fromkeys(COLUMNAS_ENERGIA_ACTIVA, energia),
        **dict.fromkeys(COLUMNAS_ENERGIA_REACTIVA, energia_reactiva),
        **dict.fromkeys(COLUMNAS_TENSION, v),
        **dict.fromkeys(COLUMNAS_CORRIENTE, i),
    }
    return crudo.assign(**{columna: crudo[columna] * factor for columna, factor in factores.items()})


def encabezados_en_ingles(p="kW", q="kvar", e="kWh", er="kvarh", v="V", i="A") -> dict[str, str]:
    """Encabezados de un local de habla inglesa; una unidad None deja el encabezado sin unidad declarada."""

    def con(nombre, unidad):
        return nombre if unidad is None else f"{nombre} [{unidad}]"

    return {
        "Fecha": "Date",
        "Hora": "Time",
        "Tablero": "Panel",
        "Punto de Medicion": "Meter ID",
        "Dispositivo": "Device type",
        "Potencia activa total": con("Active Power", p),
        "Potencia reactiva total": con("Reactive Power", q),
        "Consumo de energía activa hacia adelante": con("Active Energy Import", e),
        "Consumo de energía activa hacia atras": con("Active Energy Export", e),
        "Consumo de energía reactiva hacia adelante": con("Reactive Energy Import", er),
        "Consumo de energía reactiva hacia atras": con("Reactive Energy Export", er),
        "Voltaje entre RS": con("Voltage L1-L2", v),
        "Voltaje entre ST": con("Voltage L2-L3", v),
        "Voltaje entre RT": con("Voltage L3-L1", v),
        "Corriente de la fase R": con("Current L1", i),
        "Corriente de la fase S": con("Current L2", i),
        "Corriente de la fase T": con("Current L3", i),
    }


def con_encabezados(crudo: pd.DataFrame, nuevos: dict[str, str]) -> pd.DataFrame:
    """Renombra las columnas conocidas y deja las demás (los THD, que el generador no llena) como están."""
    return crudo.rename(columns=nuevos)


def marca_de_tiempo(crudo: pd.DataFrame, formato: str, nombre: str = "Timestamp") -> pd.DataFrame:
    """Reemplaza Fecha y Hora por UNA columna con ese formato strftime (nueva tabla, primera columna)."""
    ts = pd.to_datetime(crudo["Fecha"] + " " + crudo["Hora"], format="%Y-%m-%d %H:%M")
    resto = crudo.drop(columns=["Fecha", "Hora"])
    return pd.concat([ts.dt.strftime(formato).rename(nombre), resto], axis=1)


def comparables(salida: pd.DataFrame) -> pd.DataFrame:
    """Las columnas que deben coincidir entre el archivo original y su versión transformada."""
    columnas = [
        "ts",
        "punto",
        "kw",
        "kvar",
        "kwh_adelante",
        "kwh_atras",
        "kvarh_adelante",
        "kvarh_atras",
        "v_rs",
        "v_st",
        "v_rt",
        "i_r",
        "i_s",
        "i_t",
    ]
    return salida[columnas].reset_index(drop=True)


def assert_mismo_resultado(obtenido: pd.DataFrame, esperado: pd.DataFrame, rtol: float = 1e-9) -> None:
    a, b = comparables(obtenido), comparables(esperado)
    assert len(a) == len(b), f"filas distintas: {len(a)} frente a {len(b)}"
    assert a["ts"].equals(b["ts"]) and a["punto"].equals(b["punto"])
    for columna in a.columns.drop(["ts", "punto"]):
        np.testing.assert_allclose(a[columna], b[columna], rtol=rtol, atol=1e-9, equal_nan=True, err_msg=columna)
