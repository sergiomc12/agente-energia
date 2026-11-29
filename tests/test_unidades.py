"""Inferencia de unidades con física: el agente no puede suponer que otro local usa las mismas unidades."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.datos.unidades import UnidadesNoDeterminables, inferir_unidades

TENSION = 390.0


def aparato(p_a_kw=1000.0, q_a_kvar=1.0, contador_a_kwh=1.0, n=2000, tan_phi=0.5, semilla=1, puntos=2, fase_baja=1.0):
    """Filas crudas de un aparato cuyos factores de conversión conocemos (para verificar que se recuperan)."""
    rng = np.random.default_rng(semilla)
    bloques = []
    for k in range(puntos):
        p_kw = rng.uniform(40, 150, n)
        q_kvar = p_kw * tan_phi * rng.uniform(0.8, 1.2, n)
        corriente = np.sqrt(p_kw**2 + q_kvar**2) * 1000 / (np.sqrt(3) * TENSION)
        bloques.append(
            pd.DataFrame(
                {
                    "punto": f"P{k}",
                    "ts": pd.date_range("2026-04-01", periods=n, freq="min"),
                    "p_raw": p_kw / p_a_kw,
                    "q_raw": q_kvar / q_a_kvar,
                    "v_rs": TENSION,
                    "v_st": TENSION,
                    "v_rt": TENSION,
                    "i_r": corriente,
                    "i_s": corriente,
                    "i_t": corriente * fase_baja,
                    "kwh_adelante": 1000 + np.cumsum(p_kw / 60) / contador_a_kwh,
                    "kvarh_adelante": 100 + np.cumsum(np.abs(q_kvar) / 60) / contador_a_kwh,
                }
            )
        )
    return pd.concat(bloques, ignore_index=True)


def test_infiere_potencia_en_megavatios_y_reactiva_en_kvar():
    u = inferir_unidades(aparato(1000.0, 1.0))
    assert (u.p_a_kw, u.q_a_kvar, u.contador_a_kwh) == (1000.0, 1.0, 1.0)
    assert u.confianza == "alta"


def test_infiere_potencia_en_kw_y_reactiva_en_var():
    u = inferir_unidades(aparato(1.0, 0.001))
    assert (u.p_a_kw, u.q_a_kvar, u.contador_a_kwh) == (1.0, 0.001, 1.0)
    assert u.confianza == "alta"


def test_infiere_vatios_var_y_contador_en_wh():
    u = inferir_unidades(aparato(0.001, 0.001, 0.001))
    assert (u.p_a_kw, u.q_a_kvar, u.contador_a_kwh) == (0.001, 0.001, 0.001)


def test_la_reactiva_pequena_y_capacitiva_tambien_se_resuelve():
    u = inferir_unidades(aparato(1.0, 0.001, tan_phi=-0.1))
    assert u.q_a_kvar == 0.001


def test_tolera_una_fase_con_corriente_baja():
    u = inferir_unidades(aparato(1000.0, 1.0, fase_baja=0.3))
    assert u.p_a_kw == 1000.0 and u.q_a_kvar == 1.0


def test_ignora_las_filas_sin_carga_y_con_ceros():
    sano = aparato(1000.0, 1.0)
    ceros = sano.head(50).assign(p_raw=0.0, q_raw=0.0, v_rs=0.0, v_st=0.0, v_rt=0.0, i_r=0.0, i_s=0.0, i_t=0.0)
    ceros = ceros.assign(ts=ceros.ts + pd.Timedelta(days=30))
    u = inferir_unidades(pd.concat([sano, ceros], ignore_index=True))
    assert u.p_a_kw == 1000.0


def test_una_potencia_que_no_cuadra_con_ninguna_escala_no_es_determinable():
    df = aparato(1000.0, 1.0).assign(p_raw=lambda d: d.p_raw * 40)
    with pytest.raises(UnidadesNoDeterminables) as error:
        inferir_unidades(df)
    mensaje = str(error.value)
    assert "ERROR" in mensaje and "WHY" in mensaje and "FIX" in mensaje


def test_pocas_filas_con_carga_no_alcanzan():
    with pytest.raises(UnidadesNoDeterminables):
        inferir_unidades(aparato(n=30, puntos=1))


def test_sin_reactiva_se_asume_kvar_con_confianza_media():
    u = inferir_unidades(aparato(1000.0, 1.0).assign(q_raw=np.nan))
    assert u.q_a_kvar == 1.0 and u.confianza == "media"


def test_sin_contador_se_asume_kwh_con_confianza_media():
    u = inferir_unidades(aparato(1000.0, 1.0).assign(kwh_adelante=np.nan, kvarh_adelante=np.nan))
    assert u.contador_a_kwh == 1.0 and u.confianza == "media"


def test_la_evidencia_explica_la_decision():
    u = inferir_unidades(aparato(1000.0, 1.0))
    assert {"p_sobre_s_mediana", "tan_phi_mediana", "energia_sobre_integral"} <= set(u.evidencia)
    assert 0.5 <= u.evidencia["p_sobre_s_mediana"] <= 1.1


def test_no_modifica_la_entrada():
    df = aparato()
    copia = df.copy(deep=True)
    inferir_unidades(df)
    pd.testing.assert_frame_equal(df, copia)
