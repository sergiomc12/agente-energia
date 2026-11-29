"""Casos límite de la inferencia de unidades, sacados de la revisión independiente de F14."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.datos.carga import normalizar
from agente_energia.datos.unidades import UnidadesNoDeterminables, inferir_unidades
from tests.conftest import DISP_4000A, fila
from tests.test_unidades import TENSION, aparato


def con_reactiva(df, relacion):
    """Reemplaza la reactiva por `relacion` x la activa (en las unidades crudas del aparato)."""
    return df.assign(q_raw=df.p_raw * relacion)


# --- 1. reactiva casi nula o ruidosa -------------------------------------------------------------------------------


def test_una_reactiva_despreciable_no_se_da_por_segura():
    # tan φ = 0,0005: la escala x1000 también «cuadra» con la tan φ plausible, así que la física no decide
    u = inferir_unidades(con_reactiva(aparato(1000.0, 1.0), 0.0005))
    assert u.p_a_kw == 1000.0  # la escala de la activa sí es verificable
    assert u.confianza == "media" and u.q_decision != "fisica"


def test_una_reactiva_de_puro_ruido_no_se_da_por_segura():
    rng = np.random.default_rng(4)
    df = aparato(1000.0, 1.0)
    u = inferir_unidades(df.assign(q_raw=rng.normal(0, 0.00005, len(df))))
    assert u.confianza == "media" and u.q_decision != "fisica"


def test_una_tan_phi_entre_ruido_y_plausible_no_impide_inferir_la_activa():
    u = inferir_unidades(con_reactiva(aparato(1000.0, 1.0), 0.0001 * 1000))  # tan φ ≈ 0,1 con q en kvar y p en MW
    assert u.p_a_kw == 1000.0
    u2 = inferir_unidades(con_reactiva(aparato(1000.0, 1.0), 0.00001 * 1000))  # tan φ ≈ 0,01: no determinable
    assert u2.p_a_kw == 1000.0 and u2.q_decision == "no_determinable" and u2.confianza == "media"


def test_cuando_la_fisica_decide_la_reactiva_se_marca_como_tal():
    assert inferir_unidades(aparato(1000.0, 1.0)).q_decision == "fisica"


def test_un_aparato_conocido_con_reactiva_despreciable_conserva_la_regla_por_nombre(crudo):
    filas, acumulado = [], 1000.0
    for i in range(400):
        p_kw = 60.0 + (i % 50)
        corriente = p_kw * 1000 / (np.sqrt(3) * TENSION)
        acumulado += p_kw / 60
        filas.append(
            fila(
                "2026-04-01",
                f"{i // 60:02d}:{i % 60:02d}",
                "A",
                DISP_4000A,
                p=p_kw / 1000,
                q=0.00003 * p_kw,
                kwh=acumulado,
                **{
                    "Voltaje entre RS": TENSION,
                    "Voltaje entre ST": TENSION,
                    "Voltaje entre RT": TENSION,
                    "Corriente de la fase R": corriente,
                    "Corriente de la fase S": corriente,
                    "Corriente de la fase T": corriente,
                },
            )
        )
    salida, reporte = normalizar(crudo(filas))
    assert reporte.unidades[DISP_4000A].q_a_kvar == 1.0  # la regla (kvar), no la inferencia equivocada (x1000)
    assert salida.kvar.abs().max() < 1.0
    assert any("regla" in aviso and "reactiva" in aviso for aviso in reporte.advertencias)


# --- 2. contador y cadencia -----------------------------------------------------------------------------------------


def aparato_con_cadencia(paso_min, contador_a_kwh):
    rng = np.random.default_rng(2)
    n = 600
    p_kw = rng.uniform(40, 150, n)
    q_kvar = 0.5 * p_kw
    corriente = np.hypot(p_kw, q_kvar) * 1000 / (np.sqrt(3) * TENSION)
    return pd.DataFrame(
        {
            "punto": "P0",
            "ts": pd.date_range("2026-04-01", periods=n, freq=f"{paso_min}min"),
            "p_raw": p_kw / 1000.0,
            "q_raw": q_kvar,
            "v_rs": TENSION,
            "v_st": TENSION,
            "v_rt": TENSION,
            "i_r": corriente,
            "i_s": corriente,
            "i_t": corriente,
            "kwh_adelante": 1000 + np.cumsum(p_kw * paso_min / 60) / contador_a_kwh,
            "kvarh_adelante": 100 + np.cumsum(q_kvar * paso_min / 60),
        }
    )


@pytest.mark.parametrize("paso_min", [5, 15])
def test_el_contador_en_wh_se_infiere_con_cadencias_largas(paso_min):
    u = inferir_unidades(aparato_con_cadencia(paso_min, 0.001))
    assert u.contador_a_kwh == 0.001


@pytest.mark.parametrize("paso_min", [5, 15])
def test_el_contador_en_kwh_se_infiere_con_cadencias_largas(paso_min):
    assert inferir_unidades(aparato_con_cadencia(paso_min, 1.0)).contador_a_kwh == 1.0


def test_un_contador_en_unidades_distintas_de_kwh_baja_la_confianza():
    u = inferir_unidades(aparato(0.001, 0.001, 0.001))  # vatios, var y Wh
    assert u.confianza == "media" and "contador" in u.evidencia


def test_toda_confianza_no_alta_llega_a_las_advertencias_del_reporte(crudo):
    from tests.test_carga_unidades import filas_aparato

    _, reporte = normalizar(crudo(filas_aparato("Medidor ACME 9000", 1.0, 0.001, contador_a_kwh=0.001)))
    assert any("confianza" in aviso and "Medidor ACME 9000" in aviso for aviso in reporte.advertencias)


# --- 3. contador reactivo con su propia escala ---------------------------------------------------------------------


def test_el_contador_reactivo_tiene_su_propia_escala():
    # activa en MW con contador en MWh; reactiva en kvar con contador en kvarh
    rng = np.random.default_rng(6)
    n = 800
    p_kw = rng.uniform(40, 150, n)
    q_kvar = 0.5 * p_kw
    corriente = np.hypot(p_kw, q_kvar) * 1000 / (np.sqrt(3) * TENSION)
    df = pd.DataFrame(
        {
            "punto": "P0",
            "ts": pd.date_range("2026-04-01", periods=n, freq="min"),
            "p_raw": p_kw / 1000.0,
            "q_raw": q_kvar,
            "v_rs": TENSION,
            "v_st": TENSION,
            "v_rt": TENSION,
            "i_r": corriente,
            "i_s": corriente,
            "i_t": corriente,
            "kwh_adelante": 1 + np.cumsum(p_kw / 60) / 1000,
            "kvarh_adelante": 100 + np.cumsum(q_kvar / 60),
        }
    )
    u = inferir_unidades(df)
    assert u.contador_a_kwh == 1000.0 and u.contador_reactivo_a_kvarh == 1.0


def test_el_cargador_aplica_cada_escala_a_su_contador(crudo):
    filas = []
    kwh, kvarh = 1.0, 100.0
    for i in range(500):
        p_kw = 60.0 + (i % 50)
        q_kvar = 0.5 * p_kw
        corriente = np.hypot(p_kw, q_kvar) * 1000 / (np.sqrt(3) * TENSION)
        kwh += p_kw / 60 / 1000
        kvarh += q_kvar / 60
        filas.append(
            fila(
                "2026-04-01",
                f"{i // 60:02d}:{i % 60:02d}",
                "A",
                "Medidor ACME 9000",
                p=p_kw / 1000,
                q=q_kvar,
                kwh=kwh,
                **{
                    "Consumo de energía reactiva hacia adelante": kvarh,
                    "Voltaje entre RS": TENSION,
                    "Voltaje entre ST": TENSION,
                    "Voltaje entre RT": TENSION,
                    "Corriente de la fase R": corriente,
                    "Corriente de la fase S": corriente,
                    "Corriente de la fase T": corriente,
                },
            )
        )
    salida, _ = normalizar(crudo(filas))
    esperado_kwh = 1000 + sum(60 + (i % 50) for i in range(500)) / 60  # contador en MWh: x1000 a kWh
    assert salida.kwh_adelante.iloc[-1] == pytest.approx(esperado_kwh, rel=1e-6)
    assert salida.kvarh_adelante.iloc[-1] == pytest.approx(kvarh, rel=1e-6)  # sin multiplicar por 1000


# --- 4. puntos con escalas distintas bajo el mismo nombre de aparato ----------------------------------------------


def test_puntos_con_escalas_distintas_bajo_el_mismo_aparato_generan_aviso():
    a = aparato(1000.0, 1.0, n=1500, puntos=1).assign(punto="A")
    b = aparato(1.0, 0.001, n=500, puntos=1, semilla=9).assign(punto="B")
    u = inferir_unidades(pd.concat([a, b], ignore_index=True))
    assert u.confianza == "media" and "B" in str(u.evidencia.get("puntos_discrepantes", ""))


# --- 5. locales pequeños, tensión y corriente en otras unidades ----------------------------------------------------


def test_un_local_pequeno_con_corrientes_bajas_tambien_se_infiere():
    rng = np.random.default_rng(8)
    n = 600
    p_kw = rng.uniform(2, 6, n)  # 3 a 9 A a 390 V
    q_kvar = 0.4 * p_kw
    corriente = np.hypot(p_kw, q_kvar) * 1000 / (np.sqrt(3) * TENSION)
    df = pd.DataFrame(
        {
            "punto": "P0",
            "ts": pd.date_range("2026-04-01", periods=n, freq="min"),
            "p_raw": p_kw * 1000,
            "q_raw": q_kvar * 1000,
            "v_rs": TENSION,
            "v_st": TENSION,
            "v_rt": TENSION,
            "i_r": corriente,
            "i_s": corriente,
            "i_t": corriente,
            "kwh_adelante": 10 + np.cumsum(p_kw / 60),
            "kvarh_adelante": 10 + np.cumsum(q_kvar / 60),
        }
    )
    u = inferir_unidades(df)
    assert (u.p_a_kw, u.q_a_kvar) == (0.001, 0.001)


def test_una_tension_en_kilovoltios_no_es_determinable():
    df = aparato(1000.0, 1.0).assign(v_rs=0.39, v_st=0.39, v_rt=0.39)
    with pytest.raises(UnidadesNoDeterminables) as error:
        inferir_unidades(df)
    assert "tensión" in str(error.value) and "FIX" in str(error.value)


def test_una_corriente_en_miliamperios_baja_la_confianza_por_el_contador():
    df = aparato(1.0, 0.001).assign(i_r=lambda d: d.i_r * 1000, i_s=lambda d: d.i_s * 1000, i_t=lambda d: d.i_t * 1000)
    u = inferir_unidades(df)
    assert u.confianza == "media"
