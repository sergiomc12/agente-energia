import numpy as np
import pandas as pd
import pytest

from agente_energia.herramientas.calidad import hallazgos_p_kva, relacion_p_kva, resumen_huecos


def test_resumen_huecos_cuenta_minutos_faltantes_y_huecos_largos():
    minutos = list(range(0, 3)) + [5, 6] + [71]  # faltan 3-4 (2 min) y 7..70 (64 min)
    indice = pd.DatetimeIndex([pd.Timestamp("2026-04-01") + pd.Timedelta(minutes=m) for m in minutos])
    resumen = resumen_huecos(indice)
    assert resumen.n_huecos == 2
    assert resumen.minutos_faltantes == 66
    assert resumen.huecos_largos == 1 and resumen.maximo_min == 64
    assert resumen.pct_faltante == pytest.approx(100 * 66 / 72)


def test_resumen_huecos_sin_huecos():
    indice = pd.date_range("2026-04-01", periods=10, freq="min")
    resumen = resumen_huecos(indice)
    assert (resumen.n_huecos, resumen.minutos_faltantes, resumen.maximo_min) == (0, 0, 0)


def tablero(kw, tension=380.0, corriente=100.0, n=200, punto="TD-X"):
    return pd.DataFrame(
        {
            "ts": pd.date_range("2026-04-01", periods=n, freq="min"),
            "punto": punto,
            "kw": kw,
            "v_rs": tension,
            "v_st": tension,
            "v_rt": tension,
            "i_r": corriente,
            "i_s": corriente,
            "i_t": corriente,
        }
    )


def test_relacion_p_kva_calcula_la_mediana_por_punto():
    # kVA = raiz(3) * 380 * 100 / 1000 = 65.82; con 55 kW la relacion es ~0.84
    resultado = relacion_p_kva(tablero(55.0))
    assert resultado["TD-X"] == pytest.approx(55.0 / 65.8179, rel=1e-3)


def test_relacion_p_kva_ignora_carga_baja_y_potencia_nula():
    df = tablero(0.0, corriente=5.0)
    assert np.isnan(relacion_p_kva(df)["TD-X"])


def test_hallazgo_cuando_la_potencia_supera_a_la_aparente():
    hallazgos = hallazgos_p_kva(tablero(85.0))  # 85 / 65.8 = 1.29
    assert len(hallazgos) == 1
    h = hallazgos[0]
    assert h.tipo == "lectura_imposible" and h.punto == "TD-X" and h.severidad == "alta"
    assert h.evidencia["p_sobre_kva"] == pytest.approx(1.29, abs=0.01)


def test_sin_hallazgo_cuando_la_relacion_es_fisicamente_plausible():
    assert hallazgos_p_kva(tablero(55.0)) == []
