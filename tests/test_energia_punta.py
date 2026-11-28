"""Hora punta con feriados y reparto uniforme de los huecos (validado contra facturas reales)."""

import pandas as pd
import pytest

from agente_energia.herramientas.energia import (
    CALENDARIO_2026,
    CalendarioPunta,
    energia_hp_hfp,
    es_hora_punta,
    incrementos_por_minuto,
)


def serie(valores, minutos, dia="2026-04-06"):
    indice = pd.DatetimeIndex([pd.Timestamp(f"{dia} {m}") for m in minutos])
    return pd.Series(valores, index=indice, dtype=float)


def test_incrementos_por_minuto_reparte_el_hueco_de_forma_uniforme():
    inc = incrementos_por_minuto(serie([100, 101, 104], ["00:00", "00:01", "00:04"]))
    assert inc.index.tolist() == list(pd.date_range("2026-04-06 00:00", periods=5, freq="min"))
    assert inc.tolist() == pytest.approx([0, 1, 1, 1, 1])


def test_incrementos_por_minuto_trata_los_ceros_como_faltantes():
    inc = incrementos_por_minuto(serie([100, 0, 102], ["00:00", "00:01", "00:02"]))
    assert inc.tolist() == pytest.approx([0, 1, 1])


def test_incrementos_por_minuto_no_cuenta_un_reinicio():
    inc = incrementos_por_minuto(serie([100, 101, 5, 6], ["00:00", "00:01", "00:02", "00:03"]))
    assert inc.tolist() == pytest.approx([0, 1, 0, 1])


def test_incrementos_por_minuto_sin_valores_validos_devuelve_serie_vacia():
    assert incrementos_por_minuto(serie([0, 0], ["00:00", "00:01"])).empty


def test_incrementos_por_minuto_no_modifica_la_entrada():
    original = serie([100, 101, 104], ["00:00", "00:01", "00:04"])
    copia = original.copy()
    incrementos_por_minuto(original)
    pd.testing.assert_series_equal(original, copia)


def test_un_hueco_que_cruza_el_inicio_de_la_punta_se_reparte_entre_hp_y_hfp():
    # 20 min sin datos (17:50 -> 18:10) con 20 kWh: 9 min caen antes de las 18:00 y 11 desde las 18:00
    inc = incrementos_por_minuto(serie([1000, 1020], ["17:50", "18:10"]))
    tabla = energia_hp_hfp(inc)
    assert tabla.loc["2026-04", "hp_kwh"] == pytest.approx(11.0)
    assert tabla.loc["2026-04", "hfp_kwh"] == pytest.approx(9.0)


def test_hora_punta_excluye_los_feriados_indicados():
    calendario = CalendarioPunta(feriados=("2026-04-06",))
    indice = pd.DatetimeIndex(["2026-04-06 19:00", "2026-04-07 19:00"])
    assert es_hora_punta(indice, calendario).tolist() == [False, True]


def test_calendario_2026_incluye_los_feriados_que_las_facturas_confirman():
    assert {"2026-04-02", "2026-04-03", "2026-05-01", "2026-06-29", "2026-07-23"} <= set(
        CALENDARIO_2026.feriados
    )
    assert {"2026-07-28", "2026-07-29", "2026-08-06"} <= set(CALENDARIO_2026.feriados)
    assert CALENDARIO_2026.dias == (0, 1, 2, 3, 4, 5)
