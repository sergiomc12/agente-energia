"""Calidad con cadencias mezcladas, cargas intermitentes, índices repetidos y locales pequeños (2.ª revisión)."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.cadencia import cadencia_del_conjunto
from agente_energia.herramientas.calidad import (
    filas_minimas,
    hallazgos_fase_muerta,
    hallazgos_p_kva,
    puntos_no_determinables,
    resumen_huecos,
)


def punto(nombre, minutos_por_dia, dias, paso_min=1, kw=85.0, corriente=100.0, hora_inicio=0, i_t=None, kvar=0.0):
    """Lecturas de un punto: cada día, `minutos_por_dia` minutos desde `hora_inicio`, una lectura cada `paso_min`."""
    bloques = []
    for d in range(dias):
        inicio = pd.Timestamp("2026-04-01") + pd.Timedelta(days=d, hours=hora_inicio)
        ts = pd.date_range(inicio, periods=minutos_por_dia // paso_min, freq=f"{paso_min}min")
        bloques.append(
            pd.DataFrame(
                {
                    "ts": ts,
                    "punto": nombre,
                    "kw": kw,
                    "kvar": kvar,
                    "v_rs": 380.0,
                    "v_st": 380.0,
                    "v_rt": 380.0,
                    "i_r": corriente,
                    "i_s": corriente,
                    "i_t": corriente if i_t is None else i_t,
                }
            )
        )
    return pd.concat(bloques, ignore_index=True)


# --- una carga intermitente no puede pasar por sana -----------------------------------------------------------------


def test_una_carga_intermitente_con_lectura_imposible_se_declara_no_determinable():
    # una bomba que marcha 30 min al día: ningún día llega a una hora de lecturas, así que no se puede opinar,
    # y eso debe decirse (antes salía «sano»: ni hallazgo ni no determinable)
    df = punto("BOMBA", minutos_por_dia=30, dias=30, hora_inicio=7)
    assert hallazgos_p_kva(df) == []
    assert puntos_no_determinables(df) == ["BOMBA"]


def test_con_una_hora_diaria_de_carga_la_lectura_imposible_si_se_detecta():
    df = punto("BOMBA", minutos_por_dia=60, dias=30, hora_inicio=7)
    assert len(hallazgos_p_kva(df)) == 1
    assert puntos_no_determinables(df) == []


# --- cadencias mezcladas ---------------------------------------------------------------------------------------------


def con_cadencias_mezcladas():
    sanos = [punto(f"S{k}", 1440, 5, kw=50.0) for k in range(3)]
    horarios = [punto(f"H{k}", 1440, 5, paso_min=60, kw=85.0) for k in range(2)]  # 85 kW con 65,8 kVA: imposible
    return pd.concat([*sanos, *horarios], ignore_index=True)


def test_el_minimo_de_filas_se_calcula_con_la_cadencia_de_cada_punto():
    minimos = filas_minimas(con_cadencias_mezcladas())
    assert minimos["S0"] == 60 and minimos["H0"] == 4


def test_los_puntos_de_cadencia_lenta_tambien_se_evaluan_junto_a_los_de_un_minuto():
    hallazgos = hallazgos_p_kva(con_cadencias_mezcladas())
    assert {h.punto for h in hallazgos} == {"H0", "H1"}


def test_la_cadencia_de_un_conjunto_mezclado_es_una_cadencia_real_y_no_un_promedio():
    df = pd.concat([punto("A", 600, 2), punto("B", 600, 2, paso_min=15)], ignore_index=True)
    assert cadencia_del_conjunto(df) in (1.0, 15.0)  # antes salía 8,0, que no corresponde a ningún punto


# --- índice repetido -------------------------------------------------------------------------------------------------


def test_una_fase_muerta_se_detecta_aunque_el_indice_este_repetido():
    # dos sedes normalizadas por separado y concatenadas sin reiniciar el índice
    sano = punto("SANO", 1440, 3, kw=30.0, i_t=None, corriente=50.0)
    muerto = punto("MUERTO", 1440, 3, kw=30.0, corriente=50.0, i_t=0.5)
    df = pd.concat([sano, muerto])  # el índice se repite
    assert not df.index.is_unique
    assert [h.punto for h in hallazgos_fase_muerta(df)] == ["MUERTO"]


def test_no_modifica_el_indice_de_la_entrada():
    df = pd.concat([punto("A", 600, 2), punto("B", 600, 2)])
    copia = df.copy(deep=True)
    hallazgos_p_kva(df)
    hallazgos_fase_muerta(df)
    pd.testing.assert_frame_equal(df, copia)


# --- los huecos en cadencias largas o con mucha pérdida sí son pérdida ---------------------------------------------


def test_con_cadencia_de_15_min_las_muestras_ausentes_son_perdida_real():
    indice = pd.date_range("2026-04-01", periods=300, freq="15min")
    resumen = resumen_huecos(indice[np.arange(300) % 3 != 1])  # falta una de cada tres lecturas
    assert resumen.cadencia_min == 15.0
    assert resumen.pct_perdido == pytest.approx(33.3, abs=2.0)


def test_con_cadencia_de_un_minuto_y_mucha_perdida_al_azar_se_ve_la_perdida():
    rng = np.random.default_rng(5)
    indice = pd.date_range("2026-04-01", periods=3000, freq="min")
    resumen = resumen_huecos(indice[rng.random(3000) > 0.30])
    assert resumen.pct_perdido == pytest.approx(30.0, abs=4.0)  # antes salía ~14 %


def test_las_etiquetas_de_minuto_de_un_analizador_de_62_segundos_siguen_sin_ser_perdida():
    inicio = pd.Timestamp("2026-04-01")
    etiquetas = pd.DatetimeIndex([(inicio + pd.Timedelta(seconds=62 * k)).floor("min") for k in range(2000)])
    resumen = resumen_huecos(etiquetas)
    assert resumen.huecos_de_un_minuto > 0 and resumen.pct_perdido == 0.0


# --- umbral de corriente y reactiva vacía -----------------------------------------------------------------------------


def test_un_local_pequeno_se_puede_evaluar_declarando_su_corriente_minima():
    df = punto("PEQ", 1440, 3, kw=5.0, corriente=6.0)  # 5 kW con 3,95 kVA calculados: imposible
    assert puntos_no_determinables(df) == ["PEQ"]  # por defecto, 20 A: se declara, no se da por sano
    assert puntos_no_determinables(df, corriente_min=1.0) == []
    assert len(hallazgos_p_kva(df, corriente_min=1.0)) == 1


def test_sin_lecturas_de_reactiva_se_compara_solo_la_activa():
    df = punto("TD-X", 1440, 3).assign(kvar=np.nan)  # 85 kW con 65,8 kVA: imposible aunque no haya reactiva
    assert len(hallazgos_p_kva(df)) == 1
    assert puntos_no_determinables(df) == []
