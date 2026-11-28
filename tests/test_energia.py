import numpy as np
import pandas as pd
import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.energia import (
    CalendarioPunta,
    demanda_15min,
    energia_hp_hfp,
    energia_por_periodo,
    es_hora_punta,
    incrementos_contador,
    serie_total,
)


def minutos(inicio, n):
    return pd.date_range(inicio, periods=n, freq="min")


def test_incrementos_acumula_la_energia_a_traves_de_huecos():
    serie = pd.Series([100, 101, np.nan, np.nan, 104, 105.5], index=minutos("2026-04-01", 6))
    assert incrementos_contador(serie).tolist() == [0, 1, 0, 0, 3, 1.5]


def test_incrementos_no_cuenta_el_descenso_de_un_reinicio_real():
    serie = pd.Series([100, 101, 5, 6], index=minutos("2026-04-01", 4))
    assert incrementos_contador(serie).tolist() == [0, 1, 0, 1]


def test_incrementos_del_primer_valor_es_cero_aunque_haya_nan_antes():
    serie = pd.Series([np.nan, 50, 51], index=minutos("2026-04-01", 3))
    assert incrementos_contador(serie).tolist() == [0, 0, 1]


def test_incrementos_no_modifica_la_serie_de_entrada():
    serie = pd.Series([1.0, 2.0, np.nan, 4.0], index=minutos("2026-04-01", 4))
    copia = serie.copy()
    incrementos_contador(serie)
    pd.testing.assert_series_equal(serie, copia)


def test_energia_por_periodo_suma_por_punto_y_mes():
    ts = list(pd.date_range("2026-04-30 23:58", periods=4, freq="min"))  # cruza a mayo
    df = pd.DataFrame(
        {
            "ts": ts * 2,
            "punto": ["A"] * 4 + ["B"] * 4,
            "kwh_adelante": [10, 11, 12, 13, 100, 102, 104, 106],
        }
    )
    tabla = energia_por_periodo(df)
    assert tabla.loc["2026-04", "A"] == pytest.approx(1.0)  # 23:59 -> +1
    assert tabla.loc["2026-05", "A"] == pytest.approx(2.0)  # 00:00 y 00:01
    assert tabla.loc["2026-04", "B"] == pytest.approx(2.0)
    assert tabla.loc["2026-05", "B"] == pytest.approx(4.0)


def test_hora_punta_es_de_lunes_a_sabado_de_18_a_23():
    indice = pd.DatetimeIndex(
        [
            "2026-04-04 18:00",  # sabado
            "2026-04-05 19:00",  # domingo
            "2026-04-06 17:59",
            "2026-04-06 22:59",
            "2026-04-06 23:00",
        ]
    )
    assert es_hora_punta(indice).tolist() == [True, False, False, True, False]


def test_hora_punta_acepta_otro_calendario():
    solo_laborables = CalendarioPunta(dias=(0, 1, 2, 3, 4), desde=18, hasta=23)
    assert es_hora_punta(pd.DatetimeIndex(["2026-04-04 19:00"]), solo_laborables).tolist() == [False]


def test_demanda_15min_etiqueta_con_el_final_del_intervalo():
    serie = pd.Series([100.0] * 15 + [200.0] * 15, index=minutos("2026-04-01 10:00", 30))
    demanda = demanda_15min(serie)
    assert demanda.index.tolist() == [pd.Timestamp("2026-04-01 10:15"), pd.Timestamp("2026-04-01 10:30")]
    assert demanda.tolist() == [100.0, 200.0]


def test_demanda_15min_exige_minimo_de_minutos_validos():
    valores = [100.0] * 5 + [np.nan] * 10
    demanda = demanda_15min(pd.Series(valores, index=minutos("2026-04-01 10:00", 15)), min_validos=10)
    assert demanda.isna().all()


def test_energia_hp_hfp_reparte_por_calendario():
    # lunes 17:59, 18:00, 18:01: el incremento de cada minuto cae en HFP, HP, HP
    incrementos = pd.Series(
        [1.0, 2.0, 4.0], index=pd.DatetimeIndex(["2026-04-06 17:59", "2026-04-06 18:00", "2026-04-06 18:01"])
    )
    tabla = energia_hp_hfp(incrementos)
    assert tabla.loc["2026-04", "hp_kwh"] == pytest.approx(6.0)
    assert tabla.loc["2026-04", "hfp_kwh"] == pytest.approx(1.0)
    assert tabla.loc["2026-04", "hp_pct"] == pytest.approx(100 * 6 / 7)


def test_serie_total_suma_solo_cuando_estan_todos_los_puntos():
    ts = list(minutos("2026-04-01", 3))
    df = pd.DataFrame(
        {
            "ts": ts + ts,
            "punto": ["A"] * 3 + ["B"] * 3,
            "kw": [1.0, 2.0, 3.0, 10.0, np.nan, 30.0],
        }
    )
    total = serie_total(df, ["A", "B"], "kw")
    assert total.iloc[0] == 11.0 and np.isnan(total.iloc[1]) and total.iloc[2] == 33.0


def test_serie_total_rechaza_puntos_inexistentes():
    df = pd.DataFrame({"ts": minutos("2026-04-01", 1), "punto": ["A"], "kw": [1.0]})
    with pytest.raises(ErrorDatos) as error:
        serie_total(df, ["A", "Z"], "kw")
    assert "FIX" in str(error.value)
