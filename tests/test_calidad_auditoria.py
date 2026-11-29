"""Lecciones de la auditoría del CSV real: aparente con reactiva, fases muertas y cadencia de muestreo."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.herramientas.calidad import (
    hallazgos_fase_muerta,
    hallazgos_p_kva,
    resumen_huecos,
)


def trifasico(kw, kvar, corrientes, tension=390.0, n=200, punto="TD-X"):
    r, s, t = corrientes
    return pd.DataFrame(
        {
            "ts": pd.date_range("2026-04-01", periods=n, freq="min"),
            "punto": punto,
            "kw": kw,
            "kvar": kvar,
            "v_rs": tension,
            "v_st": tension,
            "v_rt": tension,
            "i_r": r,
            "i_s": s,
            "i_t": t,
        }
    )


def test_la_reactiva_alta_hace_visible_la_potencia_aparente_imposible():
    # 11 kW con 28 kvar (factor de potencia 0,37) y la fase T muerta: la aparente calculada con V e I es
    # 23,5 kVA, pero la medida es 30,1 kVA (relación 1,28). Solo kW contra kVA (0,47) la dejaría pasar.
    df = trifasico(11.0, 28.0, (52.0, 52.0, 0.5))
    hallazgos = hallazgos_p_kva(df)
    assert len(hallazgos) == 1 and hallazgos[0].evidencia["p_sobre_kva"] == pytest.approx(1.28, abs=0.01)


def test_un_punto_sano_con_baja_potencia_factor_no_genera_hallazgo():
    # 11 kW con 28 kvar (30,08 kVA) y las tres fases presentes con la corriente que corresponde: todo cuadra
    corriente = 30.08 * 1000 / (np.sqrt(3) * 390.0)
    assert hallazgos_p_kva(trifasico(11.0, 28.0, (corriente, corriente, corriente))) == []


def test_sin_columna_kvar_se_compara_solo_la_activa():
    df = trifasico(55.0, 0.0, (100.0, 100.0, 100.0), tension=380.0).drop(columns=["kvar"])
    assert hallazgos_p_kva(df) == []


def test_detecta_una_fase_muerta_con_carga():
    hallazgos = hallazgos_fase_muerta(trifasico(11.0, 28.0, (52.0, 52.0, 0.5)))
    assert len(hallazgos) == 1
    h = hallazgos[0]
    assert h.tipo == "fase_muerta" and h.punto == "TD-X" and h.severidad == "alta"
    assert h.evidencia["fase"] == "T" and h.evidencia["fraccion_filas"] == pytest.approx(1.0)


def test_identifica_cual_es_la_fase_muerta():
    assert hallazgos_fase_muerta(trifasico(11.0, 5.0, (0.2, 52.0, 52.0)))[0].evidencia["fase"] == "R"
    assert hallazgos_fase_muerta(trifasico(11.0, 5.0, (52.0, 0.2, 52.0)))[0].evidencia["fase"] == "S"


def test_tres_fases_normales_no_dan_hallazgo():
    assert hallazgos_fase_muerta(trifasico(30.0, 5.0, (50.0, 52.0, 49.0))) == []


def test_una_corriente_fantasma_de_una_sola_fase_sin_carga_no_es_fase_muerta():
    # equipo parado: 12 A en una fase y nada en las otras, con potencia nula (como los chillers apagados)
    assert hallazgos_fase_muerta(trifasico(0.0, 0.0, (12.0, 0.0, 0.0))) == []


def test_una_fase_baja_solo_un_rato_no_es_fase_muerta():
    sano = trifasico(30.0, 5.0, (50.0, 52.0, 49.0), n=150)
    roto = trifasico(30.0, 5.0, (50.0, 52.0, 0.5), n=50).assign(ts=pd.date_range("2026-04-02", periods=50, freq="min"))
    assert hallazgos_fase_muerta(pd.concat([sano, roto], ignore_index=True)) == []


def test_pocas_filas_con_carga_no_bastan_para_un_hallazgo():
    assert hallazgos_fase_muerta(trifasico(11.0, 28.0, (52.0, 52.0, 0.5), n=30)) == []


def test_los_huecos_de_un_minuto_se_separan_de_las_perdidas_reales():
    # cadencia de ~62 s: falta una etiqueta de minuto de vez en cuando; eso no es pérdida de datos
    minutos = [m for m in range(61) if m not in (10, 20, 30, 31, 32)]  # huecos de 1, 1 y 3 minutos
    indice = pd.DatetimeIndex([pd.Timestamp("2026-04-01") + pd.Timedelta(minutes=m) for m in minutos])
    resumen = resumen_huecos(indice)
    assert resumen.cadencia_min == 1.0
    assert resumen.n_huecos == 3 and resumen.minutos_faltantes == 5
    assert resumen.huecos_de_un_minuto == 2
    assert resumen.minutos_perdidos == 3
    assert resumen.pct_perdido == pytest.approx(100 * 3 / 61)
