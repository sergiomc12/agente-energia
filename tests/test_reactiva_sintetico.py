"""F07 con el generador sintético: sus tangentes por equipo son la verdad conocida.

Chiller 0,8 (inductivo), alumbrado -0,15 (capacitivo) y un general que suma todo más una carga base de tan 0,4
que no tiene submedidor.
"""

import numpy as np
import pandas as pd
import pytest

from agente_energia.datos.carga import normalizar
from agente_energia.herramientas.reactiva import (
    factor_potencia_con_carga,
    hallazgos_reactiva,
    origen_inductivo,
    reactiva_mensual,
    simular_ahorro,
)
from agente_energia.sintetico.generador import TANGENTE, ConfigSintetica, generar

KWH = "Consumo de energía activa hacia adelante"
KVARH_ADELANTE = "Consumo de energía reactiva hacia adelante"
KVARH_ATRAS = "Consumo de energía reactiva hacia atras"


@pytest.fixture(scope="module")
def sintetico():
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=30, semilla=11))
    limpio, _ = normalizar(crudo)
    return crudo, limpio


def energia_cruda(crudo, punto, columna):
    """Energía que dice el contador crudo entre su primera y su última lectura válida (el contador solo crece)."""
    lecturas = crudo[crudo["Punto de Medicion"] == punto][columna]
    validas = lecturas[lecturas > 0]
    return float(validas.max() - validas.min())


def fila_de(limpio, punto, **opciones):
    filas = [f for f in reactiva_mensual(limpio, puntos=[punto], **opciones)]
    assert len(filas) == 1
    return filas[0]


def test_el_chiller_tiene_la_tangente_conocida_y_su_exceso_es_la_diferencia_con_el_objetivo(sintetico):
    _, limpio = sintetico
    fila = fila_de(limpio, "S1 Chiller")
    assert fila.tan_phi == pytest.approx(TANGENTE["chiller"], rel=1e-3)
    assert fila.exceso_kvarh == pytest.approx((TANGENTE["chiller"] - 0.30) * fila.activa_kwh, rel=1e-3)
    assert fila.completo and fila.mes == "2026-04"


def test_con_un_objetivo_mayor_que_la_tangente_del_chiller_no_hay_exceso(sintetico):
    _, limpio = sintetico
    assert fila_de(limpio, "S1 Chiller", tan_phi_objetivo=0.9).exceso_kvarh == 0.0


@pytest.mark.parametrize("punto", ["S1 Alumbrado 1", "S1 Alumbrado 2"])
def test_el_alumbrado_capacitivo_no_tiene_reactiva_inductiva_ni_exceso(sintetico, punto):
    _, limpio = sintetico
    fila = fila_de(limpio, punto)
    assert fila.inductiva_kvarh == pytest.approx(0.0, abs=1e-6)
    assert fila.capacitiva_kvarh == pytest.approx(abs(TANGENTE["luz"]) * fila.activa_kwh, rel=2e-2)
    assert fila.exceso_kvarh == 0.0


def test_el_general_coincide_con_lo_que_dicen_los_contadores_crudos(sintetico):
    crudo, limpio = sintetico
    activa = energia_cruda(crudo, "S1 General", KWH)
    inductiva = energia_cruda(crudo, "S1 General", KVARH_ADELANTE)
    capacitiva = energia_cruda(crudo, "S1 General", KVARH_ATRAS)
    objetivo = 0.20  # el general queda bajo 0,30: con 0,20 sí hay exceso que comparar
    fila = fila_de(limpio, "S1 General", tan_phi_objetivo=objetivo)
    assert fila.activa_kwh == pytest.approx(activa, rel=1e-6)
    assert fila.inductiva_kvarh == pytest.approx(inductiva, rel=1e-6)
    assert fila.capacitiva_kvarh == pytest.approx(capacitiva, rel=1e-6)
    assert fila.exceso_kvarh == pytest.approx(inductiva - objetivo * activa, rel=1e-6)
    assert fila.exceso_kvarh > 0
    neto = fila_de(limpio, "S1 General", tan_phi_objetivo=objetivo, restar_capacitiva=True)
    assert neto.exceso_kvarh == pytest.approx(max(0.0, inductiva - capacitiva - objetivo * activa), rel=1e-6)
    assert neto.exceso_kvarh < fila.exceso_kvarh


def test_el_general_queda_bajo_el_objetivo_aunque_el_chiller_lo_supere(sintetico):
    """El alumbrado capacitivo y la carga base bajan la tan φ del general: el cobro se mira donde se factura."""
    _, limpio = sintetico
    general, chiller = fila_de(limpio, "S1 General"), fila_de(limpio, "S1 Chiller")
    assert general.tan_phi < 0.30 < chiller.tan_phi
    assert general.exceso_kvarh == 0.0 and chiller.exceso_kvarh > 0


def test_el_origen_del_inductivo_sale_del_chiller(sintetico):
    _, limpio = sintetico
    aportes = origen_inductivo(limpio, puntos=["S1 Chiller", "S1 Alumbrado 1", "S1 Alumbrado 2"])
    assert aportes[0].grupo == "S1 Chiller"
    assert aportes[0].pct_del_inductivo == pytest.approx(100.0)
    assert {a.grupo: round(a.pct_del_inductivo) for a in aportes[1:]} == {"S1 Alumbrado 1": 0, "S1 Alumbrado 2": 0}


def test_el_factor_de_potencia_con_carga_propia_coincide_con_la_tangente_conocida(sintetico):
    _, limpio = sintetico
    equipos = {e.punto: e for e in factor_potencia_con_carga(limpio)}
    chiller = equipos["S1 Chiller"]
    assert chiller.tan_phi_mediana == pytest.approx(TANGENTE["chiller"], rel=1e-3)
    assert chiller.factor_potencia == pytest.approx(1 / np.sqrt(1 + TANGENTE["chiller"] ** 2), rel=1e-3)
    assert chiller.caracter == "inductivo"
    luz = equipos["S1 Alumbrado 2"]
    assert luz.caracter == "capacitivo"
    assert luz.tan_phi_mediana == pytest.approx(TANGENTE["luz"], rel=2e-2)


def test_hallazgos_del_sintetico_solo_en_los_puntos_con_exceso(sintetico):
    _, limpio = sintetico
    hallazgos = hallazgos_reactiva(limpio)
    assert {h.punto for h in hallazgos} == {"S1 Chiller"}  # general y alumbrado quedan bajo el objetivo
    con_objetivo_bajo = {h.punto for h in hallazgos_reactiva(limpio, tan_phi_objetivo=0.2)}
    assert con_objetivo_bajo == {"S1 Chiller", "S1 General"}
    chiller = hallazgos[0]
    assert chiller.tipo == "exceso_reactiva" and chiller.severidad == "alta"  # 1 - 0,30/0,80 = 62 %
    assert chiller.evidencia["exceso_kvarh_mes"] == pytest.approx(fila_de(limpio, "S1 Chiller").exceso_kvarh, rel=1e-6)


def test_la_simulacion_del_chiller_necesita_a_lo_sumo_la_potencia_reactiva_sobre_el_objetivo(sintetico):
    _, limpio = sintetico
    sim = simular_ahorro(limpio, "S1 Chiller")
    maximo_sobre_objetivo = (limpio.loc[limpio["punto"] == "S1 Chiller", "kvar"] - 0.30 * limpio["kw"]).max()
    assert sim.determinable and sim.cubre_todo
    ampliacion = sim.meses[0].escala_serie  # el perfil se amplía unas décimas de % para cuadrar con el contador
    assert 0 < sim.kvar_libres_necesarios <= maximo_sobre_objetivo * ampliacion + 1e-6
    assert sim.kvarh_evitados_mes == pytest.approx(sim.exceso_kvarh_mes, rel=1e-3)


def test_un_periodo_de_una_semana_es_incompleto_y_se_proyecta():
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=7, semilla=3))
    limpio, _ = normalizar(crudo)
    fila = fila_de(limpio, "S1 Chiller")
    assert fila.completo is False
    assert fila.cobertura_pct == pytest.approx(100 * 7 / 30, rel=0.02)
    assert fila.exceso_kvarh_mes_equivalente == pytest.approx(fila.exceso_kvarh * 30 / 7, rel=0.02)
    h = next(h for h in hallazgos_reactiva(limpio) if h.punto == "S1 Chiller")
    assert h.evidencia["base_mensual"] == "periodo_parcial_proyectado"


def test_los_datos_del_sintetico_no_se_modifican(sintetico):
    _, limpio = sintetico
    antes = limpio.copy(deep=True)
    hallazgos_reactiva(limpio)
    pd.testing.assert_frame_equal(limpio, antes)
