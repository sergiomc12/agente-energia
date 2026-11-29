"""Casos límite de la inferencia de unidades, sacados de la revisión independiente de F14."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.datos.carga import normalizar
from agente_energia.datos.unidades import UnidadesNoDeterminables, inferir_unidades
from tests.conftest import DISP_600A, DISP_4000A, fila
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


def test_una_tan_phi_plausible_que_la_aparente_no_confirma_se_propone_pero_no_se_verifica():
    # q = 0,1 x P en las unidades crudas: con la escala x1000 sale tan φ = 0,1 (plausible) y con x1 sale 1e-4, pero
    # la potencia aparente medida no cuadra con ninguna: la escala se propone y se marca como a priori
    u = inferir_unidades(con_reactiva(aparato(1000.0, 1.0), 0.1))
    assert (u.p_a_kw, u.q_a_kvar) == (1000.0, 1000.0)
    assert u.q_decision == "prior_tan_phi" and u.confianza == "media"
    assert "no distingue" in str(u.evidencia["reactiva"])


def test_una_tan_phi_menor_que_la_plausible_no_impide_inferir_la_activa():
    u = inferir_unidades(con_reactiva(aparato(1000.0, 1.0), 0.01))  # tan φ de 0,01 con la mejor escala
    assert u.p_a_kw == 1000.0 and u.q_decision == "no_determinable" and u.confianza == "media"


def test_cuando_la_fisica_decide_la_reactiva_se_marca_como_tal():
    assert inferir_unidades(aparato(1000.0, 1.0)).q_decision == "fisica"


def filas_de_un_aparato(dispositivo, p_a_kw_crudo, q_a_kvar_crudo, tan_phi, n=400, con_reactiva=True):
    """Filas crudas con potencias en las unidades de `p_a_kw_crudo` / `q_a_kvar_crudo` (factores a kW / kvar)."""
    filas, acumulado = [], 1000.0
    for i in range(n):
        p_kw = 60.0 + (i % 50)
        corriente = np.hypot(p_kw, tan_phi * p_kw) * 1000 / (np.sqrt(3) * TENSION)
        acumulado += p_kw / 60
        filas.append(
            fila(
                "2026-04-01",
                f"{i // 60:02d}:{i % 60:02d}",
                "A",
                dispositivo,
                p=p_kw / p_a_kw_crudo,
                q=tan_phi * p_kw / q_a_kvar_crudo if con_reactiva else None,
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
    return filas


def test_con_reactiva_despreciable_la_regla_incoherente_con_los_datos_no_se_impone(crudo):
    # 4000A: la regla dice kvar. Con q = 0,00003 x P (kvar) la tan φ de la regla (3e-5) queda fuera de lo plausible,
    # mientras que la escala x1000 da 0,03: la física no decide, pero la regla tampoco es creíble. Se conserva lo
    # inferido (el error máximo es una tan φ de ~0,03) y se avisa; ceder ante la regla podría perder mil veces
    # la reactiva
    salida, reporte = normalizar(crudo(filas_de_un_aparato(DISP_4000A, 1000.0, 1.0, 0.00003)))
    u = reporte.unidades[DISP_4000A]
    assert u.q_a_kvar == 1000.0 and u.q_decision == "prior_tan_phi" and u.confianza == "media"
    assert any("reactiva" in aviso and "regla por nombre no es creíble" in aviso for aviso in reporte.advertencias)
    assert salida.kvar.abs().max() < 0.05 * salida.kw.max()  # acotado: a lo sumo ~3 % de la activa


def test_un_analizador_600a_que_reporta_kvar_y_no_var_no_pierde_su_reactiva(crudo):
    # la regla del 600A dice «var», pero este analizador reporta kvar con tan φ = 0,14 (factor de potencia 0,99):
    # aplicar la regla dejaba la reactiva mil veces más chica sin ningún indicio
    salida, reporte = normalizar(crudo(filas_de_un_aparato(DISP_600A, 1.0, 1.0, 0.14)))
    assert reporte.unidades[DISP_600A].q_a_kvar == 1.0
    assert salida.kvar.abs().max() > 10  # ~0,14 x 110 kW
    assert any("regla por nombre no es creíble" in aviso for aviso in reporte.advertencias)


def test_si_la_regla_de_potencia_ya_fue_refutada_por_los_datos_tampoco_manda_en_la_reactiva(crudo):
    # P en MW en un aparato cuya regla dice kW: la regla de potencia está refutada; sin lecturas de reactiva no
    # hay con qué verificar la suya, así que no se le hace caso (se asume kvar y se avisa)
    _, reporte = normalizar(crudo(filas_de_un_aparato(DISP_600A, 1000.0, 1.0, 0.3, con_reactiva=False)))
    u = reporte.unidades[DISP_600A]
    assert u.p_a_kw == 1000.0 and u.q_a_kvar == 1.0 and u.q_decision == "sin_datos"
    assert any("regla por nombre no es creíble" in aviso and "refutada" in aviso for aviso in reporte.advertencias)


def test_si_la_regla_cuadra_y_no_hay_reactiva_que_verificar_se_usa_la_regla(crudo):
    _, reporte = normalizar(crudo(filas_de_un_aparato(DISP_600A, 1.0, 0.001, 0.3, con_reactiva=False)))
    u = reporte.unidades[DISP_600A]
    assert u.p_a_kw == 1.0 and u.q_a_kvar == 0.001 and u.evidencia["fuente_reactiva"] == "regla por nombre"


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


def test_un_contador_en_wh_se_infiere_aunque_falte_la_mitad_de_las_lecturas_en_bloques():
    # el contador avanza durante los huecos y la integral de la potencia solo cubre los datos presentes: sin
    # extrapolar, el cociente salía de la ventana y el contador en Wh se daba por kWh (mil veces mal)
    df = aparato(0.001, 0.001, 0.001, n=3000, puntos=1)
    en_bloques = (np.arange(len(df)) // 10) % 2 == 0
    assert inferir_unidades(df[en_bloques]).contador_a_kwh == 0.001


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


def test_una_corriente_en_miliamperios_solo_se_delata_por_el_contador():
    # todo sale mil veces grande y consistente entre sí (P, Q, kWh y kvarh x1000): lo único que lo delata es que
    # el contador «sale» en MWh, algo poco habitual; por eso la confianza baja a «media»
    df = aparato(1.0, 0.001).assign(i_r=lambda d: d.i_r * 1000, i_s=lambda d: d.i_s * 1000, i_t=lambda d: d.i_t * 1000)
    u = inferir_unidades(df)
    assert (u.p_a_kw, u.q_a_kvar, u.contador_a_kwh, u.contador_reactivo_a_kvarh) == (1000.0, 1.0, 1000.0, 1000.0)
    assert u.confianza == "media" and "contador" in u.evidencia
