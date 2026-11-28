"""Robustez de energía y demanda: picos en el contador, orden, periodos sin datos y totales."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.energia import (
    demanda_15min,
    demanda_maxima,
    energia_hp_hfp,
    energia_por_periodo,
    incrementos_contador,
    serie_total,
)


def minutos(inicio, n):
    return pd.date_range(inicio, periods=n, freq="min")


def test_un_pico_aislado_hacia_abajo_no_genera_energia_fantasma():
    inc = incrementos_contador(pd.Series([100, 101, 5, 103, 104], index=minutos("2026-04-01", 5)))
    assert inc.tolist() == pytest.approx([0, 1, 0, 2, 1])


def test_un_pico_aislado_hacia_arriba_no_genera_energia_fantasma():
    inc = incrementos_contador(pd.Series([100, 101, 9999, 103, 104], index=minutos("2026-04-01", 5)))
    assert inc.tolist() == pytest.approx([0, 1, 0, 2, 1])


def test_un_salto_permanente_imposible_se_descarta_con_el_tope_fisico():
    serie = pd.Series([100, 101, 1101, 1102], index=minutos("2026-04-01", 4))
    assert incrementos_contador(serie, tope_kw=60).tolist() == pytest.approx([0, 1, 0, 1])


def test_el_tope_fisico_crece_con_el_tiempo_transcurrido_en_un_hueco():
    indice = pd.DatetimeIndex(["2026-04-01 00:00", "2026-04-01 01:00"])
    # 30 kWh en una hora es posible con un tope de 60 kW
    assert incrementos_contador(pd.Series([100.0, 130.0], index=indice), tope_kw=60).tolist() == [0, 30]


def test_incrementos_trata_ceros_y_negativos_como_faltantes():
    serie = pd.Series([100, 0, -5, 103], index=minutos("2026-04-01", 4))
    assert incrementos_contador(serie).tolist() == pytest.approx([0, 0, 0, 3])


def test_incrementos_exige_indice_ordenado():
    serie = pd.Series([100, 101, 102, 103], index=minutos("2026-04-01", 4)).iloc[[3, 1, 0, 2]]
    with pytest.raises(ErrorDatos) as error:
        incrementos_contador(serie)
    assert "FIX" in str(error.value)


def test_incrementos_exige_indice_unico():
    indice = pd.DatetimeIndex(["2026-04-01 00:00", "2026-04-01 00:00", "2026-04-01 00:01"])
    with pytest.raises(ErrorDatos):
        incrementos_contador(pd.Series([1.0, 2.0, 3.0], index=indice))


def frame_energia(**extra):
    ts = list(minutos("2026-04-01", 4))
    base = {
        "ts": ts * 2,
        "punto": ["A"] * 4 + ["B"] * 4,
        "kwh_adelante": [10, 11, 12, 13, 100, 102, 104, 106],
    }
    return pd.DataFrame(base | extra)


def test_energia_por_periodo_no_depende_del_orden_de_entrada():
    df = frame_energia()
    mezclado = df.sample(frac=1.0, random_state=3)
    pd.testing.assert_frame_equal(energia_por_periodo(df), energia_por_periodo(mezclado))


def test_energia_por_periodo_deja_nan_si_no_hay_lecturas_validas_en_el_periodo():
    ts = [
        pd.Timestamp("2026-04-30 23:58"),
        pd.Timestamp("2026-04-30 23:59"),
        pd.Timestamp("2026-05-01 00:00"),
        pd.Timestamp("2026-05-01 00:01"),
    ]
    df = pd.DataFrame({"ts": ts, "punto": "A", "kwh_adelante": [10.0, 11.0, np.nan, np.nan]})
    tabla = energia_por_periodo(df)
    assert tabla.loc["2026-04", "A"] == pytest.approx(1.0)
    assert np.isnan(tabla.loc["2026-05", "A"])


def test_energia_por_periodo_aplica_un_tope_derivado_de_la_potencia_del_punto():
    df = pd.DataFrame(
        {
            "ts": minutos("2026-04-01", 4),
            "punto": "A",
            "kwh_adelante": [100.0, 101.0, 1101.0, 1102.0],
            "kw": [50.0] * 4,
        }
    )
    assert energia_por_periodo(df, factor_tope=3.0).loc["2026-04", "A"] == pytest.approx(2.0)
    assert energia_por_periodo(df, factor_tope=None).loc["2026-04", "A"] == pytest.approx(1002.0)


def test_demanda_15min_acepta_exactamente_el_minimo_de_minutos_validos():
    serie = pd.Series([100.0] * 10 + [np.nan] * 5, index=minutos("2026-04-01 10:00", 15))
    assert demanda_15min(serie, min_validos=10).tolist() == [100.0]


def test_demanda_maxima_informa_los_intervalos_descartados():
    valores = [100.0] * 15 + [500.0] * 5 + [np.nan] * 10 + [200.0] * 15
    resultado = demanda_maxima(pd.Series(valores, index=minutos("2026-04-01 10:00", 45)))
    assert resultado.valor_kw == 200.0
    assert resultado.intervalo == pd.Timestamp("2026-04-01 10:45")
    assert resultado.intervalos_descartados == 1
    assert resultado.pct_descartado == pytest.approx(100 / 3)


def test_demanda_maxima_sin_intervalos_validos_devuelve_nan():
    resultado = demanda_maxima(pd.Series([np.nan] * 15, index=minutos("2026-04-01 10:00", 15)))
    assert np.isnan(resultado.valor_kw) and resultado.intervalos_descartados == 1


def test_serie_total_rechaza_puntos_repetidos():
    df = pd.DataFrame({"ts": minutos("2026-04-01", 2), "punto": "A", "kw": [1.0, 2.0]})
    with pytest.raises(ErrorDatos):
        serie_total(df, ["A", "A"], "kw")


def test_serie_total_rechaza_un_punto_sin_ningun_valor():
    ts = list(minutos("2026-04-01", 2))
    df = pd.DataFrame({"ts": ts * 2, "punto": ["A", "A", "B", "B"], "kw": [1.0, 2.0, np.nan, np.nan]})
    with pytest.raises(ErrorDatos) as error:
        serie_total(df, ["A", "B"], "kw")
    assert "FIX" in str(error.value)


def test_serie_total_rechaza_puntos_inexistentes_con_mensaje_legible():
    df = pd.DataFrame({"ts": minutos("2026-04-01", 1), "punto": ["A"], "kw": [1.0]})
    with pytest.raises(ErrorDatos) as error:
        serie_total(df, ["A", "Z"], "kw")
    assert "\n" in str(error.value) and "'Z'" in str(error.value)


def test_energia_hp_hfp_rechaza_incrementos_con_huecos():
    incrementos = pd.Series([1.0, 1.0], index=pd.DatetimeIndex(["2026-04-06 17:00", "2026-04-06 18:30"]))
    with pytest.raises(ErrorDatos) as error:
        energia_hp_hfp(incrementos)
    assert "incrementos_por_minuto" in str(error.value)
