"""Emparejador de hallazgos con anomalías inyectadas (arnés F12): por tipo, punto y solapamiento temporal."""

from datetime import timedelta

import pandas as pd
import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.evaluacion import ResultadoEmparejamiento, emparejar
from agente_energia.modelos import Hallazgo
from agente_energia.sintetico.generador import AnomaliaInyectada

TOL = pd.Timedelta(minutes=30)


def ts(texto):
    return pd.Timestamp(f"2026-05-13 {texto}")


def hallazgo(tipo, punto, inicio, fin, **extra):
    return Hallazgo(
        tipo=tipo, punto=punto, severidad="media", explicacion="x", inicio=ts(inicio) if inicio else None,
        fin=ts(fin) if fin else None, **extra,
    )  # fmt: skip


def inyectada(tipo, punto, inicio, fin):
    return AnomaliaInyectada(tipo, "S1", punto, ts(inicio), ts(fin), "inyectada")


# --- emparejamiento básico ------------------------------------------------------------------------


def test_un_hallazgo_que_coincide_en_tipo_punto_y_tiempo_es_verdadero_positivo():
    r = emparejar(
        [hallazgo("consumo_nocturno", "A", "01:00", "04:00")],
        [inyectada("consumo_nocturno", "A", "01:00", "04:00")],
        TOL,
    )
    assert isinstance(r, ResultadoEmparejamiento)
    assert (r.total.verdaderos_positivos, r.total.falsos_positivos, r.total.falsos_negativos) == (1, 0, 0)
    assert r.total.precision == 1.0 and r.total.recall == 1.0
    assert len(r.emparejados) == 1 and r.hallazgos_sin_pareja == () and r.anomalias_no_detectadas == ()


def test_un_hallazgo_sin_anomalia_es_falso_positivo_y_una_anomalia_sin_hallazgo_es_falso_negativo():
    r = emparejar(
        [hallazgo("pico_hora_punta", "A", "19:00", "19:30")],
        [inyectada("consumo_nocturno", "A", "01:00", "04:00")],
        TOL,
    )
    assert (r.total.verdaderos_positivos, r.total.falsos_positivos, r.total.falsos_negativos) == (0, 1, 1)
    assert r.total.precision == 0.0 and r.total.recall == 0.0
    assert len(r.hallazgos_sin_pareja) == 1 and len(r.anomalias_no_detectadas) == 1


def test_el_tipo_debe_coincidir():
    r = emparejar(
        [hallazgo("pico_hora_punta", "A", "01:00", "04:00")],
        [inyectada("consumo_nocturno", "A", "01:00", "04:00")],
        TOL,
    )
    assert r.total.verdaderos_positivos == 0


def test_el_punto_debe_coincidir():
    r = emparejar(
        [hallazgo("consumo_nocturno", "B", "01:00", "04:00")],
        [inyectada("consumo_nocturno", "A", "01:00", "04:00")],
        TOL,
    )
    assert r.total.verdaderos_positivos == 0


def test_la_tolerancia_admite_un_hallazgo_algo_desplazado():
    verdad = [inyectada("consumo_nocturno", "A", "01:00", "04:00")]
    cerca = hallazgo("consumo_nocturno", "A", "04:20", "05:00")  # empieza 20 min después de que termine
    lejos = hallazgo("consumo_nocturno", "A", "05:00", "06:00")
    assert emparejar([cerca], verdad, TOL).total.verdaderos_positivos == 1
    assert emparejar([lejos], verdad, TOL).total.verdaderos_positivos == 0
    assert emparejar([cerca], verdad, pd.Timedelta(0)).total.verdaderos_positivos == 0


def test_la_tolerancia_acepta_timedelta_de_python_y_texto():
    verdad = [inyectada("consumo_nocturno", "A", "01:00", "04:00")]
    h = [hallazgo("consumo_nocturno", "A", "04:20", "05:00")]
    assert emparejar(h, verdad, timedelta(minutes=30)).total.verdaderos_positivos == 1
    assert emparejar(h, verdad, "30min").total.verdaderos_positivos == 1


def test_un_hallazgo_largo_que_cubre_la_anomalia_cuenta():
    r = emparejar(
        [hallazgo("desviacion_sostenida", "A", "00:00", "23:59")],
        [inyectada("desviacion_sostenida", "A", "10:00", "12:00")],
        TOL,
    )
    assert r.total.verdaderos_positivos == 1


def test_cada_anomalia_se_empareja_una_sola_vez_y_el_hallazgo_repetido_es_falso_positivo():
    verdad = [inyectada("consumo_nocturno", "A", "01:00", "04:00")]
    hallazgos = [
        hallazgo("consumo_nocturno", "A", "01:00", "03:00"),
        hallazgo("consumo_nocturno", "A", "03:00", "04:00"),
    ]
    r = emparejar(hallazgos, verdad, TOL)
    assert (r.total.verdaderos_positivos, r.total.falsos_positivos) == (1, 1)
    assert r.total.precision == 0.5
    assert r.duplicados == 1


def test_el_emparejamiento_es_uno_a_uno_y_prefiere_el_mayor_solapamiento():
    verdad = [
        inyectada("consumo_nocturno", "A", "01:00", "03:00"),
        inyectada("consumo_nocturno", "A", "03:00", "05:00"),
    ]
    hallazgos = [
        hallazgo("consumo_nocturno", "A", "01:00", "03:00"),
        hallazgo("consumo_nocturno", "A", "03:00", "05:00"),
    ]
    r = emparejar(hallazgos, verdad, pd.Timedelta(0))
    assert r.total.verdaderos_positivos == 2
    pares = {(h.inicio, a.inicio) for h, a in r.emparejados}
    assert pares == {(ts("01:00"), ts("01:00")), (ts("03:00"), ts("03:00"))}


def test_un_hallazgo_sin_fechas_se_empareja_solo_por_tipo_y_punto():
    r = emparejar([hallazgo("fase_muerta", "A", None, None)], [inyectada("fase_muerta", "A", "01:00", "04:00")], TOL)
    assert r.total.verdaderos_positivos == 1


# --- métricas por tipo y global -------------------------------------------------------------------


def test_las_metricas_se_separan_por_tipo_y_se_suman_en_el_total():
    verdad = [inyectada("consumo_nocturno", "A", "01:00", "04:00"), inyectada("pico_hora_punta", "A", "19:00", "19:30")]
    hallazgos = [
        hallazgo("consumo_nocturno", "A", "01:00", "04:00"),
        hallazgo("pico_hora_punta", "B", "19:00", "19:30"),  # punto equivocado
    ]
    r = emparejar(hallazgos, verdad, TOL)
    assert (r.por_tipo["consumo_nocturno"].verdaderos_positivos, r.por_tipo["consumo_nocturno"].precision) == (1, 1.0)
    assert (r.por_tipo["pico_hora_punta"].falsos_positivos, r.por_tipo["pico_hora_punta"].falsos_negativos) == (1, 1)
    assert r.total.precision == 0.5 and r.total.recall == 0.5


def test_sin_hallazgos_la_precision_es_indefinida_y_sin_anomalias_el_recall_tambien():
    sin_hallazgos = emparejar([], [inyectada("consumo_nocturno", "A", "01:00", "04:00")], TOL)
    assert sin_hallazgos.total.precision is None and sin_hallazgos.total.recall == 0.0
    sin_verdad = emparejar([hallazgo("consumo_nocturno", "A", "01:00", "04:00")], [], TOL)
    assert sin_verdad.total.recall is None and sin_verdad.total.precision == 0.0
    vacio = emparejar([], [], TOL)
    assert vacio.total.precision is None and vacio.total.recall is None and vacio.por_tipo == {}


def test_se_pueden_evaluar_solo_algunos_tipos():
    verdad = [
        inyectada("consumo_nocturno", "A", "01:00", "04:00"),
        inyectada("lectura_imposible", "A", "00:00", "23:59"),
    ]
    hallazgos = [hallazgo("consumo_nocturno", "A", "01:00", "04:00"), hallazgo("huecos", "A", "02:00", "03:00")]
    r = emparejar(hallazgos, verdad, TOL, tipos=("consumo_nocturno",))
    assert set(r.por_tipo) == {"consumo_nocturno"}
    assert (r.total.verdaderos_positivos, r.total.falsos_positivos, r.total.falsos_negativos) == (1, 0, 0)


def test_acepta_hallazgos_de_calidad_y_de_anomalias_a_la_vez():
    # la lectura imposible la cubre F04 (hallazgos_p_kva) y el resto F08: el mismo emparejador sirve para ambos
    verdad = [inyectada("lectura_imposible", "A", "00:00", "23:59"), inyectada("contador_plano", "B", "10:00", "13:00")]
    hallazgos = [
        hallazgo("lectura_imposible", "A", "00:00", "23:59"),
        hallazgo("contador_plano", "B", "10:00", "12:59"),
    ]
    r = emparejar(hallazgos, verdad, TOL)
    assert r.total.recall == 1.0 and r.total.precision == 1.0
    assert set(r.por_tipo) == {"lectura_imposible", "contador_plano"}


def test_el_resultado_no_modifica_las_entradas_y_acepta_cualquier_secuencia():
    hallazgos = (hallazgo("consumo_nocturno", "A", "01:00", "04:00"),)
    verdad = (inyectada("consumo_nocturno", "A", "01:00", "04:00"),)
    r = emparejar(iter(hallazgos), iter(verdad), TOL)
    assert r.total.verdaderos_positivos == 1
    assert hallazgos[0].inicio == ts("01:00")


# --- errores accionables --------------------------------------------------------------------------


def test_una_tolerancia_negativa_falla_con_error_accionable():
    with pytest.raises(ErrorDatos) as error:
        emparejar([], [], pd.Timedelta(minutes=-1))
    assert all(palabra in str(error.value) for palabra in ("ERROR", "WHY", "FIX"))


def test_una_tolerancia_ilegible_falla_con_error_accionable():
    with pytest.raises(ErrorDatos, match="FIX"):
        emparejar([], [], "mucho")


def test_un_hallazgo_con_fin_anterior_al_inicio_falla_con_error_accionable():
    malo = hallazgo("consumo_nocturno", "A", "05:00", "01:00")
    with pytest.raises(ErrorDatos, match="WHY"):
        emparejar([malo], [], TOL)
