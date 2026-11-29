"""Casos límite del esquema flexible: contadores sin verificar, reactiva sin unidad, formato ancho y tiempo."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.datos.carga import normalizar
from agente_energia.datos.esquema import ErrorEsquema, resolver_columnas
from agente_energia.datos.sinonimos import analizar_encabezado, parsear_unidad
from agente_energia.datos.tiempo import parsear_marca_de_tiempo
from agente_energia.datos.unidades_declaradas import convertir_referencias
from tests.csv_ajeno import (
    con_encabezados,
    crudo_sintetico,
    encabezados_en_ingles,
    homogeneo,
    reescalar,
)


@pytest.fixture(scope="module")
def base():
    crudo = crudo_sintetico()
    salida, reporte = normalizar(crudo)
    return crudo, salida, reporte


def pocos_datos(crudo):
    return crudo[crudo["Punto de Medicion"] == "S1 Alumbrado 1"].head(120).assign(Dispositivo="Medidor propio")


def sin_potencia(crudo, **unidades):
    """Solo los contadores (sin potencia activa ni reactiva), con encabezados en inglés y sin columna de dispositivo."""
    en_wh = reescalar(homogeneo(crudo), energia=1000, energia_reactiva=1000)
    solo = en_wh.drop(columns=["Potencia activa total", "Potencia reactiva total"])
    return con_encabezados(solo, encabezados_en_ingles(**unidades)).drop(columns=["Device type"])


# --- contadores que la física no puede verificar ----------------------------------------------------------------------


def test_un_contador_que_no_cuadra_con_la_potencia_toma_la_unidad_declarada(base):
    # el avance de los contadores no es una potencia de mil de la integral (x7): la física no puede verificarlos y
    # lo único que queda es lo que dice el encabezado
    crudo, _, _ = base
    datos = homogeneo(crudo)
    columnas = [c for c in datos.columns if c.startswith("Consumo de energía")]
    datos = datos.assign(**{c: datos[c] * 7 for c in columnas})
    salida, reporte = normalizar(con_encabezados(datos, encabezados_en_ingles(e="Wh", er="varh")))
    assert {u.contador_a_kwh for u in reporte.unidades.values()} == {1e-3}
    assert {u.contador_reactivo_a_kvarh for u in reporte.unidades.values()} == {1e-3}
    assert any("no se pudo verificar" in a and "contador" in a and "Wh" in a for a in reporte.advertencias)
    maximo = homogeneo(crudo)["Consumo de energía activa hacia adelante"].max()
    assert salida["kwh_adelante"].max() == pytest.approx(7e-3 * maximo, rel=1e-6)


def test_solo_con_el_contador_y_sin_regla_por_nombre_se_usa_la_unidad_declarada(base):
    crudo, esperado, _ = base
    salida, reporte = normalizar(sin_potencia(crudo, e="Wh", er="varh"))
    np.testing.assert_allclose(salida["kwh_adelante"], esperado["kwh_adelante"], rtol=1e-9, equal_nan=True)
    assert any("no trae potencia activa" in aviso for aviso in reporte.advertencias)
    assert all(u.confianza == "baja" for u in reporte.unidades.values())


def test_solo_con_el_contador_sin_unidad_declarada_se_asume_kwh_y_se_dice(base):
    crudo, esperado, _ = base
    salida, reporte = normalizar(sin_potencia(crudo, e=None, er=None))
    assert salida["kwh_adelante"].median() == pytest.approx(1000 * esperado["kwh_adelante"].median())
    assert all("se asume kWh" in str(u.evidencia["fuente"]) for u in reporte.unidades.values())


def test_una_reactiva_sin_unidad_declarada_se_asume_kvar_y_se_avisa(base):
    crudo, _, _ = base
    datos = homogeneo(pocos_datos(crudo))
    salida, reporte = normalizar(con_encabezados(datos, encabezados_en_ingles(q=None)))
    assert reporte.unidades["Medidor propio"].q_a_kvar == 1.0
    assert any("reactiva" in a and "no declara unidad" in a and "kvar" in a for a in reporte.advertencias)
    assert salida["kvar"].notna().any()


def test_sin_reactiva_pero_con_tension_y_corriente_la_fisica_decide_la_activa(base):
    crudo, esperado, _ = base
    ingles = con_encabezados(homogeneo(crudo), encabezados_en_ingles())
    salida, reporte = normalizar(ingles.drop(columns=[c for c in ingles.columns if "Reactive" in c]))
    assert salida["kvar"].isna().all()
    np.testing.assert_allclose(salida["kw"], esperado["kw"], rtol=1e-9, equal_nan=True)
    assert {u.p_a_kw for u in reporte.unidades.values()} == {1.0}


def test_sin_contador_de_energia_se_avisa_que_no_se_detectan_ceros_falsos(base):
    crudo, esperado, _ = base
    ingles = con_encabezados(homogeneo(crudo), encabezados_en_ingles())
    salida, reporte = normalizar(ingles.drop(columns=[c for c in ingles.columns if "Energy" in c]))
    assert salida["kwh_adelante"].isna().all() and reporte.ceros_falsos == 0
    assert any("no trae contador" in aviso and "ceros falsos" in aviso for aviso in reporte.advertencias)
    assert len(salida) == len(esperado)


# --- tensión y corriente ----------------------------------------------------------------------------------------------


def test_una_tension_toda_vacia_con_unidad_declarada_no_rompe():
    df = pd.DataFrame({"v_rs": [np.nan, np.nan], "i_r": [1.0, 2.0]})
    unidades = {"v_rs": parsear_unidad("kV"), "i_r": parsear_unidad("kA")}
    salida, validas, avisos = convertir_referencias(df, unidades, {})
    assert salida["v_rs"].isna().all() and salida["i_r"].tolist() == [1000.0, 2000.0]
    assert set(validas) == {"v_rs", "i_r"} and avisos == []


# --- reconocimiento de nombres ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("encabezado", ["Voltage Current L1", "Current L1-L2", "THD V L1-L2", "Voltage L1"])
def test_combinaciones_de_magnitud_y_fase_que_no_existen_no_se_reconocen(encabezado):
    assert analizar_encabezado(encabezado).campo is None


def test_el_formato_ancho_tambien_se_detecta_con_numeros_como_texto():
    crudo = pd.DataFrame(
        {"Timestamp": ["2026-04-01 00:00"] * 3, "Chiller 1": ["1.5", "2.5", "3.5"], "Chiller 2": ["4", "5", "6"]}
    )
    with pytest.raises(ErrorEsquema) as error:
        resolver_columnas(crudo)
    assert "formato ancho" in str(error.value)


def test_columnas_de_texto_sin_punto_no_son_formato_ancho():
    crudo = pd.DataFrame({"Timestamp": ["2026-04-01 00:00"], "Nota": ["a"], "Otra": ["b"], "Total kW": [1.0]})
    with pytest.raises(ErrorEsquema) as error:
        resolver_columnas(crudo)
    assert "formato ancho" not in str(error.value)


# --- marca de tiempo -------------------------------------------------------------------------------------------------


def test_el_orden_mes_primero_gana_cuando_dia_primero_retrocede():
    # 01/02 y luego 02/01: mes primero da 2 ene -> 1 feb (creciente); día primero da 1 feb -> 2 ene (retrocede)
    valores = pd.Series(
        ["01/02/2026 00:00", "02/01/2026 00:00", "01/02/2026 00:01", "02/01/2026 00:01"], dtype="string"
    )
    resultado = parsear_marca_de_tiempo(valores, grupos=pd.Series(["A", "A", "B", "B"]))
    assert resultado.ts.iloc[0] == pd.Timestamp("2026-01-02")
    assert any("mm/dd/aaaa" in aviso for aviso in resultado.avisos)


def test_lecturas_mensuales_se_ven_regulares_de_las_dos_maneras_y_piden_dayfirst():
    # día primero: 5 abr, 5 may, 5 jun (mensual); mes primero: 4 may, 5 may, 6 may (diario). No hay evidencia
    valores = pd.Series(["05/04/2026 00:00", "05/05/2026 00:00", "05/06/2026 00:00"], dtype="string")
    with pytest.raises(ErrorEsquema) as error:
        parsear_marca_de_tiempo(valores)
    assert "dayfirst" in str(error.value)


def test_un_datetime_de_pandas_con_valores_vacios_da_error():
    entrada = pd.Series(pd.to_datetime(["2026-04-01 00:05", None]))
    with pytest.raises(ErrorEsquema) as error:
        parsear_marca_de_tiempo(entrada)
    assert "1 fila " in str(error.value)


def test_fecha_en_datetime_y_hora_en_texto_se_combinan():
    filas = {
        "Fecha": pd.to_datetime(["2026-04-13"] * 30),
        "Hora": [f"00:{m:02d}" for m in range(30)],
        "Punto de Medicion": ["A"] * 30,
        "Potencia activa total (kW)": [100.0] * 30,
        "Energía activa (kWh)": [1000.0 + m for m in range(30)],
    }
    salida, _ = normalizar(pd.DataFrame(filas))
    assert salida["ts"].iloc[0] == pd.Timestamp("2026-04-13 00:00") and salida["ts"].iloc[-1].minute == 29
