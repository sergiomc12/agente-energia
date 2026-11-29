"""`normalizar` con el archivo de otro local da el MISMO resultado que con el formato original (energía y puntos)."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.datos.carga import normalizar
from agente_energia.datos.esquema import ErrorEsquema
from tests.csv_ajeno import (
    assert_mismo_resultado,
    con_encabezados,
    crudo_sintetico,
    encabezados_en_ingles,
    homogeneo,
    marca_de_tiempo,
)

SIN_UNIDADES = {"p": None, "q": None, "e": None, "er": None, "v": None, "i": None}


@pytest.fixture(scope="module")
def base():
    crudo = crudo_sintetico()
    salida, reporte = normalizar(crudo)
    return crudo, salida, reporte


def en_ingles(crudo, **unidades):
    return con_encabezados(homogeneo(crudo), encabezados_en_ingles(**unidades))


def con_marca(crudo, formato, **unidades):
    """El archivo en inglés con la fecha y la hora fundidas en una sola columna «Timestamp»."""
    return con_encabezados(marca_de_tiempo(homogeneo(crudo), formato), encabezados_en_ingles(**unidades))


def test_el_formato_original_sigue_dando_el_reporte_de_siempre(base):
    _, salida, reporte = base
    assert reporte.mapeo["punto"] == "Punto de Medicion" and reporte.columnas_ignoradas == ()
    assert reporte.unidades_declaradas == {} and reporte.formato_tiempo == "aaaa-mm-dd HH:MM"
    assert reporte.formato_archivo == {}
    assert reporte.filas_utiles == len(salida)


def test_encabezados_en_ingles_sin_unidades_dan_lo_mismo(base):
    crudo, esperado, _ = base
    salida, reporte = normalizar(en_ingles(crudo, **SIN_UNIDADES))
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert reporte.mapeo["p_raw"] == "Active Power" and reporte.mapeo["v_rs"] == "Voltage L1-L2"


def test_el_orden_de_las_columnas_y_las_columnas_extra_no_cambian_el_resultado(base):
    crudo, esperado, _ = base
    datos = en_ingles(crudo)
    datos = datos.assign(Temperatura=21.5, Observaciones="ok")
    barajado = datos[list(reversed(datos.columns))]
    salida, reporte = normalizar(barajado)
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert set(reporte.columnas_ignoradas) == {"Temperatura", "Observaciones"}
    assert any("Temperatura" in aviso and "ignor" in aviso for aviso in reporte.advertencias)


@pytest.mark.parametrize(
    "formato",
    ["%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y/%m/%d %H:%M"],
)
def test_marca_de_tiempo_unica_iso(base, formato):
    crudo, esperado, _ = base
    salida, reporte = normalizar(con_marca(crudo, formato))
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert reporte.mapeo["marca_tiempo"] == "Timestamp" and "fecha" not in reporte.mapeo


def test_marca_de_tiempo_con_zona_conserva_la_hora_escrita(base):
    crudo, esperado, _ = base
    datos = con_marca(crudo, "%Y-%m-%dT%H:%M:%S")
    datos = datos.assign(Timestamp=datos["Timestamp"] + "-05:00")
    salida, reporte = normalizar(datos)
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert any("zona" in aviso for aviso in reporte.advertencias)


@pytest.mark.parametrize("formato", ["%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S", "%d-%m-%Y %H:%M"])
def test_dia_primero_con_fechas_ambiguas_se_decide_con_los_datos(base, formato):
    # el archivo de prueba cubre del 1 al 3 de abril: día y mes son ≤ 12, así que dd/mm y mm/dd parsean
    crudo, esperado, _ = base
    salida, reporte = normalizar(con_marca(crudo, formato))
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert any("ambiguas" in aviso and "dd/mm/aaaa" in aviso for aviso in reporte.advertencias)


@pytest.mark.parametrize("formato", ["%m/%d/%Y %H:%M", "%m/%d/%Y %H:%M:%S"])
def test_mes_primero_con_fechas_ambiguas_se_decide_con_los_datos(base, formato):
    crudo, esperado, _ = base
    salida, reporte = normalizar(con_marca(crudo, formato))
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert any("ambiguas" in aviso and "mm/dd/aaaa" in aviso for aviso in reporte.advertencias)


def test_dayfirst_indicado_no_da_aviso_de_ambiguedad(base):
    crudo, esperado, _ = base
    salida, reporte = normalizar(con_marca(crudo, "%d/%m/%Y %H:%M"), dayfirst=True)
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert not any("ambiguas" in aviso for aviso in reporte.advertencias)
    assert reporte.formato_tiempo == "dd/mm/aaaa HH:MM"


def test_fecha_y_hora_en_dos_columnas_con_otro_formato(base):
    crudo, esperado, _ = base
    datos = en_ingles(crudo)
    ts = pd.to_datetime(homogeneo(crudo)["Fecha"] + " " + homogeneo(crudo)["Hora"])
    datos = datos.assign(Date=ts.dt.strftime("%d/%m/%Y"), Time=ts.dt.strftime("%H:%M:%S"))
    salida, _ = normalizar(datos)
    assert_mismo_resultado(salida, esperado, rtol=1e-6)


def test_fecha_con_dia_mayor_a_12_no_es_ambigua_aunque_no_sea_iso():
    crudo = crudo_sintetico()
    ts = pd.to_datetime(crudo["Fecha"] + " " + crudo["Hora"]) + pd.Timedelta(days=14)
    desplazado = crudo.drop(columns=["Fecha", "Hora"]).assign(Timestamp=ts.dt.strftime("%d/%m/%Y %H:%M"))
    salida, reporte = normalizar(desplazado)
    assert salida["ts"].min() == pd.Timestamp("2026-04-15 00:00")
    assert not any("ambiguas" in aviso for aviso in reporte.advertencias)


def test_segundos_variables_se_truncan_al_minuto_y_dan_el_mismo_resultado(base):
    crudo, esperado, _ = base
    datos = con_marca(crudo, "%Y-%m-%dT%H:%M:00")
    segundos = np.random.default_rng(3).integers(0, 60, len(datos))
    con_jitter = datos.assign(Timestamp=datos["Timestamp"].str[:-2] + [f"{s:02d}" for s in segundos])
    salida, reporte = normalizar(con_jitter)
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert any("segundos" in aviso for aviso in reporte.advertencias)


def test_lecturas_del_mismo_minuto_con_segundos_se_unen_como_duplicados():
    filas = []
    for punto in ("A", "B"):
        for minuto in range(300):
            for segundo in (5, 35):
                filas.append(
                    {
                        "Timestamp": f"2026-04-01 {minuto // 60:02d}:{minuto % 60:02d}:{segundo:02d}",
                        "Meter ID": punto,
                        "Total kW": 100.0 + segundo,
                        "kWh imported": 1000.0 + minuto * 1.5 + segundo / 60,
                    }
                )
    salida, reporte = normalizar(pd.DataFrame(filas))
    assert reporte.duplicados_eliminados == 600 and len(salida) == 600
    assert salida["kwh_adelante"].iloc[0] == pytest.approx(1000.0 + 35 / 60)  # el mayor de los dos contadores


def test_solo_fecha_con_una_lectura_por_dia_se_acepta_y_se_avisa():
    dias = pd.date_range("2026-04-13", periods=20)
    filas = [
        {"Date": d.strftime("%Y-%m-%d"), "Meter ID": "A", "Total kW": 100.0, "kWh imported": 1000.0 + 2400.0 * i}
        for i, d in enumerate(dias)
    ]
    salida, reporte = normalizar(pd.DataFrame(filas))
    assert len(salida) == 20 and reporte.cadencia_min == 1440.0
    assert any("solo trae la fecha" in aviso for aviso in reporte.advertencias)


def test_solo_fecha_con_muchas_lecturas_por_dia_delata_una_hora_perdida():
    filas = [{"Date": "2026-04-13", "Meter ID": "A", "Total kW": 100.0, "kWh imported": 1000.0 + i} for i in range(50)]
    with pytest.raises(ErrorEsquema) as error:
        normalizar(pd.DataFrame(filas))
    assert "hora" in str(error.value) and "FIX" in str(error.value)


def test_un_punto_numerico_se_trata_como_texto():
    filas = [
        {"Timestamp": f"2026-04-13 00:{m:02d}", "Meter ID": 1001, "Total kW": 100.0, "kWh imported": 1000.0 + m}
        for m in range(30)
    ]
    salida, reporte = normalizar(pd.DataFrame(filas))
    assert set(salida["punto"]) == {"1001"} and reporte.puntos == ("1001",)


def test_errores_de_esquema_llegan_desde_normalizar_con_formato_accionable(base):
    crudo, _, _ = base
    ingles = en_ingles(crudo)
    casos = {
        "ancho": ingles[["Date", "Time"]].assign(**{"Chiller 1": 1.0, "Chiller 2": 2.0}),
        "falta lo imprescindible": ingles[["Date", "Time", "Meter ID"]],
        "compiten": ingles.assign(**{"Potencia activa total (W)": 1.0}),
    }
    for nombre, datos in casos.items():
        with pytest.raises(ErrorEsquema) as error:
            normalizar(datos)
        mensaje = str(error.value)
        assert "ERROR" in mensaje and "WHY" in mensaje and "FIX" in mensaje, nombre


def test_fechas_ambiguas_sin_evidencia_piden_dayfirst_desde_normalizar():
    filas = [
        {
            "Timestamp": f"03/04/2026 {m // 60:02d}:{m % 60:02d}",
            "Meter ID": "A",
            "Total kW": 100.0,
            "kWh imported": 1000.0 + m,
        }
        for m in range(120)
    ]
    with pytest.raises(ErrorEsquema) as error:
        normalizar(pd.DataFrame(filas))
    assert "dayfirst" in str(error.value)
    salida, _ = normalizar(pd.DataFrame(filas), dayfirst=True)
    assert salida["ts"].min() == pd.Timestamp("2026-04-03 00:00")
