"""El sintético sirve de verdad conocida: las herramientas deben coincidir con lo que se inyectó."""

import pytest

from agente_energia.datos.carga import normalizar
from agente_energia.herramientas.calidad import hallazgos_p_kva
from agente_energia.herramientas.energia import energia_por_periodo
from agente_energia.sintetico.generador import ConfigSintetica, generar

COLUMNA_KWH = "Consumo de energía activa hacia adelante"


@pytest.fixture(scope="module")
def datos():
    return generar(ConfigSintetica(sedes=2, dias=3, semilla=11))


def test_la_energia_calculada_coincide_con_la_del_contador_crudo(datos):
    crudo, _, _ = datos
    limpio, _ = normalizar(crudo)
    tabla = energia_por_periodo(limpio, factor_tope=None).sum()
    for sede in ("S1", "S2"):
        for punto, tolerancia in (
            (f"{sede} Chiller", 1e-9),
            (f"{sede} General", 1e-9),
            (f"{sede} Alumbrado 2", 0.01),
        ):
            contador = crudo[crudo["Punto de Medicion"] == punto][COLUMNA_KWH]
            validas = contador[contador > 0]  # el contador crece: primera y última lectura = mínimo y máximo
            esperado = validas.max() - validas.min()
            assert tabla[punto] == pytest.approx(esperado, rel=tolerancia), punto


def test_el_detector_encuentra_exactamente_la_lectura_imposible_inyectada(datos):
    crudo, anomalias, _ = datos
    limpio, _ = normalizar(crudo)
    hallazgos = hallazgos_p_kva(limpio)
    esperadas = {a.punto: a for a in anomalias if a.tipo == "lectura_imposible"}
    assert {h.punto for h in hallazgos} == set(esperadas)
    for h in hallazgos:
        assert h.inicio <= esperadas[h.punto].inicio and h.fin >= esperadas[h.punto].fin


def test_el_pico_en_hora_punta_nunca_cae_en_domingo():
    _, anomalias, _ = generar(ConfigSintetica(sedes=4, dias=7, semilla=5))
    picos = [a for a in anomalias if a.tipo == "pico_hora_punta"]
    assert len(picos) == 4
    assert all(a.inicio.day_of_week != 6 for a in picos)
