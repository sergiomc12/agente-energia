"""Detección de potencia mayor que la aparente: por día, y sin confundir 'sano' con 'no evaluable'."""

import pandas as pd

from agente_energia.herramientas.calidad import (
    hallazgos_p_kva,
    puntos_no_determinables,
    relacion_p_kva,
)
from tests.test_calidad import tablero


def dos_dias(kw_dia1, kw_dia2):
    primero = tablero(kw_dia1, n=1440)
    segundo = tablero(kw_dia2, n=1440).assign(ts=pd.date_range("2026-04-02", periods=1440, freq="min"))
    return pd.concat([primero, segundo], ignore_index=True)


def test_detecta_un_dia_con_lectura_imposible_entre_dias_normales():
    hallazgos = hallazgos_p_kva(dos_dias(55.0, 85.0))
    assert len(hallazgos) == 1
    assert hallazgos[0].inicio == pd.Timestamp("2026-04-02")
    assert hallazgos[0].fin == pd.Timestamp("2026-04-03")


def test_une_los_dias_consecutivos_en_un_solo_hallazgo():
    df = pd.concat([dos_dias(85.0, 85.0)], ignore_index=True)
    hallazgos = hallazgos_p_kva(df)
    assert len(hallazgos) == 1
    assert hallazgos[0].inicio == pd.Timestamp("2026-04-01") and hallazgos[0].fin == pd.Timestamp(
        "2026-04-03"
    )


def test_un_punto_con_corriente_baja_es_no_determinable_y_no_sano():
    df = tablero(85.0, corriente=15.0)
    assert hallazgos_p_kva(df) == []
    assert puntos_no_determinables(df) == ["TD-X"]


def test_un_punto_con_potencia_nula_es_no_determinable():
    assert puntos_no_determinables(tablero(0.0)) == ["TD-X"]


def test_un_punto_evaluable_no_figura_como_no_determinable():
    assert puntos_no_determinables(tablero(55.0)) == []


def test_la_condicion_de_corriente_minima_se_aplica_por_separado():
    # sin la condicion, 85 kW con 15 A daria una relacion de ~8.6
    assert pd.isna(relacion_p_kva(tablero(85.0, corriente=15.0))["TD-X"])


def test_la_condicion_de_potencia_positiva_se_aplica_por_separado():
    # sin la condicion, -5 kW con 100 A daria una relacion finita
    assert pd.isna(relacion_p_kva(tablero(-5.0))["TD-X"])


def test_pocas_lecturas_validas_no_bastan_para_un_hallazgo():
    assert hallazgos_p_kva(tablero(85.0, n=30)) == []
    assert puntos_no_determinables(tablero(85.0, n=30)) == ["TD-X"]


KVA = 3**0.5 * 380 * 100 / 1000  # con 380 V y 100 A por fase


def test_por_debajo_del_umbral_no_hay_hallazgo():
    assert hallazgos_p_kva(tablero(1.04 * KVA), umbral=1.05) == []


def test_por_encima_del_umbral_hay_hallazgo():
    assert len(hallazgos_p_kva(tablero(1.06 * KVA), umbral=1.05)) == 1
