"""Conversión de hallazgos a soles: tarifas validadas, funciones de valor y estimación por hallazgo.

Los precios de estas pruebas son inventados: ninguna cifra sale de un cliente real.
"""

import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.ahorro import (
    EstimacionAhorro,
    Monto,
    Tarifa,
    ahorro_de_hallazgo,
    ahorro_mover_de_punta_a_fuera,
    valor_energia,
    valor_exceso_reactiva,
    valor_recorte_demanda_hp,
)
from agente_energia.modelos import Hallazgo

PRECIOS = {
    "precio_kwh_punta": 0.55,
    "precio_kwh_fuera_punta": 0.28,
    "precio_kw_hp_mes": 52.0,
    "precio_kvarh": 0.06,
}


@pytest.fixture
def tarifa():
    return Tarifa(**PRECIOS)


def hallazgo(tipo, **evidencia):
    return Hallazgo(tipo=tipo, punto="P-1", severidad="media", explicacion="prueba", evidencia=evidencia)


def evidencia_evento(**cambios):
    """Evidencia que el detector de anomalías de consumo deja en sus hallazgos (contrato con F08)."""
    base = {
        "exceso_kwh": 240.0,
        "exceso_kw_max": 40.0,
        "duracion_h": 6.0,
        "kwh_en_punta": 0.0,
        "z_robusto": 8.2,
        "base_kw": 5.0,
        "observado_kw": 45.0,
    }
    base.update(cambios)
    return base


def assert_error_accionable(error):
    texto = str(error.value)
    assert "ERROR:" in texto and "WHY:" in texto and "FIX:" in texto


# ---------- Tarifa ----------


def test_tarifa_igv_por_defecto_es_18_por_ciento_y_la_moneda_es_soles(tarifa):
    assert tarifa.igv == pytest.approx(0.18)
    assert tarifa.moneda == "PEN"
    assert tarifa.tipo_cambio is None


def test_tarifa_es_inmutable(tarifa):
    with pytest.raises(Exception):  # noqa: B017 - pydantic lanza ValidationError al asignar a un modelo frozen
        tarifa.precio_kvarh = 1.0


@pytest.mark.parametrize("campo", list(PRECIOS))
def test_tarifa_rechaza_precios_negativos(campo):
    with pytest.raises(ErrorDatos) as error:
        Tarifa(**{**PRECIOS, campo: -0.01})
    assert_error_accionable(error)
    assert campo in str(error.value)


@pytest.mark.parametrize("campo", list(PRECIOS))
def test_tarifa_exige_todos_los_precios_sin_inventar_valores_por_defecto(campo):
    datos = {k: v for k, v in PRECIOS.items() if k != campo}
    with pytest.raises(ErrorDatos) as error:
        Tarifa(**datos)
    assert_error_accionable(error)
    assert campo in str(error.value)


@pytest.mark.parametrize("valor", [float("nan"), float("inf")])
def test_tarifa_rechaza_precios_no_finitos(valor):
    with pytest.raises(ErrorDatos) as error:
        Tarifa(**{**PRECIOS, "precio_kvarh": valor})
    assert_error_accionable(error)


@pytest.mark.parametrize("igv", [-0.1, 1.0, 1.5])
def test_tarifa_rechaza_igv_fuera_de_rango(igv):
    with pytest.raises(ErrorDatos) as error:
        Tarifa(**PRECIOS, igv=igv)
    assert_error_accionable(error)


def test_tarifa_en_dolares_exige_tipo_de_cambio_positivo():
    with pytest.raises(ErrorDatos) as error:
        Tarifa(**PRECIOS, moneda="USD")
    assert_error_accionable(error)
    with pytest.raises(ErrorDatos):
        Tarifa(**PRECIOS, moneda="USD", tipo_cambio=0.0)


def test_tarifa_rechaza_moneda_desconocida():
    with pytest.raises(ErrorDatos) as error:
        Tarifa(**PRECIOS, moneda="EUR")
    assert_error_accionable(error)


def test_tarifa_acepta_precios_en_cero():
    assert Tarifa(**{**PRECIOS, "precio_kvarh": 0.0}).precio_kvarh == 0.0


# ---------- funciones de valor ----------


def test_valor_energia_suma_punta_y_fuera_de_punta_con_y_sin_igv(tarifa):
    monto = valor_energia(100.0, 200.0, tarifa)
    assert isinstance(monto, Monto)
    assert monto.sin_igv == pytest.approx(100 * 0.55 + 200 * 0.28)
    assert monto.con_igv == pytest.approx(monto.sin_igv * 1.18, abs=0.01)


def test_valor_recorte_demanda_multiplica_kw_por_el_precio_mensual(tarifa):
    assert valor_recorte_demanda_hp(50.0, tarifa).sin_igv == pytest.approx(50 * 52.0)


def test_valor_exceso_reactiva_multiplica_kvarh_por_el_precio(tarifa):
    monto = valor_exceso_reactiva(20_000.0, tarifa)
    assert monto.sin_igv == pytest.approx(1200.0)
    assert monto.con_igv == pytest.approx(1416.0)


def test_ahorro_de_mover_de_punta_a_fuera_es_la_diferencia_de_precios(tarifa):
    assert ahorro_mover_de_punta_a_fuera(1000.0, tarifa).sin_igv == pytest.approx(1000 * (0.55 - 0.28))


def test_igv_cero_deja_iguales_los_dos_montos():
    monto = valor_exceso_reactiva(100.0, Tarifa(**PRECIOS, igv=0.0))
    assert monto.con_igv == monto.sin_igv


def test_precios_en_dolares_se_convierten_a_soles_con_el_tipo_de_cambio():
    dolares = Tarifa(**PRECIOS, moneda="USD", tipo_cambio=3.5)
    assert valor_exceso_reactiva(1000.0, dolares).sin_igv == pytest.approx(1000 * 0.06 * 3.5)


@pytest.mark.parametrize("valor", [-1.0, float("nan"), float("inf")])
def test_las_funciones_de_valor_rechazan_cantidades_invalidas(tarifa, valor):
    for llamada in (
        lambda: valor_energia(valor, 1.0, tarifa),
        lambda: valor_energia(1.0, valor, tarifa),
        lambda: valor_recorte_demanda_hp(valor, tarifa),
        lambda: valor_exceso_reactiva(valor, tarifa),
        lambda: ahorro_mover_de_punta_a_fuera(valor, tarifa),
    ):
        with pytest.raises(ErrorDatos) as error:
            llamada()
        assert_error_accionable(error)


def test_las_funciones_de_valor_no_aceptan_otra_cosa_que_una_tarifa():
    with pytest.raises(ErrorDatos) as error:
        valor_exceso_reactiva(10.0, {"precio_kvarh": 0.06})
    assert_error_accionable(error)


# ---------- hallazgos de reactiva ----------


def evidencia_pico():
    """Un pico de media hora en hora punta: 80 kW sobre la base, hasta 300 kW."""
    return evidencia_evento(exceso_kwh=40.0, kwh_en_punta=40.0, duracion_h=0.5, exceso_kw_max=80.0, observado_kw=300.0)


def evidencia_reactiva(**cambios):
    base = {
        "exceso_kvarh_mes": 20_000.0,
        "exceso_kvarh_periodo": 120_000.0,
        "meses_con_exceso": 6,
        "meses_completos": 6,
        "base_mensual": "meses_completos",
    }
    base.update(cambios)
    return base


def test_exceso_de_reactiva_se_valora_por_mes_y_se_anualiza_si_es_persistente(tarifa):
    estimacion = ahorro_de_hallazgo(hallazgo("exceso_reactiva", **evidencia_reactiva()), tarifa)
    assert isinstance(estimacion, EstimacionAhorro)
    assert estimacion.soles_mes.sin_igv == pytest.approx(1200.0)
    assert estimacion.soles_mes.con_igv == pytest.approx(1416.0)
    assert estimacion.soles_evento.sin_igv == pytest.approx(7200.0)
    assert estimacion.anualizado is True
    assert estimacion.soles_anio.sin_igv == pytest.approx(14_400.0)
    assert estimacion.confianza == "alta"
    assert any("tan" in s.lower() for s in estimacion.supuestos)


def test_con_kvarh_evitables_el_ahorro_es_lo_que_la_simulacion_evita(tarifa):
    evidencia = evidencia_reactiva(kvarh_evitables_mes=15_000.0)
    estimacion = ahorro_de_hallazgo(hallazgo("exceso_reactiva", **evidencia), tarifa)
    assert estimacion.soles_mes.sin_igv == pytest.approx(900.0)
    assert estimacion.confianza == "media"  # depende de los supuestos de la simulación
    assert estimacion.evidencia_usada["kvarh_evitables_mes"] == pytest.approx(15_000.0)


def test_exceso_de_reactiva_en_un_solo_mes_no_se_anualiza(tarifa):
    evidencia = evidencia_reactiva(meses_con_exceso=1, meses_completos=1)
    estimacion = ahorro_de_hallazgo(hallazgo("exceso_reactiva", **evidencia), tarifa)
    assert estimacion.anualizado is False
    assert estimacion.soles_anio is None
    assert estimacion.soles_mes is not None
    assert estimacion.confianza == "media"


def test_exceso_proyectado_de_un_periodo_parcial_tiene_confianza_baja(tarifa):
    evidencia = evidencia_reactiva(base_mensual="periodo_parcial_proyectado", meses_completos=0)
    estimacion = ahorro_de_hallazgo(hallazgo("exceso_reactiva", **evidencia), tarifa)
    assert estimacion.confianza == "baja"
    assert any("proyect" in s.lower() for s in estimacion.supuestos)


def test_exceso_de_reactiva_sin_cifra_mensual_es_no_determinable(tarifa):
    estimacion = ahorro_de_hallazgo(hallazgo("exceso_reactiva", meses_completos=3), tarifa)
    assert estimacion.confianza == "no_determinable"
    assert estimacion.soles_mes is None and estimacion.soles_anio is None and estimacion.soles_evento is None


def test_banco_de_condensadores_se_valora_con_los_kvarh_evitables(tarifa):
    evidencia = {"kvarh_evitables_mes": 10_000.0, "meses_con_exceso": 4, "meses_completos": 4}
    estimacion = ahorro_de_hallazgo(hallazgo("banco_condensadores", **evidencia), tarifa)
    assert estimacion.soles_mes.sin_igv == pytest.approx(600.0)
    assert estimacion.anualizado is True


def test_banco_de_condensadores_sin_simulacion_es_no_determinable(tarifa):
    estimacion = ahorro_de_hallazgo(hallazgo("banco_condensadores", capacidad_kvar=129.0), tarifa)
    assert estimacion.confianza == "no_determinable"


def test_el_ahorro_de_reactiva_aclara_que_los_submedidores_no_se_suman(tarifa):
    estimacion = ahorro_de_hallazgo(hallazgo("exceso_reactiva", **evidencia_reactiva()), tarifa)
    assert any("submedidor" in s.lower() or "padre" in s.lower() for s in estimacion.supuestos)


# ---------- hallazgos de consumo (contrato con F08) ----------


def test_un_evento_puntual_solo_tiene_soles_por_evento_y_no_se_anualiza(tarifa):
    estimacion = ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia_evento()), tarifa)
    assert estimacion.soles_evento.sin_igv == pytest.approx(240 * 0.28)
    assert estimacion.soles_mes is None and estimacion.soles_anio is None
    assert estimacion.anualizado is False
    assert any("puntual" in s.lower() for s in estimacion.supuestos)


def test_la_energia_en_punta_se_valora_al_precio_de_punta(tarifa):
    evidencia = evidencia_evento(exceso_kwh=100.0, kwh_en_punta=60.0)
    estimacion = ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia), tarifa)
    assert estimacion.soles_evento.sin_igv == pytest.approx(60 * 0.55 + 40 * 0.28)


def test_un_evento_recurrente_se_multiplica_por_las_veces_al_mes_y_se_anualiza(tarifa):
    estimacion = ahorro_de_hallazgo(
        hallazgo("consumo_nocturno", **evidencia_evento()), tarifa, recurrente=True, eventos_por_mes=4
    )
    assert estimacion.soles_mes.sin_igv == pytest.approx(4 * 240 * 0.28)
    assert estimacion.soles_anio.sin_igv == pytest.approx(12 * 4 * 240 * 0.28)
    assert estimacion.anualizado is True


def test_recurrente_sin_frecuencia_no_adivina_la_cifra_mensual(tarifa):
    estimacion = ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia_evento()), tarifa, recurrente=True)
    assert estimacion.soles_mes is None and estimacion.soles_anio is None
    assert estimacion.anualizado is False
    assert estimacion.soles_evento is not None
    assert any("frecuencia" in s.lower() for s in estimacion.supuestos)


def test_la_recurrencia_tambien_puede_venir_en_la_evidencia(tarifa):
    evidencia = evidencia_evento(recurrente=1, eventos_por_mes=2)
    estimacion = ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia), tarifa)
    assert estimacion.soles_mes.sin_igv == pytest.approx(2 * 240 * 0.28)


def test_un_evento_en_curso_proyecta_la_tasa_de_exceso_a_un_mes(tarifa):
    evidencia = evidencia_evento(exceso_kwh=2400.0, duracion_h=240.0)  # 10 kW de exceso medio
    estimacion = ahorro_de_hallazgo(hallazgo("desviacion_sostenida", **evidencia), tarifa, en_curso=True)
    assert estimacion.soles_mes.sin_igv == pytest.approx(10 * 730.5 * 0.28)
    assert estimacion.soles_anio.sin_igv == pytest.approx(12 * 10 * 730.5 * 0.28)
    assert estimacion.anualizado is True


def test_un_evento_en_curso_de_pocas_horas_no_se_proyecta(tarifa):
    estimacion = ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia_evento()), tarifa, en_curso=True)
    assert estimacion.soles_mes is None and estimacion.soles_anio is None
    assert any("proyectar" in s.lower() for s in estimacion.supuestos)


def test_evento_en_curso_reparte_la_punta_en_la_misma_proporcion(tarifa):
    evidencia = evidencia_evento(exceso_kwh=2400.0, duracion_h=240.0, kwh_en_punta=600.0)
    estimacion = ahorro_de_hallazgo(hallazgo("desviacion_sostenida", **evidencia), tarifa, en_curso=True)
    kwh_mes = 10 * 730.5
    assert estimacion.soles_mes.sin_igv == pytest.approx(0.25 * kwh_mes * 0.55 + 0.75 * kwh_mes * 0.28)


def test_sin_exceso_kwh_el_ahorro_es_no_determinable(tarifa):
    evidencia = evidencia_evento()
    del evidencia["exceso_kwh"]
    estimacion = ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia), tarifa)
    assert estimacion.confianza == "no_determinable"
    assert estimacion.soles_evento is None
    assert any("exceso_kwh" in s for s in estimacion.supuestos)


def test_sin_kwh_en_punta_se_valora_como_cota_inferior_a_precio_fuera_de_punta(tarifa):
    evidencia = evidencia_evento()
    del evidencia["kwh_en_punta"]
    estimacion = ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia), tarifa)
    assert estimacion.soles_evento.sin_igv == pytest.approx(240 * 0.28)
    assert estimacion.confianza == "baja"
    assert any("cota inferior" in s.lower() for s in estimacion.supuestos)


def test_la_confianza_de_un_evento_depende_del_z_robusto(tarifa):
    alta = ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia_evento(z_robusto=9.0)), tarifa)
    media = ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia_evento(z_robusto=4.0)), tarifa)
    baja = ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia_evento(z_robusto=1.5)), tarifa)
    assert (alta.confianza, media.confianza, baja.confianza) == ("alta", "media", "baja")


def test_evidencia_no_numerica_se_trata_como_ausente(tarifa):
    estimacion = ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia_evento(exceso_kwh="mucho")), tarifa)
    assert estimacion.confianza == "no_determinable"


def test_exceso_negativo_en_la_evidencia_es_no_determinable(tarifa):
    estimacion = ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia_evento(exceso_kwh=-5.0)), tarifa)
    assert estimacion.confianza == "no_determinable"


def test_el_pico_en_punta_no_promete_ahorro_de_demanda_sin_la_demanda_del_mes(tarifa):
    evidencia = evidencia_pico()
    estimacion = ahorro_de_hallazgo(hallazgo("pico_hora_punta", **evidencia), tarifa)
    assert estimacion.soles_demanda_mes is None
    assert estimacion.soles_evento.sin_igv == pytest.approx(40 * 0.55)
    assert any("demanda" in s.lower() and "máximo" in s.lower() for s in estimacion.supuestos)


def test_el_pico_que_puede_ser_el_maximo_del_mes_suma_la_demanda_como_cota_superior(tarifa):
    evidencia = evidencia_pico()
    estimacion = ahorro_de_hallazgo(hallazgo("pico_hora_punta", **evidencia), tarifa, demanda_hp_mes_kw=305.0)
    assert estimacion.soles_demanda_mes.sin_igv == pytest.approx(80 * 52.0)
    assert any("cota superior" in s.lower() for s in estimacion.supuestos)


def test_el_pico_muy_por_debajo_del_maximo_del_mes_no_cuenta_para_la_demanda(tarifa):
    evidencia = evidencia_pico()
    estimacion = ahorro_de_hallazgo(hallazgo("pico_hora_punta", **evidencia), tarifa, demanda_hp_mes_kw=400.0)
    assert estimacion.soles_demanda_mes is None


@pytest.mark.parametrize("tipo", ["lectura_imposible", "huecos", "contador_plano", "fase_muerta"])
def test_los_problemas_de_datos_no_tienen_ahorro_directo(tarifa, tipo):
    estimacion = ahorro_de_hallazgo(hallazgo(tipo, dias=2), tarifa)
    assert estimacion.confianza == "no_determinable"
    assert estimacion.soles_evento is None and estimacion.soles_mes is None and estimacion.soles_anio is None
    assert any("directo" in s.lower() for s in estimacion.supuestos)


def test_ahorro_de_hallazgo_exige_una_tarifa_valida():
    with pytest.raises(ErrorDatos) as error:
        ahorro_de_hallazgo(hallazgo("exceso_reactiva", **evidencia_reactiva()), None)
    assert_error_accionable(error)


def test_la_estimacion_no_modifica_el_hallazgo_ni_la_tarifa(tarifa):
    h = hallazgo("consumo_nocturno", **evidencia_evento())
    antes, tarifa_antes = h.model_dump(), tarifa.model_dump()
    ahorro_de_hallazgo(h, tarifa, recurrente=True, eventos_por_mes=3)
    assert h.model_dump() == antes and tarifa.model_dump() == tarifa_antes


def test_la_estimacion_es_inmutable_y_serializable(tarifa):
    estimacion = ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia_evento()), tarifa)
    with pytest.raises(Exception):  # noqa: B017
        estimacion.confianza = "alta"
    volcado = estimacion.model_dump()
    assert volcado["soles_evento"]["con_igv"] == pytest.approx(estimacion.soles_evento.con_igv)
    assert volcado["confianza"] == estimacion.confianza


def test_un_evento_sin_z_robusto_tiene_confianza_media(tarifa):
    evidencia = evidencia_evento()
    del evidencia["z_robusto"]
    assert ahorro_de_hallazgo(hallazgo("consumo_nocturno", **evidencia), tarifa).confianza == "media"
