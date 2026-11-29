"""Simulador de ahorro de reactiva y hallazgos de F07 sobre perfiles construidos a mano."""

import math

import numpy as np
import pandas as pd
import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.ahorro import Tarifa, ahorro_de_hallazgo
from agente_energia.herramientas.reactiva import hallazgos_reactiva, reactiva_mensual, simular_ahorro
from tests.test_reactiva import (
    HORAS_ABRIL,
    INDICE_3_DIAS,
    INDICE_ABRIL,
    assert_error_accionable,
    construir_punto,
)
from tests.test_reactiva_banco import HIJOS, construir_jerarquia

EXCESO_PLANO = (130 - 0.3 * 100) * HORAS_ABRIL  # 100 kW y 130 kvar todo el mes


@pytest.fixture(scope="module")
def plano():
    return construir_punto("P-plano", INDICE_ABRIL, 100.0, 130.0)


@pytest.fixture(scope="module")
def escalonado():
    """Reactiva que alterna cada hora entre 70 y 130 kvar con 100 kW: por encima del objetivo, 40 y 100 kvar."""
    kvar = np.where(INDICE_ABRIL.hour % 2 == 0, 70.0, 130.0)
    return construir_punto("P-esc", INDICE_ABRIL, 100.0, kvar)


# ---------- simulador ----------


def test_con_perfil_plano_los_kvar_libres_necesarios_son_los_que_sobran_sobre_el_objetivo(plano):
    sim = simular_ahorro(plano, "P-plano")
    assert sim.determinable and sim.kvar_libres is None
    assert sim.kvar_libres_necesarios == pytest.approx(100.0, rel=1e-3)
    assert sim.exceso_kvarh_mes == pytest.approx(EXCESO_PLANO, rel=1e-3)
    assert sim.kvarh_evitados_mes == pytest.approx(sim.exceso_kvarh_mes)
    assert sim.exceso_residual_kvarh_mes == pytest.approx(0.0, abs=1e-6)
    assert sim.cubre_todo and sim.base_mensual == "meses_completos"


def test_con_kvar_libres_limitados_solo_se_evita_esa_parte(plano):
    sim = simular_ahorro(plano, "P-plano", kvar_libres=60.0)
    assert sim.kvar_libres == 60.0
    assert sim.kvarh_evitados_mes == pytest.approx(60 * HORAS_ABRIL, rel=1e-3)
    assert sim.exceso_residual_kvarh_mes == pytest.approx(EXCESO_PLANO - 60 * HORAS_ABRIL, rel=2e-3)
    assert sim.kvar_libres_necesarios == pytest.approx(100.0, rel=1e-3)  # lo necesario no depende del tope dado


def test_con_perfil_escalonado_el_tope_recorta_solo_los_picos(escalonado):
    exceso = (100 - 0.3 * 100) * HORAS_ABRIL  # reactiva media de 100 kvar menos el 30 % de 100 kW
    ilimitado = simular_ahorro(escalonado, "P-esc")
    assert ilimitado.exceso_kvarh_mes == pytest.approx(exceso, rel=2e-3)
    assert ilimitado.kvar_libres_necesarios == pytest.approx(100.0, rel=1e-3)
    con_40 = simular_ahorro(escalonado, "P-esc", kvar_libres=40.0)
    assert con_40.kvarh_evitados_mes == pytest.approx(40 * HORAS_ABRIL, rel=2e-3)
    assert con_40.exceso_residual_kvarh_mes == pytest.approx(exceso - 40 * HORAS_ABRIL, rel=5e-3)


def test_el_simulador_nunca_evita_mas_que_el_exceso(plano):
    sim = simular_ahorro(plano, "P-plano", kvar_libres=10_000.0)
    assert sim.kvarh_evitados_mes == pytest.approx(sim.exceso_kvarh_mes)
    assert sim.exceso_residual_kvarh_mes >= 0.0


def test_sin_exceso_no_hay_nada_que_evitar():
    df = construir_punto("P", INDICE_ABRIL, 100.0, 20.0)
    sim = simular_ahorro(df, "P")
    assert sim.determinable
    assert sim.exceso_kvarh_mes == 0.0 and sim.kvarh_evitados_mes == 0.0
    assert sim.kvar_libres_necesarios == 0.0


def test_la_simulacion_tambien_responde_al_tan_phi_objetivo(plano):
    sim = simular_ahorro(plano, "P-plano", tan_phi_objetivo=1.0)
    assert sim.exceso_kvarh_mes == pytest.approx((130 - 100) * HORAS_ABRIL, rel=1e-3)
    assert sim.kvar_libres_necesarios == pytest.approx(30.0, rel=1e-3)


def test_un_mes_incompleto_proyecta_el_periodo_y_lo_dice():
    df = construir_punto("P", INDICE_3_DIAS, 100.0, 130.0)
    sim = simular_ahorro(df, "P")
    assert sim.base_mensual == "periodo_parcial_proyectado"
    assert sim.exceso_kvarh_mes == pytest.approx(EXCESO_PLANO, rel=0.01)
    assert sim.kvarh_evitados_mes == pytest.approx(sim.exceso_kvarh_mes, rel=1e-3)


def test_si_el_perfil_instantaneo_no_explica_el_exceso_de_los_contadores_no_se_inventa_la_capacidad(plano):
    # el contador dice 130 kvar todo el mes, pero la serie solo los ve en una de cada diez lecturas (y 40 en el resto)
    kvar = np.where(np.arange(len(plano)) % 10 == 0, 130.0, 40.0)
    sim = simular_ahorro(plano.assign(kvar=kvar), "P-plano")
    assert sim.determinable
    assert sim.cubre_todo is False
    assert math.isnan(sim.kvar_libres_necesarios)
    assert sim.kvarh_evitados_mes == pytest.approx((0.1 * 100 + 0.9 * 10) * HORAS_ABRIL, rel=1e-3)
    assert sim.exceso_residual_kvarh_mes > 0
    assert any("no explica" in s for s in sim.supuestos)


def test_un_desfase_pequeno_entre_serie_y_contador_se_concilia_y_se_avisa(plano):
    cercano = plano.assign(kvar=125.0)  # la serie ve 95 kvar sobre el objetivo y el contador 100
    sim = simular_ahorro(cercano, "P-plano")
    assert sim.cubre_todo
    assert sim.kvar_libres_necesarios == pytest.approx(100.0, rel=2e-3)
    assert sim.kvarh_evitados_mes == pytest.approx(sim.exceso_kvarh_mes)
    assert any("amplió" in s for s in sim.supuestos)


def test_un_punto_sin_reactiva_no_se_puede_simular():
    df = construir_punto("P", INDICE_ABRIL, 100.0, 0.0, con_reactiva=False)
    sim = simular_ahorro(df, "P")
    assert sim.determinable is False
    assert "reactiva" in sim.motivo
    assert math.isnan(sim.kvarh_evitados_mes)


def test_los_supuestos_de_la_simulacion_estan_escritos(plano):
    supuestos = " ".join(simular_ahorro(plano, "P-plano").supuestos).lower()
    assert "seguimiento perfecto" in supuestos
    assert "0,30" in supuestos
    assert "transformadores" in supuestos
    assert "sin tope" in supuestos
    con_tope = " ".join(simular_ahorro(plano, "P-plano", kvar_libres=50.0).supuestos)
    assert "sin tope" not in con_tope.lower() and "50" in con_tope


def test_el_simulador_valida_sus_entradas(plano):
    with pytest.raises(ErrorDatos) as error:
        simular_ahorro(plano, "P-plano", kvar_libres=-1.0)
    assert_error_accionable(error)
    with pytest.raises(ErrorDatos):
        simular_ahorro(plano, "no-existe")
    with pytest.raises(ErrorDatos):
        simular_ahorro(plano, "P-plano", tan_phi_objetivo=-0.5)


def test_el_simulador_no_modifica_los_datos(plano):
    antes = plano.copy(deep=True)
    simular_ahorro(plano, "P-plano", kvar_libres=30.0)
    pd.testing.assert_frame_equal(plano, antes)


# ---------- hallazgos ----------


def test_hallazgo_de_exceso_con_la_evidencia_que_necesita_el_ahorro(plano):
    hallazgos = hallazgos_reactiva(plano)
    assert [h.tipo for h in hallazgos] == ["exceso_reactiva"]
    h = hallazgos[0]
    assert h.punto == "P-plano" and h.severidad == "alta"  # 1 - 0,30/1,30 = 77 % del inductivo es exceso
    assert h.inicio == INDICE_ABRIL[0] and h.fin == INDICE_ABRIL[-1]
    ev = h.evidencia
    assert ev["exceso_kvarh_mes"] == pytest.approx(EXCESO_PLANO, rel=1e-3)
    assert ev["exceso_kvarh_periodo"] == pytest.approx(EXCESO_PLANO, rel=1e-3)
    assert ev["tan_phi_objetivo"] == pytest.approx(0.30)
    assert ev["meses_completos"] == 1 and ev["meses_con_exceso"] == 1 and ev["meses_evaluados"] == 1
    assert ev["base_mensual"] == "meses_completos"
    assert ev["kvar_libres_necesarios"] == pytest.approx(100.0, rel=1e-3)
    assert ev["kvarh_evitables_mes"] == pytest.approx(EXCESO_PLANO, rel=1e-3)
    assert ev["tan_phi_medio"] == pytest.approx(1.3, rel=1e-3)
    assert "0,30" in ev["regla"]
    assert "tan" in h.explicacion and "kvarh" in h.explicacion


def test_la_severidad_depende_de_que_parte_del_inductivo_es_exceso(plano):
    media = hallazgos_reactiva(plano, tan_phi_objetivo=1.0)[0]  # 1 - 1,0/1,3 = 23 %
    baja = hallazgos_reactiva(plano, tan_phi_objetivo=1.2)[0]  # 1 - 1,2/1,3 = 8 %
    assert (media.severidad, baja.severidad) == ("media", "baja")


def test_no_hay_hallazgo_si_el_tan_phi_esta_bajo_el_objetivo():
    assert hallazgos_reactiva(construir_punto("P", INDICE_ABRIL, 100.0, 20.0)) == []


def test_un_punto_sin_reactiva_no_genera_hallazgo():
    assert hallazgos_reactiva(construir_punto("P", INDICE_ABRIL, 100.0, 0.0, con_reactiva=False)) == []


def test_los_hallazgos_se_pueden_limitar_a_los_puntos_de_facturacion():
    df = pd.concat(
        [construir_punto("General", INDICE_ABRIL, 100.0, 90.0), construir_punto("Hijo", INDICE_ABRIL, 40.0, 50.0)],
        ignore_index=True,
    )
    assert {h.punto for h in hallazgos_reactiva(df)} == {"General", "Hijo"}
    assert {h.punto for h in hallazgos_reactiva(df, puntos=["General"])} == {"General"}


def test_un_periodo_parcial_se_proyecta_y_se_dice_en_la_evidencia():
    h = hallazgos_reactiva(construir_punto("P", INDICE_3_DIAS, 100.0, 130.0))[0]
    assert h.evidencia["base_mensual"] == "periodo_parcial_proyectado"
    assert h.evidencia["meses_completos"] == 0
    assert h.evidencia["exceso_kvarh_mes"] == pytest.approx(EXCESO_PLANO, rel=0.01)
    assert h.evidencia["exceso_kvarh_periodo"] == pytest.approx((130 - 30) * 72, rel=1e-3)


def test_con_un_tope_de_kvar_libres_los_evitables_bajan(plano):
    h = hallazgos_reactiva(plano, kvar_libres=60.0)[0]
    assert h.evidencia["kvarh_evitables_mes"] == pytest.approx(60 * HORAS_ABRIL, rel=1e-3)
    assert h.evidencia["kvar_libres_supuestos"] == pytest.approx(60.0)


def test_los_meses_con_exceso_cuentan_solo_los_que_pasan_del_objetivo():
    ts = pd.date_range("2026-03-01", "2026-05-31 23:59", freq="min")
    kvar = np.where(ts.month == 4, 130.0, 20.0)  # solo abril se pasa
    h = hallazgos_reactiva(construir_punto("P", ts, 100.0, kvar))[0]
    ev = h.evidencia
    assert ev["meses_con_exceso"] == 1 and ev["meses_completos"] == 3 and ev["meses_evaluados"] == 3
    assert ev["exceso_kvarh_mes"] == pytest.approx(EXCESO_PLANO / 3, rel=2e-3)  # promedio con los meses en cero


def test_hallazgo_del_banco_solo_con_jerarquia_y_capacidad():
    df = construir_jerarquia()
    sin_capacidad = hallazgos_reactiva(df, puntos=["Padre"], hijos={"Padre": HIJOS})
    assert [h.tipo for h in sin_capacidad] == ["exceso_reactiva"]
    sin_jerarquia = hallazgos_reactiva(df, puntos=["Padre"], capacidad_kvar={"Padre": 140.0})
    assert [h.tipo for h in sin_jerarquia] == ["exceso_reactiva"]
    completo = hallazgos_reactiva(df, puntos=["Padre"], hijos={"Padre": HIJOS}, capacidad_kvar={"Padre": 140.0})
    assert [h.tipo for h in completo] == ["exceso_reactiva", "banco_condensadores"]


def test_el_hallazgo_del_banco_explica_y_lleva_la_evidencia_para_el_ahorro():
    df = construir_jerarquia()
    banco = hallazgos_reactiva(df, puntos=["Padre"], hijos={"Padre": HIJOS}, capacidad_kvar={"Padre": 140.0})[1]
    assert banco.punto == "Padre"
    assert banco.severidad == "alta"  # los 80 kvar libres superan los ~42 que hacen falta para llevar el exceso a cero
    ev = banco.evidencia
    assert ev["capacidad_kvar"] == pytest.approx(140.0)
    assert "0,30" in ev["regla"]
    assert ev["meseta_kvar"] == pytest.approx(60.0)
    assert ev["uso_pct_capacidad"] == pytest.approx(100 * 60 / 140)
    assert ev["kvar_libres"] == pytest.approx(80.0)
    assert ev["ventana_operacion"] == "09:00 a 23:00"
    assert ev["kvarh_evitables_mes"] > 0 and ev["base_mensual"] == "periodo_parcial_proyectado"
    assert "hipótesis" in banco.explicacion.lower() and "diferencia" in banco.explicacion


def test_un_banco_con_pocos_kvar_libres_para_lo_que_falta_es_severidad_media():
    df = construir_jerarquia(q_dia=230.0)  # al padre le sobran 128 kvar de día; con 125 de capacidad quedan 65 libres
    banco = hallazgos_reactiva(df, puntos=["Padre"], hijos={"Padre": HIJOS}, capacidad_kvar={"Padre": 125.0})[1]
    assert banco.severidad == "media"


def test_un_banco_adecuado_no_genera_hallazgo():
    df = construir_jerarquia()
    hallazgos = hallazgos_reactiva(df, puntos=["Padre"], hijos={"Padre": HIJOS}, capacidad_kvar={"Padre": 70.0})
    assert [h.tipo for h in hallazgos] == ["exceso_reactiva"]


def test_los_hallazgos_de_reactiva_alimentan_el_calculo_de_soles(plano):
    tarifa = Tarifa(precio_kwh_punta=0.55, precio_kwh_fuera_punta=0.28, precio_kw_hp_mes=52.0, precio_kvarh=0.06)
    h = hallazgos_reactiva(plano)[0]
    estimacion = ahorro_de_hallazgo(h, tarifa)
    assert estimacion.soles_mes.sin_igv == pytest.approx(h.evidencia["kvarh_evitables_mes"] * 0.06)
    assert estimacion.confianza == "media"  # un mes completo y supuestos de simulación
    assert estimacion.anualizado is False  # un solo mes con exceso: no se anualiza


def test_el_ahorro_del_banco_sale_de_los_kvarh_evitables():
    tarifa = Tarifa(precio_kwh_punta=0.55, precio_kwh_fuera_punta=0.28, precio_kw_hp_mes=52.0, precio_kvarh=0.06)
    df = construir_jerarquia()
    banco = hallazgos_reactiva(df, puntos=["Padre"], hijos={"Padre": HIJOS}, capacidad_kvar={"Padre": 140.0})[1]
    estimacion = ahorro_de_hallazgo(banco, tarifa)
    assert estimacion.soles_mes.sin_igv == pytest.approx(banco.evidencia["kvarh_evitables_mes"] * 0.06)
    assert estimacion.confianza == "baja"  # periodo parcial proyectado


def test_los_parametros_de_los_hallazgos_se_validan(plano):
    with pytest.raises(ErrorDatos):
        hallazgos_reactiva(plano, tan_phi_objetivo=float("nan"))
    with pytest.raises(ErrorDatos):
        hallazgos_reactiva(plano, kvar_libres=-3.0)
    with pytest.raises(ErrorDatos):
        hallazgos_reactiva(plano, hijos={"P-plano": ["no-existe"]}, capacidad_kvar={"P-plano": 50.0})


def test_hallazgos_reactiva_no_modifica_los_datos():
    df = construir_jerarquia()
    antes = df.copy(deep=True)
    hallazgos_reactiva(df, hijos={"Padre": HIJOS}, capacidad_kvar={"Padre": 140.0})
    pd.testing.assert_frame_equal(df, antes)


def test_sin_lecturas_instantaneas_el_exceso_de_los_contadores_no_se_puede_repartir(plano):
    sim = simular_ahorro(plano.assign(kw=np.nan, kvar=np.nan), "P-plano")
    assert sim.determinable is False
    assert "instantáneas" in sim.motivo
    assert math.isnan(sim.kvarh_evitados_mes)


def test_el_tope_minimo_que_alcanza_el_objetivo_se_resuelve_en_forma_cerrada():
    from agente_energia.herramientas.reactiva_simulador import _libres_para

    r = np.array([10.0, 20.0])
    assert _libres_para(r, 5.0) == pytest.approx(5.0)  # con L = 5 las dos lecturas aportan 5 y la media es 5
    assert _libres_para(r, 12.0) == pytest.approx(14.0)  # (10 + L) / 2 = 12
    assert _libres_para(r, 15.0) == pytest.approx(20.0)  # hace falta toda la reactiva
    assert math.isnan(_libres_para(r, 16.0))  # ni sin tope se llega a 16


def test_un_mes_con_una_sola_lectura_no_se_proyecta_ni_se_simula():
    indice = pd.date_range("2026-03-01", "2026-04-01 00:00", freq="min")  # abril solo tiene su primera lectura
    df = construir_punto("P", indice, 100.0, 130.0)
    abril = next(f for f in reactiva_mensual(df) if f.mes == "2026-04")
    assert abril.completo is False and math.isnan(abril.exceso_kvarh_mes_equivalente)
    sim = simular_ahorro(df, "P")
    assert sim.meses_evaluados == 1 and sim.meses[0].mes == "2026-03"
