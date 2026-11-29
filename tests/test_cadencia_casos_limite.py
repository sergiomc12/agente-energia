"""Cadencia y huecos con marcas repetidas, muchos huecos o cadencias largas (revisión independiente de F14)."""

import numpy as np
import pandas as pd

from agente_energia.cadencia import inferir_cadencia
from agente_energia.herramientas.calidad import (
    filas_minimas,
    hallazgos_p_kva,
    puntos_no_determinables,
    resumen_huecos,
)


def test_una_serie_con_marcas_repetidas_no_rompe_el_resumen_de_huecos():
    base = pd.date_range("2026-04-01", periods=100, freq="min")
    resumen = resumen_huecos(base.append(base))  # dos puntos concatenados: cada marca dos veces
    assert resumen.cadencia_min == 1.0 and resumen.n_huecos == 0


def test_con_mas_de_la_mitad_de_las_lecturas_ausentes_la_cadencia_sigue_siendo_la_real():
    rng = np.random.default_rng(1)
    completa = pd.date_range("2026-04-01", periods=2000, freq="min")
    quedan = completa[rng.random(2000) > 0.55]  # falta el 55 %
    assert inferir_cadencia(quedan) == 1.0
    resumen = resumen_huecos(quedan)
    assert resumen.pct_perdido > 30  # la pérdida real se sigue viendo


def tablero(n_dias, cadencia_min, kw=85.0):
    n = int(n_dias * 1440 / cadencia_min)
    corriente = 100.0
    return pd.DataFrame(
        {
            "ts": pd.date_range("2026-04-01", periods=n, freq=f"{cadencia_min}min"),
            "punto": "TD-X",
            "kw": kw,
            "kvar": 0.0,
            "v_rs": 380.0,
            "v_st": 380.0,
            "v_rt": 380.0,
            "i_r": corriente,
            "i_s": corriente,
            "i_t": corriente,
        }
    )


def test_la_deteccion_de_potencia_imposible_funciona_con_datos_cada_15_minutos():
    # 96 filas por día: el mínimo de filas por día debe adaptarse a la cadencia
    assert len(hallazgos_p_kva(tablero(3, 15))) == 1


def test_un_punto_con_datos_cada_30_minutos_no_es_no_determinable_por_defecto():
    assert puntos_no_determinables(tablero(5, 30)) == []


def test_la_deteccion_de_potencia_imposible_funciona_con_datos_cada_30_minutos():
    # 48 filas por día: con un mínimo fijo de 60 filas esto pasaba como «sano» sin evaluarse
    assert len(hallazgos_p_kva(tablero(5, 30))) == 1


def test_el_minimo_de_filas_equivale_a_una_hora_de_datos():
    assert filas_minimas(tablero(2, 1)) == 60
    assert filas_minimas(tablero(2, 15)) == 4
    assert filas_minimas(tablero(5, 60)) == 4  # piso: nunca opinar con menos de 4 lecturas
