"""Unidades declaradas en el encabezado: son un PRIOR que la física de F14 contrasta; la física manda.

Cada prueba parte del mismo archivo sintético, lo transforma (otros encabezados, otras unidades en los valores) y
comprueba que `normalizar` da el MISMO resultado que con el formato original.
"""

import numpy as np
import pandas as pd
import pytest

from agente_energia.datos.carga import normalizar
from agente_energia.datos.esquema import DispositivoDesconocido
from tests.csv_ajeno import (
    assert_mismo_resultado,
    con_encabezados,
    crudo_sintetico,
    encabezados_en_ingles,
    homogeneo,
    reescalar,
)

DISCREPA = "difiere de la unidad declarada en el encabezado"
DISPOSITIVO_4000A = "Analizador de red Trifásico - 4000A"
DISPOSITIVO_600A = "Analizador de red Trifasico - 600A - Pinza 1"
EN_W = {"p": 1000, "q": 1000, "energia": 1000, "energia_reactiva": 1000}
SIN_UNIDADES = {"p": None, "q": None, "e": None, "er": None, "v": None, "i": None}


@pytest.fixture(scope="module")
def base():
    crudo = crudo_sintetico()
    salida, reporte = normalizar(crudo)
    return crudo, salida, reporte


def foraneo(crudo, valores=None, **unidades):
    """El archivo homogéneo con encabezados en inglés; `valores` reescala los números, `unidades` el encabezado."""
    datos = homogeneo(crudo) if valores is None else reescalar(homogeneo(crudo), **valores)
    return con_encabezados(datos, encabezados_en_ingles(**unidades))


def avisos_de_discrepancia(reporte):
    return [aviso for aviso in reporte.advertencias if DISCREPA in aviso]


def test_unidades_declaradas_correctas_dan_el_mismo_resultado_y_ningun_aviso_de_discrepancia(base):
    crudo, esperado, _ = base
    salida, reporte = normalizar(foraneo(crudo))
    assert_mismo_resultado(salida, esperado)
    assert avisos_de_discrepancia(reporte) == []
    assert reporte.unidades_declaradas == {
        "p_raw": "kW",
        "q_raw": "kvar",
        "kwh_adelante": "kWh",
        "kwh_atras": "kWh",
        "kvarh_adelante": "kvarh",
        "kvarh_atras": "kvarh",
        "v_rs": "V",
        "v_st": "V",
        "v_rt": "V",
        "i_r": "A",
        "i_s": "A",
        "i_t": "A",
    }


def test_valores_en_w_var_y_wh_con_el_encabezado_que_lo_dice_coinciden_con_la_fisica(base):
    crudo, esperado, _ = base
    salida, reporte = normalizar(foraneo(crudo, EN_W, p="W", q="var", e="Wh", er="varh"))
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert avisos_de_discrepancia(reporte) == []
    assert {u.p_a_kw for u in reporte.unidades.values()} == {1e-3}


def test_valores_en_mw_con_el_encabezado_que_lo_dice(base):
    crudo, esperado, _ = base
    valores = {"p": 1e-3, "q": 1e-3, "energia": 1e-3, "energia_reactiva": 1e-3}
    salida, reporte = normalizar(foraneo(crudo, valores, p="MW", q="Mvar", e="MWh", er="Mvarh"))
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert avisos_de_discrepancia(reporte) == []


def test_un_encabezado_que_miente_pierde_frente_a_la_fisica_y_se_avisa(base):
    # los valores están en W, pero el encabezado dice kW: la física (V·I) manda
    crudo, esperado, _ = base
    salida, reporte = normalizar(foraneo(crudo, EN_W))  # encabezados con kW, kvar, kWh
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    avisos = avisos_de_discrepancia(reporte)
    assert avisos and all("se usó lo inferido" in aviso for aviso in avisos)
    assert any("potencia" in aviso and "x0.001" in aviso for aviso in avisos)
    assert any("contador" in aviso for aviso in avisos)


def test_sin_unidades_declaradas_se_usa_solo_la_inferencia_como_antes(base):
    crudo, esperado, _ = base
    salida, reporte = normalizar(foraneo(crudo, EN_W, **SIN_UNIDADES))
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert reporte.unidades_declaradas == {} and avisos_de_discrepancia(reporte) == []


def test_tension_en_kv_y_corriente_en_ka_se_llevan_a_voltios_y_amperios_una_sola_vez(base):
    crudo, esperado, _ = base
    salida, reporte = normalizar(foraneo(crudo, {"v": 1e-3, "i": 1e-3}, v="kV", i="kA"))
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert salida["v_rs"].median() == pytest.approx(esperado["v_rs"].median())
    assert reporte.unidades_declaradas["v_rs"] == "kV" and reporte.unidades_declaradas["i_r"] == "kA"


def test_corriente_en_miliamperios(base):
    crudo, esperado, _ = base
    salida, _ = normalizar(foraneo(crudo, {"i": 1000}, i="mA"))
    assert_mismo_resultado(salida, esperado, rtol=1e-6)


def test_una_tension_declarada_en_kv_que_en_realidad_esta_en_voltios_se_ignora_y_se_avisa(base):
    crudo, esperado, _ = base
    salida, reporte = normalizar(foraneo(crudo, v="kV"))  # los valores siguen en voltios
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert any("kV" in aviso and "implausible" in aviso for aviso in reporte.advertencias)
    assert "v_rs" not in reporte.unidades_declaradas


def test_contadores_hacia_adelante_y_atras_con_unidades_distintas_se_alinean(base):
    crudo, esperado, _ = base
    datos = homogeneo(crudo)
    adelante = "Consumo de energía activa hacia adelante"
    datos = datos.assign(**{adelante: datos[adelante] * 1000})  # el de adelante en Wh y el de atrás en kWh
    nuevos = {**encabezados_en_ingles(), adelante: "Active Energy Import [Wh]"}
    salida, reporte = normalizar(con_encabezados(datos, nuevos))
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert reporte.unidades_declaradas["kwh_adelante"] == "Wh" and reporte.unidades_declaradas["kwh_atras"] == "kWh"


def pocos_datos(crudo):
    """Un solo punto con 120 filas: no alcanzan para inferir unidades con física (se piden 200 con carga)."""
    return crudo[crudo["Punto de Medicion"] == "S1 Alumbrado 1"].head(120).assign(Dispositivo="Medidor propio")


def test_sin_datos_suficientes_ni_unidades_declaradas_falla_con_mensaje_accionable(base):
    crudo, _, _ = base
    sin_declarar = con_encabezados(homogeneo(pocos_datos(crudo)), encabezados_en_ingles(**SIN_UNIDADES))
    with pytest.raises(DispositivoDesconocido) as error:
        normalizar(sin_declarar)
    mensaje = str(error.value)
    assert "FIX" in mensaje and "encabezado" in mensaje and "Medidor propio" in mensaje


def test_sin_datos_suficientes_la_unidad_declarada_es_el_respaldo_con_confianza_baja(base):
    crudo, _, _ = base
    datos = pocos_datos(crudo)
    # la verdad: es un analizador de 600 A (activa en kW y reactiva en var), que la regla por nombre conoce
    verdad, _ = normalizar(datos.assign(Dispositivo=DISPOSITIVO_600A))
    salida, reporte = normalizar(foraneo(datos))
    np.testing.assert_allclose(salida["kw"], verdad["kw"], rtol=1e-9, equal_nan=True)
    np.testing.assert_allclose(salida["kvar"], verdad["kvar"], rtol=1e-9, equal_nan=True)
    unidades = reporte.unidades["Medidor propio"]
    assert unidades.confianza == "baja" and "declarada" in str(unidades.evidencia["fuente"])
    assert any("Medidor propio" in aviso and "no se pudieron verificar" in aviso for aviso in reporte.advertencias)


def test_sin_datos_suficientes_y_con_unidades_en_w_el_respaldo_convierte(base):
    crudo, _, _ = base
    datos = pocos_datos(crudo)
    en_kw, _ = normalizar(foraneo(datos))
    en_w, reporte = normalizar(foraneo(datos, EN_W, p="W", q="var", e="Wh", er="varh"))
    for columna in ("kw", "kvar", "kwh_adelante", "kvarh_adelante"):
        np.testing.assert_allclose(en_w[columna], en_kw[columna], rtol=1e-9, equal_nan=True, err_msg=columna)
    assert reporte.unidades["Medidor propio"].contador_a_kwh == 1e-3


def test_la_unidad_declarada_manda_sobre_la_regla_por_nombre_cuando_la_fisica_no_decide(base):
    crudo, _, _ = base
    datos = pocos_datos(crudo)
    declarado, _ = normalizar(foraneo(datos))
    con_nombre_4000a, reporte = normalizar(foraneo(datos).assign(**{"Device type": DISPOSITIVO_4000A}))
    np.testing.assert_allclose(con_nombre_4000a["kw"], declarado["kw"], rtol=1e-9, equal_nan=True)  # no x1000
    assert any("discrepa" in aviso and "regla por nombre" in aviso for aviso in reporte.advertencias)


def test_solo_con_el_contador_se_usa_la_unidad_declarada_o_se_asume_kwh(base):
    crudo, esperado, _ = base
    en_wh = reescalar(homogeneo(crudo), energia=1000, energia_reactiva=1000)
    solo_contador = en_wh.drop(columns=["Potencia activa total", "Potencia reactiva total"])
    salida, reporte = normalizar(con_encabezados(solo_contador, encabezados_en_ingles(e="Wh", er="varh")))
    assert salida["kw"].isna().all()
    np.testing.assert_allclose(salida["kwh_adelante"], esperado["kwh_adelante"], rtol=1e-9, equal_nan=True)
    assert any("potencia activa" in aviso for aviso in reporte.advertencias)
    sin_unidad, _ = normalizar(con_encabezados(solo_contador, encabezados_en_ingles(e=None, er=None)))
    assert sin_unidad["kwh_adelante"].median() == pytest.approx(1000 * esperado["kwh_adelante"].median())


def test_sin_tablero_ni_dispositivo_se_usa_el_propio_punto_y_cada_punto_se_infiere_aparte(base):
    crudo, esperado, _ = base
    salida, reporte = normalizar(foraneo(crudo).drop(columns=["Panel", "Device type"]))
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert (salida["tablero"] == salida["punto"]).all() and (salida["dispositivo"] == salida["punto"]).all()
    assert set(reporte.unidades) == set(salida["punto"])
    assert any("tablero" in aviso and "propio punto" in aviso for aviso in reporte.advertencias)
    assert any("dispositivo" in aviso and "propio punto" in aviso for aviso in reporte.advertencias)


def test_sin_reactiva_ni_tension_ni_corriente_se_usan_las_unidades_declaradas(base):
    crudo, esperado, _ = base
    minimo = foraneo(crudo)[["Date", "Time", "Meter ID", "Active Power [kW]", "Active Energy Import [kWh]"]]
    salida, reporte = normalizar(minimo)
    assert salida["kvar"].isna().all() and salida["v_rs"].isna().all()
    np.testing.assert_allclose(salida["kw"], esperado["kw"], rtol=1e-9, equal_nan=True)
    assert all(u.confianza == "baja" for u in reporte.unidades.values())


def test_sin_reactiva_ni_unidades_declaradas_falla_con_mensaje_accionable(base):
    crudo, _, _ = base
    minimo = foraneo(crudo, p=None, e=None)[["Date", "Time", "Meter ID", "Active Power", "Active Energy Import"]]
    with pytest.raises(DispositivoDesconocido) as error:
        normalizar(minimo)
    mensaje = str(error.value)
    assert "ERROR" in mensaje and "WHY" in mensaje and "FIX" in mensaje and "encabezado" in mensaje


def test_normalizar_no_modifica_la_entrada_con_unidades_declaradas(base):
    crudo, _, _ = base
    entrada = foraneo(crudo, {"v": 1e-3}, v="kV")
    copia = entrada.copy(deep=True)
    normalizar(entrada)
    pd.testing.assert_frame_equal(entrada, copia)
