"""Contrato del CSV de consumo: encabezados, nombres canónicos y unidades por familia de aparato.

Las reglas de unidad se INFIEREN de los datos del cliente (proporciones entre potencia, tensión y
corriente, y cruce con la potencia instalada del unifilar). Falta que el cliente las confirme:
por eso viven aquí, en un único lugar fácil de cambiar.
"""

import re
import unicodedata
from dataclasses import dataclass

import pandas as pd

from agente_energia.errores import ErrorDatos


class ErrorEsquema(ErrorDatos):
    """El archivo no tiene la forma esperada."""


class DispositivoDesconocido(ErrorDatos):
    """No hay regla de unidad para este tipo de aparato."""


# nombre canónico -> encabezado esperado en el CSV (en el orden del archivo real)
ENCABEZADOS = {
    "fecha": "Fecha",
    "hora": "Hora",
    "tablero": "Tablero",
    "punto": "Punto de Medicion",
    "dispositivo": "Dispositivo",
    "p_raw": "Potencia activa total",
    "q_raw": "Potencia reactiva total",
    "kwh_adelante": "Consumo de energía activa hacia adelante",
    "kwh_atras": "Consumo de energía activa hacia atras",
    "kvarh_adelante": "Consumo de energía reactiva hacia adelante",
    "kvarh_atras": "Consumo de energía reactiva hacia atras",
    "v_rs": "Voltaje entre RS",
    "v_st": "Voltaje entre ST",
    "v_rt": "Voltaje entre RT",
    "i_r": "Corriente de la fase R",
    "i_s": "Corriente de la fase S",
    "i_t": "Corriente de la fase T",
    "thdv_a": "Distorsión armónica total en voltaje de la fase A",
    "thdv_b": "Distorsión armónica total en voltaje de la fase B",
    "thdv_c": "Distorsión armónica total en voltaje de la fase C",
    "thdi_a": "Distorsión armónica total en corriente de la fase A",
    "thdi_b": "Distorsión armónica total en corriente de la fase B",
    "thdi_c": "Distorsión armónica total en corriente de la fase C",
}
REQUERIDAS = ("fecha", "hora", "tablero", "punto", "dispositivo", "p_raw", "q_raw", "kwh_adelante")


@dataclass(frozen=True)
class ReglaUnidad:
    familia: str
    patron: str
    p_a_kw: float  # factor para llevar la potencia activa cruda a kW
    q_a_kvar: float  # factor para llevar la potencia reactiva cruda a kvar
    nota: str


REGLAS = (
    ReglaUnidad("4000A", r"\b4000\s*a\b", 1000.0, 1.0, "potencia activa en MW, reactiva en kvar"),
    ReglaUnidad("600A", r"\b600\s*a\b", 1.0, 0.001, "potencia activa en kW, reactiva en var"),
)


def normalizar_nombre(texto: str) -> str:
    """Minúsculas, sin tildes y con espacios simples: para comparar encabezados."""
    sin_tildes = "".join(c for c in unicodedata.normalize("NFKD", str(texto)) if not unicodedata.combining(c))
    return " ".join(sin_tildes.lower().split())


def renombrar_columnas(df: pd.DataFrame) -> pd.DataFrame:
    """Copia con nombres canónicos y todas las columnas del contrato (las opcionales ausentes, en NaN)."""
    indice = {normalizar_nombre(h): canonico for canonico, h in ENCABEZADOS.items()}
    mapa = {c: indice[normalizar_nombre(c)] for c in df.columns if normalizar_nombre(c) in indice}
    faltan = [ENCABEZADOS[c] for c in REQUERIDAS if c not in mapa.values()]
    if faltan:
        raise ErrorEsquema(
            f"ERROR: faltan columnas obligatorias: {', '.join(faltan)}.\n"
            "WHY: sin ellas no se puede ubicar la medición ni calcular energía.\n"
            "FIX: revisar que sea el CSV de consumo y que se lea como UTF-8 (con otra codificación "
            "los encabezados con tilde no coinciden)."
        )
    salida = df.rename(columns=mapa)
    for canonico in ENCABEZADOS:
        if canonico not in salida.columns:
            salida = salida.assign(**{canonico: float("nan")})
    return salida[list(ENCABEZADOS)]


def regla_unidad(dispositivo: str) -> ReglaUnidad:
    for regla in REGLAS:
        if re.search(regla.patron, dispositivo, flags=re.IGNORECASE):
            return regla
    raise DispositivoDesconocido(
        f"ERROR: no hay regla de unidad para el dispositivo {dispositivo!r}.\n"
        "WHY: la potencia viene en escalas distintas según el aparato; sin regla se mezclarían MW con kW.\n"
        "FIX: agregar una ReglaUnidad en datos/esquema.py (REGLAS) tras confirmar la unidad con el cliente."
    )
