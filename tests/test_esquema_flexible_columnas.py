"""Resolución de columnas: mapeo aplicado, columnas ignoradas, competencia entre candidatas y errores accionables."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.datos.esquema import ENCABEZADOS, ErrorEsquema, renombrar_columnas, resolver_columnas
from tests.conftest import COLUMNAS_CRUDAS


def tabla(columnas, filas=3):
    """Un DataFrame crudo con las columnas dadas: números en todas salvo en las de texto conocidas."""
    textuales = {"Fecha", "Hora", "Punto", "Meter ID", "Tablero", "Fecha y hora", "Timestamp", "Date", "Time"}
    return pd.DataFrame(
        {c: (["2026-04-01"] * filas if c in textuales else np.arange(filas, dtype=float)) for c in columnas}
    )


def assert_formato_accionable(error):
    mensaje = str(error.value)
    assert "ERROR" in mensaje and "WHY" in mensaje and "FIX" in mensaje


def test_los_encabezados_del_contrato_se_mapean_a_si_mismos_sin_avisos():
    esquema = resolver_columnas(pd.DataFrame(columns=COLUMNAS_CRUDAS))
    assert esquema.mapeo == {campo: ENCABEZADOS[campo] for campo in ENCABEZADOS}
    assert esquema.ignoradas == () and esquema.avisos == () and esquema.unidades == {}


def test_un_local_en_ingles_con_unidades_en_el_encabezado_se_reconoce():
    esquema = resolver_columnas(
        tabla(
            [
                "Timestamp",
                "Meter ID",
                "Active Power [kW]",
                "Reactive Power [kvar]",
                "kWh imported",
                "Voltage L1-L2",
                "Voltage L2-L3",
                "Voltage L3-L1",
                "Current L1",
                "Current L2",
                "Current L3",
            ]
        )
    )
    assert esquema.mapeo["marca_tiempo"] == "Timestamp" and esquema.mapeo["punto"] == "Meter ID"
    assert esquema.mapeo["p_raw"] == "Active Power [kW]" and esquema.mapeo["kwh_adelante"] == "kWh imported"
    assert esquema.mapeo["v_rt"] == "Voltage L3-L1" and esquema.mapeo["i_t"] == "Current L3"
    assert {c: u.texto for c, u in esquema.unidades.items()} == {"p_raw": "kW", "q_raw": "kvar", "kwh_adelante": "kWh"}


def test_el_orden_de_las_columnas_no_importa():
    columnas = ["kWh imported", "Active Power [kW]", "Meter ID", "Timestamp"]
    directo = resolver_columnas(tabla(columnas))
    invertido = resolver_columnas(tabla(list(reversed(columnas))))
    assert directo.mapeo == invertido.mapeo
    assert list(directo.tabla.columns) == list(invertido.tabla.columns)


def test_la_tabla_trae_todas_las_columnas_del_contrato_y_las_ausentes_en_nan():
    esquema = resolver_columnas(tabla(["Timestamp", "Meter ID", "Active Power [kW]"]))
    assert set(ENCABEZADOS) <= set(esquema.tabla.columns)
    assert esquema.tabla["q_raw"].isna().all() and esquema.tabla["tablero"].isna().all()
    assert "tablero" not in esquema.mapeo and "dispositivo" not in esquema.mapeo


def test_las_columnas_extra_se_ignoran_y_se_informan():
    esquema = resolver_columnas(tabla(["Timestamp", "Meter ID", "Active Power [kW]", "Temperatura (°C)", "Unnamed: 0"]))
    assert esquema.ignoradas == ("Temperatura (°C)", "Unnamed: 0")
    assert any("Temperatura" in aviso and "ignor" in aviso for aviso in esquema.avisos)


def test_el_nombre_original_con_tildes_y_mayusculas_se_reconoce():
    esquema = resolver_columnas(tabla(["FECHA Y HORA", "PUNTO", "POTENCIA ACTIVA TOTAL (kw)"]))
    assert esquema.mapeo["p_raw"] == "POTENCIA ACTIVA TOTAL (kw)" and esquema.unidades["p_raw"].texto == "kW"


def test_una_sola_columna_de_tiempo_va_a_marca_de_tiempo():
    esquema = resolver_columnas(tabla(["Timestamp", "Punto", "Total kW"]))
    assert "marca_tiempo" in esquema.tabla.columns and esquema.tabla["fecha"].isna().all()


def test_una_columna_fecha_sin_hora_se_trata_como_marca_de_tiempo():
    esquema = resolver_columnas(tabla(["Date", "Punto", "Total kW"]))
    assert esquema.mapeo["marca_tiempo"] == "Date" and "fecha" not in esquema.mapeo


def test_fecha_y_hora_separadas_se_mantienen_separadas():
    esquema = resolver_columnas(tabla(["Fecha", "Hora", "Punto", "Total kW"]))
    assert {"fecha", "hora"} <= set(esquema.mapeo) and "marca_tiempo" not in esquema.mapeo


def test_dos_columnas_que_compiten_por_el_mismo_campo_dan_un_error_que_las_lista():
    with pytest.raises(ErrorEsquema) as error:
        resolver_columnas(tabla(["Timestamp", "Punto", "Active Power [kW]", "Potencia activa total (W)"]))
    assert_formato_accionable(error)
    mensaje = str(error.value)
    assert "Active Power [kW]" in mensaje and "Potencia activa total (W)" in mensaje and "mapeo" in mensaje


def test_el_parametro_mapeo_resuelve_la_competencia():
    columnas = ["Timestamp", "Punto", "Active Power [kW]", "Potencia activa total (W)"]
    esquema = resolver_columnas(tabla(columnas), mapeo={"p_raw": "Potencia activa total (W)"})
    assert esquema.mapeo["p_raw"] == "Potencia activa total (W)"
    assert esquema.unidades["p_raw"].texto == "W"  # la unidad que cuenta es la de la columna elegida
    assert "Active Power [kW]" in esquema.ignoradas


def test_un_nombre_fuerte_gana_a_uno_generico_y_el_otro_se_ignora():
    esquema = resolver_columnas(tabla(["Timestamp", "Punto", "Potencia activa", "kW"]))
    assert esquema.mapeo["p_raw"] == "Potencia activa" and "kW" in esquema.ignoradas


def test_dos_nombres_genericos_compiten():
    with pytest.raises(ErrorEsquema):
        resolver_columnas(tabla(["Timestamp", "Punto", "Potencia", "P"]))


def test_un_nombre_generico_se_acepta_pero_se_avisa():
    esquema = resolver_columnas(tabla(["Timestamp", "Punto", "Potencia"]))
    assert esquema.mapeo["p_raw"] == "Potencia"
    assert any("genérico" in aviso and "Potencia" in aviso for aviso in esquema.avisos)


def test_columnas_repetidas_de_pandas_compiten_por_el_mismo_campo():
    crudo = pd.DataFrame(
        [["2026-04-01", "A", 1.0, 2.0]], columns=pd.Index(["Timestamp", "Punto", "Active Power [kW]", "x"])
    ).rename(columns={"x": "Active Power [kW].1"})
    with pytest.raises(ErrorEsquema) as error:
        resolver_columnas(crudo)
    assert "Active Power [kW].1" in str(error.value)


def test_marca_de_tiempo_y_fecha_hora_a_la_vez_piden_elegir():
    with pytest.raises(ErrorEsquema) as error:
        resolver_columnas(tabla(["Timestamp", "Fecha", "Hora", "Punto", "Total kW"]))
    assert_formato_accionable(error)
    assert "marca_tiempo" in str(error.value)


def test_se_puede_elegir_la_marca_de_tiempo_con_mapeo():
    columnas = ["Timestamp", "Fecha", "Hora", "Punto", "Total kW"]
    esquema = resolver_columnas(tabla(columnas), mapeo={"marca_tiempo": "Timestamp"})
    assert set(esquema.ignoradas) == {"Fecha", "Hora"} and "fecha" not in esquema.mapeo
    esquema = resolver_columnas(tabla(columnas), mapeo={"fecha": "Fecha", "hora": "Hora"})
    assert "Timestamp" in esquema.ignoradas and "marca_tiempo" not in esquema.mapeo


def test_mapeo_con_un_campo_desconocido_da_un_error_que_lista_los_validos():
    with pytest.raises(ErrorEsquema) as error:
        resolver_columnas(tabla(["Timestamp", "Punto", "Total kW"]), mapeo={"potencia": "Total kW"})
    assert_formato_accionable(error)
    assert "potencia" in str(error.value) and "p_raw" in str(error.value)


def test_mapeo_con_una_columna_inexistente_da_un_error_que_lista_las_que_hay():
    with pytest.raises(ErrorEsquema) as error:
        resolver_columnas(tabla(["Timestamp", "Punto", "Total kW"]), mapeo={"p_raw": "Potencia"})
    assert "Potencia" in str(error.value) and "Total kW" in str(error.value)


def test_mapeo_que_usa_dos_veces_la_misma_columna_es_un_error():
    with pytest.raises(ErrorEsquema):
        resolver_columnas(tabla(["Timestamp", "Punto", "Total kW"]), mapeo={"p_raw": "Total kW", "q_raw": "Total kW"})


def test_mapeo_acepta_una_columna_con_otro_nombre_y_otra_capitalizacion():
    esquema = resolver_columnas(tabla(["Timestamp", "Punto", "TOTAL KW", "Raro"]), mapeo={"q_raw": "raro"})
    assert esquema.mapeo["q_raw"] == "Raro"


def test_falta_el_punto_de_medicion_dice_que_falta_que_hay_y_que_se_parece():
    with pytest.raises(ErrorEsquema) as error:
        resolver_columnas(tabla(["Timestamp", "Nombre_Medidor_Fisico", "Total kW"]))
    assert_formato_accionable(error)
    mensaje = str(error.value)
    assert "Punto de Medicion" in mensaje  # lo que falta, con el encabezado esperado
    assert "Timestamp" in mensaje and "Total kW" in mensaje  # lo que sí se encontró
    assert "Nombre_Medidor_Fisico" in mensaje and "mapeo" in mensaje  # el mapeo más cercano


def test_falta_la_potencia_y_el_contador_dice_que_falta_una_de_las_dos():
    with pytest.raises(ErrorEsquema) as error:
        resolver_columnas(tabla(["Timestamp", "Punto", "Temperatura"]))
    mensaje = str(error.value)
    assert "Potencia activa total" in mensaje and "Consumo de energía activa hacia adelante" in mensaje


def test_falta_la_marca_de_tiempo_se_dice_con_las_dos_formas_de_darla():
    with pytest.raises(ErrorEsquema) as error:
        resolver_columnas(tabla(["Punto", "Total kW"]))
    mensaje = str(error.value)
    assert "marca de tiempo" in mensaje and "Fecha" in mensaje and "Hora" in mensaje


def test_solo_con_el_contador_basta():
    esquema = resolver_columnas(tabla(["Timestamp", "Punto", "kWh imported"]))
    assert "kwh_adelante" in esquema.mapeo and "p_raw" not in esquema.mapeo


def test_el_formato_ancho_se_detecta_y_se_rechaza_con_un_error_que_lo_dice():
    with pytest.raises(ErrorEsquema) as error:
        resolver_columnas(tabla(["Timestamp", "Chiller 1", "Chiller 2", "Alumbrado", "General"]))
    assert_formato_accionable(error)
    mensaje = str(error.value)
    assert "formato ancho" in mensaje and "Chiller 1" in mensaje and "una fila por lectura" in mensaje


def test_una_columna_numerica_sobrante_sin_punto_no_se_confunde_con_formato_ancho():
    with pytest.raises(ErrorEsquema) as error:
        resolver_columnas(tabla(["Timestamp", "Total kW", "Temperatura"]))
    assert "formato ancho" not in str(error.value)


def test_punto_unico_pone_el_nombre_a_un_archivo_de_un_solo_medidor():
    esquema = resolver_columnas(tabla(["Timestamp", "Total kW"]), punto_unico="Medidor general")
    assert set(esquema.tabla["punto"]) == {"Medidor general"}
    assert "punto" not in esquema.mapeo


def test_una_unidad_de_otra_familia_se_ignora_y_se_avisa():
    esquema = resolver_columnas(tabla(["Timestamp", "Punto", "Potencia activa total (kWh)"]))
    assert "p_raw" in esquema.mapeo and "p_raw" not in esquema.unidades
    assert any("kWh" in aviso and "potencia" in aviso.lower() for aviso in esquema.avisos)


def test_una_tension_fase_neutro_se_ignora_con_un_aviso_que_lo_explica():
    esquema = resolver_columnas(tabla(["Timestamp", "Punto", "Total kW", "Voltage L1-N"]))
    assert "Voltage L1-N" in esquema.ignoradas
    assert any("fase-neutro" in aviso for aviso in esquema.avisos)


def test_no_modifica_el_dataframe_de_entrada():
    crudo = tabla(["Timestamp", "Meter ID", "Active Power [kW]"])
    copia = crudo.copy(deep=True)
    resolver_columnas(crudo, mapeo={"p_raw": "Active Power [kW]"})
    pd.testing.assert_frame_equal(crudo, copia)


def test_columnas_con_nombres_numericos_no_rompen():
    crudo = pd.DataFrame({0: ["2026-04-01"], 1: ["A"], 2: [1.0], "Total kW": [1.0]})
    esquema = resolver_columnas(crudo.rename(columns={0: "Timestamp", 1: "Punto"}))
    assert "2" in esquema.ignoradas


def test_renombrar_columnas_sigue_devolviendo_la_tabla_canonica():
    df = renombrar_columnas(tabla(["Timestamp", "Meter ID", "Active Power [kW]"]))
    assert "punto" in df.columns and "p_raw" in df.columns
