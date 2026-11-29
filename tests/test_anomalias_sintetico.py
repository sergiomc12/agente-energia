"""Las anomalías frente a la verdad conocida del generador sintético (varias semillas y sedes).

El generador inyecta, por sede: un chiller encendido de madrugada (consumo_nocturno), un salto de +80 kW en hora
punta (pico_hora_punta), un contador congelado con carga (contador_plano) y una lectura imposible (la cubre F04).
El medidor general suma al chiller, así que hereda el consumo nocturno y el pico: también cuentan como verdad.
"""

import dataclasses

import pandas as pd
import pytest

from agente_energia.datos.carga import normalizar
from agente_energia.evaluacion.emparejar import emparejar
from agente_energia.herramientas.anomalias import detectar_anomalias
from agente_energia.herramientas.calidad import hallazgos_p_kva
from agente_energia.sintetico.generador import ConfigSintetica, generar
from tests.test_anomalias_utiles import LUNES

SEMILLAS = (1, 2, 3, 4, 5, 6)
SEDES = 2  # 12 sedes-corrida; con 4 sedes el pico cae en sábado, que con 14 días no tiene base
DIAS = 14
TIPOS_F08 = ("consumo_nocturno", "pico_hora_punta", "contador_plano")
TOLERANCIA = pd.Timedelta(minutes=30)
RECALL_MINIMO = 0.9
PRECISION_MINIMA = 0.8
CLAVES_EXCESO = ("exceso_kwh", "exceso_kw_max", "duracion_h", "kwh_en_punta", "z_robusto", "base_kw", "observado_kw")


def verdad_con_el_general(anomalias):
    """Las inyectadas más su efecto en el medidor general de la sede, que suma al chiller."""
    heredadas = [
        dataclasses.replace(a, punto=f"{a.sede} General", detalle=a.detalle + " (visto en el general)")
        for a in anomalias
        if a.punto.endswith("Chiller") and a.tipo in ("consumo_nocturno", "pico_hora_punta")
    ]
    return [*anomalias, *heredadas]


@pytest.fixture(scope="module")
def corridas():
    resultado = []
    for semilla in SEMILLAS:
        crudo, anomalias, _ = generar(ConfigSintetica(sedes=SEDES, dias=DIAS, inicio=LUNES, semilla=semilla))
        df, _ = normalizar(crudo)
        calidad = hallazgos_p_kva(df)
        hallazgos = detectar_anomalias(df, hallazgos_calidad=calidad)
        resultado.append((df, anomalias, hallazgos, calidad))
    return resultado


@pytest.fixture(scope="module")
def evaluacion(corridas):
    """Una sola evaluación de todas las corridas juntas (los puntos de cada sede se llaman distinto)."""
    hallazgos, verdad = [], []
    for k, (_, anomalias, encontrados, _) in enumerate(corridas):
        renombrar = f"c{k}:"
        hallazgos += [h.model_copy(update={"punto": renombrar + h.punto}) for h in encontrados]
        verdad += [dataclasses.replace(a, punto=renombrar + a.punto) for a in verdad_con_el_general(anomalias)]
    return emparejar(hallazgos, verdad, TOLERANCIA, tipos=TIPOS_F08)


@pytest.mark.parametrize("tipo", TIPOS_F08)
def test_alto_recall_de_cada_tipo_de_anomalia_inyectada(evaluacion, tipo):
    metricas = evaluacion.por_tipo[tipo]
    assert metricas.recall >= RECALL_MINIMO, metricas


@pytest.mark.parametrize("tipo", TIPOS_F08)
def test_precision_razonable_de_cada_tipo_de_anomalia(evaluacion, tipo):
    metricas = evaluacion.por_tipo[tipo]
    assert metricas.precision >= PRECISION_MINIMA, metricas


def test_precision_y_recall_globales_de_los_tres_tipos(evaluacion):
    assert evaluacion.total.recall >= RECALL_MINIMO
    assert evaluacion.total.precision >= PRECISION_MINIMA


def test_los_puntos_sanos_no_reciben_consumo_nocturno_ni_pico_ni_desviacion(corridas):
    # Alumbrado 2 solo tiene el contador congelado (su potencia es normal): nada de lo demás debe marcarlo
    for _, _, hallazgos, _ in corridas:
        ajenos = [h for h in hallazgos if h.punto.endswith("Alumbrado 2") and h.tipo != "contador_plano"]
        assert ajenos == [], [(h.tipo, h.inicio) for h in ajenos]


def test_no_hay_desviaciones_sostenidas_donde_no_se_inyecto_ninguna(corridas):
    for _, _, hallazgos, _ in corridas:
        assert [h for h in hallazgos if h.tipo == "desviacion_sostenida"] == []


def test_f04_y_f08_se_emparejan_juntos_con_el_mismo_emparejador(corridas):
    df, anomalias, hallazgos, calidad = corridas[0]
    todo = emparejar([*hallazgos, *calidad], verdad_con_el_general(anomalias), TOLERANCIA)
    assert todo.por_tipo["lectura_imposible"].recall == 1.0
    assert todo.total.recall >= RECALL_MINIMO


def test_la_lectura_imposible_sin_el_filtro_de_calidad_se_ve_como_exceso_en_punta(corridas):
    # sin hallazgos_calidad, el kW inflado del alumbrado se lee como un pico: por eso F04 puede suprimirlo
    df, anomalias, _, calidad = corridas[0]
    sin_filtro = detectar_anomalias(df)
    con_filtro = detectar_anomalias(df, hallazgos_calidad=calidad)
    inflados = {a.punto for a in anomalias if a.tipo == "lectura_imposible"}
    assert len([h for h in sin_filtro if h.punto in inflados]) >= len([h for h in con_filtro if h.punto in inflados])


def test_el_contrato_de_evidencia_esta_completo_y_con_marcas_de_tiempo_reales(corridas):
    for _, _, hallazgos, _ in corridas:
        for h in hallazgos:
            assert isinstance(h.inicio, pd.Timestamp) and isinstance(h.fin, pd.Timestamp) and h.inicio < h.fin
            if h.tipo in ("consumo_nocturno", "pico_hora_punta"):
                assert all(clave in h.evidencia for clave in CLAVES_EXCESO), (h.tipo, h.evidencia)
            if h.tipo == "contador_plano":
                assert {"duracion_h", "kwh_no_registrados", "observado_kw"} <= set(h.evidencia)
            assert all(isinstance(v, int | float | str) for v in h.evidencia.values())
            assert h.evidencia["exceso_kwh"] >= 0.0
            assert h.evidencia["duracion_h"] > 0.0


def test_el_exceso_de_energia_coincide_con_lo_inyectado(corridas):
    # chiller: 110 kW durante 3 h (la base de madrugada es 0); pico: +80 kW durante media hora
    for _, anomalias, hallazgos, _ in corridas:
        for a in anomalias:
            if a.punto.endswith("Chiller") and a.tipo in ("consumo_nocturno", "pico_hora_punta"):
                esperado = 110.0 * 3 if a.tipo == "consumo_nocturno" else 80.0 * 0.5
                h = next(h for h in hallazgos if h.tipo == a.tipo and h.punto == a.punto)
                assert h.evidencia["exceso_kwh"] == pytest.approx(esperado, rel=0.3), (a.tipo, h.evidencia)
