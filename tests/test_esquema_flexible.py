"""Reconocimiento de encabezados de otros locales: sinónimos, idiomas, unidades declaradas y fases."""

import pytest

from agente_energia.datos.esquema import ENCABEZADOS
from agente_energia.datos.sinonimos import (
    SINONIMOS,
    analizar_encabezado,
    familia_del_campo,
    parsear_unidad,
)
from tests.conftest import COLUMNAS_CRUDAS


def reconocer(texto):
    analizado = analizar_encabezado(texto)
    return analizado.campo, (analizado.unidad.texto if analizado.unidad else None)


@pytest.mark.parametrize(
    ("encabezado", "campo", "unidad"),
    [
        ("Potencia activa total (kW)", "p_raw", "kW"),
        ("Active Power [kW]", "p_raw", "kW"),
        ("P_kW", "p_raw", "kW"),
        ("Total kW", "p_raw", "kW"),
        ("ACTIVE_POWER_KW", "p_raw", "kW"),
        ("Potencia Activa (MW)", "p_raw", "MW"),
        ("Real power (W)", "p_raw", "W"),
        ("kW", "p_raw", "kW"),
        ("Potencia reactiva total (kvar)", "q_raw", "kvar"),
        ("Reactive Power [Mvar]", "q_raw", "Mvar"),
        ("Q_kvar", "q_raw", "kvar"),
        ("Potencia (kvar)", "q_raw", "kvar"),
        ("kWh imported", "kwh_adelante", "kWh"),
        ("Energía activa (kWh)", "kwh_adelante", "kWh"),
        ("Active Energy Import [MWh]", "kwh_adelante", "MWh"),
        ("Consumo (Wh)", "kwh_adelante", "Wh"),
        ("Energía activa exportada (kWh)", "kwh_atras", "kWh"),
        ("kWh exported", "kwh_atras", "kWh"),
        ("Energy active reverse", "kwh_atras", None),
        ("kvarh imported", "kvarh_adelante", "kvarh"),
        ("Energía reactiva (kvarh)", "kvarh_adelante", "kvarh"),
        ("Reactive energy export [kvarh]", "kvarh_atras", "kvarh"),
        ("Voltage L1-L2", "v_rs", None),
        ("Voltage L2-L3 (V)", "v_st", "V"),
        ("Voltage L3-L1", "v_rt", None),
        ("Voltaje entre RS", "v_rs", None),
        ("Tensión R-T (kV)", "v_rt", "kV"),
        ("V_ab", "v_rs", None),
        ("Vbc", "v_st", None),
        ("Vca [V]", "v_rt", "V"),
        ("Current L1", "i_r", None),
        ("Current L2 [A]", "i_s", "A"),
        ("Corriente de la fase T", "i_t", None),
        ("I_R (A)", "i_r", "A"),
        ("Ib", "i_s", None),
        ("Intensidad L3 (kA)", "i_t", "kA"),
        ("THD V L1", "thdv_a", None),
        ("THD_I_B (%)", "thdi_b", "%"),
        ("Total Harmonic Distortion Voltage L3", "thdv_c", None),
        ("THDi_A", "thdi_a", None),
        ("Fecha", "fecha", None),
        ("Date", "fecha", None),
        ("Hora", "hora", None),
        ("Time", "hora", None),
        ("Fecha y hora", "marca_tiempo", None),
        ("Timestamp", "marca_tiempo", None),
        ("datetime", "marca_tiempo", None),
        ("ts", "marca_tiempo", None),
        ("Date/Time", "marca_tiempo", None),
        ("Marca de tiempo", "marca_tiempo", None),
        ("Hora (HH:MM)", "hora", None),
        ("Fecha (dd/mm/aaaa)", "fecha", None),
        ("Potencia activa trifásica (kW)", "p_raw", "kW"),
        ("Energía exportada (kWh)", "kwh_atras", "kWh"),
        ("Energía (kWh)", "kwh_adelante", "kWh"),
        ("kWh", "kwh_adelante", "kWh"),
        ("Potencia (kW)", "p_raw", "kW"),
        ("  FECHA  ", "fecha", None),
        ("Tablero", "tablero", None),
        ("Panel", "tablero", None),
        ("Switchboard", "tablero", None),
        ("Punto de Medicion", "punto", None),
        ("Meter ID", "punto", None),
        ("Nombre del medidor", "punto", None),
        ("Measurement point", "punto", None),
        ("Circuito", "punto", None),
        ("Dispositivo", "dispositivo", None),
        ("Device type", "dispositivo", None),
        ("Tipo de medidor", "dispositivo", None),
        ("Meter model", "dispositivo", None),
    ],
)
def test_reconoce_los_encabezados_de_otros_locales(encabezado, campo, unidad):
    assert reconocer(encabezado) == (campo, unidad)


@pytest.mark.parametrize(
    "encabezado",
    [
        "Potencia aparente (kVA)",
        "Voltage L1-N",
        "Van",
        "Voltage max L1-L2",
        "Current avg",
        "Temperatura (°C)",
        "Frecuencia (Hz)",
        "Factor de potencia",
        "Observaciones",
        "Unnamed: 0",
        "Energía reactiva trifásica en kvarh de la zona",
    ],
)
def test_lo_que_no_es_del_contrato_no_se_reconoce(encabezado):
    assert analizar_encabezado(encabezado).campo is None


def test_una_tension_fase_neutro_se_explica_en_la_nota():
    assert "fase-neutro" in analizar_encabezado("Voltage L1-N").nota


def test_los_encabezados_originales_del_contrato_se_reconocen_con_las_tablas():
    reconocidos = {analizar_encabezado(texto).campo for texto in COLUMNAS_CRUDAS}
    assert reconocidos == set(ENCABEZADOS)


def test_un_nombre_generico_tiene_menos_rango_que_uno_especifico():
    especifico, generico = analizar_encabezado("Potencia activa"), analizar_encabezado("Potencia")
    assert especifico.campo == generico.campo == "p_raw"
    assert especifico.rango < generico.rango


def test_una_unidad_que_no_es_de_la_familia_no_cuenta_como_nombre_con_unidad():
    # «kWh» no es una unidad de potencia: «Consumo (kWh)» es un contador, no la potencia
    assert reconocer("Consumo (kWh)")[0] == "kwh_adelante"
    assert analizar_encabezado("(kWh)").campo == "kwh_adelante"


def test_las_tablas_no_se_pisan_entre_campos():
    vistas = {}
    for campo, sinonimos in SINONIMOS.items():
        for rango, frases in enumerate((sinonimos.fuertes, sinonimos.con_unidad, sinonimos.genericas)):
            for frase in frases:
                clave = (frozenset(frase.split()), rango, familia_del_campo(campo) if rango == 1 else None)
                assert clave not in vistas, f"{frase!r} de {campo} choca con {vistas[clave]}"
                vistas[clave] = campo


@pytest.mark.parametrize(
    ("texto", "pretty", "familia", "factor"),
    [
        ("kW", "kW", "potencia_activa", 1.0),
        ("KW", "kW", "potencia_activa", 1.0),
        ("W", "W", "potencia_activa", 1e-3),
        ("MW", "MW", "potencia_activa", 1e3),
        ("kvar", "kvar", "potencia_reactiva", 1.0),
        ("kVAr", "kvar", "potencia_reactiva", 1.0),
        ("var", "var", "potencia_reactiva", 1e-3),
        ("kWh", "kWh", "energia_activa", 1.0),
        ("kW·h", "kWh", "energia_activa", 1.0),
        ("MWh", "MWh", "energia_activa", 1e3),
        ("Wh", "Wh", "energia_activa", 1e-3),
        ("kvarh", "kvarh", "energia_reactiva", 1.0),
        ("varh", "varh", "energia_reactiva", 1e-3),
        ("V", "V", "tension", 1.0),
        ("kV", "kV", "tension", 1e3),
        ("A", "A", "corriente", 1.0),
        ("kA", "kA", "corriente", 1e3),
        ("mA", "mA", "corriente", 1e-3),
        ("%", "%", "distorsion", 1.0),
    ],
)
def test_parsear_unidad_da_la_familia_y_el_factor_a_la_unidad_canonica(texto, pretty, familia, factor):
    unidad = parsear_unidad(texto)
    assert (unidad.texto, unidad.familia, unidad.factor) == (pretty, familia, factor)


@pytest.mark.parametrize("texto", ["", "kVA", "Hz", "total", "°C", "xyz"])
def test_parsear_unidad_devuelve_none_para_lo_que_no_es_una_unidad_conocida(texto):
    assert parsear_unidad(texto) is None


def test_la_unidad_entre_parentesis_que_no_es_unidad_se_toma_como_palabras():
    assert reconocer("Voltage (L1-L2)") == ("v_rs", None)
    assert reconocer("Potencia activa (total) (kW)") == ("p_raw", "kW")
