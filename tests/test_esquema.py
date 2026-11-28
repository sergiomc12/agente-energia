import pandas as pd
import pytest

from agente_energia.datos.esquema import (
    DispositivoDesconocido,
    ErrorEsquema,
    normalizar_nombre,
    regla_unidad,
    renombrar_columnas,
)
from tests.conftest import COLUMNAS_CRUDAS


def test_normalizar_nombre_quita_tildes_mayusculas_y_espacios_repetidos():
    assert (
        normalizar_nombre("  Consumo de energía  activa HACIA adelante ")
        == "consumo de energia activa hacia adelante"
    )


def test_renombrar_columnas_devuelve_nombres_canonicos():
    df = renombrar_columnas(pd.DataFrame(columns=COLUMNAS_CRUDAS))
    esperadas = {
        "fecha",
        "hora",
        "tablero",
        "punto",
        "dispositivo",
        "p_raw",
        "q_raw",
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
        "thdv_a",
        "thdv_b",
        "thdv_c",
        "thdi_a",
        "thdi_b",
        "thdi_c",
    }
    assert esperadas <= set(df.columns)


def test_renombrar_columnas_tolera_orden_distinto_y_mayusculas():
    df = pd.DataFrame(columns=[c.upper() for c in reversed(COLUMNAS_CRUDAS)])
    assert "punto" in renombrar_columnas(df).columns


def test_renombrar_columnas_falla_con_mensaje_accionable_si_faltan_requeridas():
    with pytest.raises(ErrorEsquema) as error:
        renombrar_columnas(pd.DataFrame({"Fecha": ["2026-04-01"], "Hora": ["00:00"]}))
    mensaje = str(error.value)
    assert "ERROR" in mensaje and "WHY" in mensaje and "FIX" in mensaje
    assert "Punto de Medicion" in mensaje


def test_regla_4000a_potencia_en_megavatios_y_reactiva_en_kvar():
    regla = regla_unidad("Analizador de red Trifásico - 4000A")
    assert (regla.p_a_kw, regla.q_a_kvar) == (1000.0, 1.0)


def test_regla_600a_potencia_en_kw_y_reactiva_en_var():
    regla = regla_unidad("Analizador de red Trifasico - 600A - Pinza 3")
    assert (regla.p_a_kw, regla.q_a_kvar) == (1.0, 0.001)


def test_dispositivo_desconocido_falla_con_mensaje_accionable():
    with pytest.raises(DispositivoDesconocido) as error:
        regla_unidad("Medidor X-9000")
    assert "FIX" in str(error.value) and "Medidor X-9000" in str(error.value)
