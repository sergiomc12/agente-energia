"""Máscara de plausibilidad: valores copiados de otra columna no deben contaminar las tensiones."""

import pytest

from agente_energia.datos.carga import normalizar
from tests.conftest import DISP_600A, fila


def filas_con_tension(n=60):
    return [
        fila(
            "2026-04-01", f"{i // 60:02d}:{i % 60:02d}", "Tablero A2", DISP_600A, p=30.0, q=-5000.0, kwh=100.0 + i
        )
        for i in range(n)
    ]


def test_una_tension_copiada_de_otra_columna_se_marca_como_faltante(crudo):
    filas = filas_con_tension()
    filas[10]["Voltaje entre RS"] = 15480.0  # igual al valor de un contador reactivo
    salida, reporte = normalizar(crudo(filas))
    assert salida["v_rs"].isna().sum() == 1 and salida.loc[10, "v_rs"] != salida.loc[10, "v_rs"]
    assert reporte.valores_implausibles == 1


def test_una_tension_normal_con_pequena_variacion_no_se_toca(crudo):
    filas = filas_con_tension()
    filas[5]["Voltaje entre ST"] = 338.9  # -13 %: lectura aislada pero verosímil, se conserva
    salida, reporte = normalizar(crudo(filas))
    assert salida["v_st"].notna().all() and reporte.valores_implausibles == 0


def test_la_mascara_no_modifica_potencia_ni_contadores(crudo):
    filas = filas_con_tension()
    filas[10]["Voltaje entre RS"] = 4749.9
    salida, _ = normalizar(crudo(filas))
    assert salida.loc[10, "kw"] == pytest.approx(30.0) and salida.loc[10, "kwh_adelante"] == pytest.approx(
        110.0
    )
