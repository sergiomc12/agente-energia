"""Utilidades de prueba. Los encabezados se escriben a mano (no se importan del paquete) para que
las pruebas verifiquen el contrato con el CSV real y no sean circulares."""

import pandas as pd
import pytest

COLUMNAS_CRUDAS = [
    "Fecha",
    "Hora",
    "Tablero",
    "Punto de Medicion",
    "Dispositivo",
    "Potencia activa total",
    "Potencia reactiva total",
    "Consumo de energía activa hacia adelante",
    "Consumo de energía activa hacia atras",
    "Consumo de energía reactiva hacia adelante",
    "Consumo de energía reactiva hacia atras",
    "Voltaje entre RS",
    "Voltaje entre ST",
    "Voltaje entre RT",
    "Corriente de la fase R",
    "Corriente de la fase S",
    "Corriente de la fase T",
    "Distorsión armónica total en voltaje de la fase A",
    "Distorsión armónica total en voltaje de la fase B",
    "Distorsión armónica total en voltaje de la fase C",
    "Distorsión armónica total en corriente de la fase A",
    "Distorsión armónica total en corriente de la fase B",
    "Distorsión armónica total en corriente de la fase C",
]

DISP_4000A = "Analizador de red Trifásico - 4000A"
DISP_600A = "Analizador de red Trifasico - 600A - Pinza 1"


def fila(fecha, hora, punto, dispositivo, p, q, kwh, **extra):
    """Una fila cruda con valores por defecto razonables."""
    base = dict.fromkeys(COLUMNAS_CRUDAS)
    base.update(
        {
            "Fecha": fecha,
            "Hora": hora,
            "Tablero": f"Tablero de {punto}",
            "Punto de Medicion": punto,
            "Dispositivo": dispositivo,
            "Potencia activa total": p,
            "Potencia reactiva total": q,
            "Consumo de energía activa hacia adelante": kwh,
            "Consumo de energía activa hacia atras": 0.0,
            "Consumo de energía reactiva hacia adelante": 10.0,
            "Consumo de energía reactiva hacia atras": 0.0,
            "Voltaje entre RS": 380.0,
            "Voltaje entre ST": 380.0,
            "Voltaje entre RT": 380.0,
            "Corriente de la fase R": 100.0,
            "Corriente de la fase S": 100.0,
            "Corriente de la fase T": 100.0,
        }
    )
    base.update(extra)
    return base


@pytest.fixture
def crudo():
    """Fabrica un DataFrame crudo a partir de filas."""

    def _crudo(filas):
        return pd.DataFrame(filas, columns=COLUMNAS_CRUDAS)

    return _crudo
