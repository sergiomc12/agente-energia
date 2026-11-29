"""Cadencia de muestreo: otro local puede traer datos cada 5, 15 o 60 minutos en lugar de cada minuto."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.cadencia import inferir_cadencia
from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.calidad import resumen_huecos
from agente_energia.herramientas.energia import demanda_15min, demanda_maxima


@pytest.mark.parametrize("minutos", [1, 5, 15, 60])
def test_infiere_la_cadencia_regular(minutos):
    assert inferir_cadencia(pd.date_range("2026-04-01", periods=50, freq=f"{minutos}min")) == minutos


def test_una_cadencia_de_62_segundos_con_etiquetas_de_minuto_cuenta_como_un_minuto():
    inicio = pd.Timestamp("2026-04-01")
    etiquetas = pd.DatetimeIndex([(inicio + pd.Timedelta(seconds=62 * k)).floor("min") for k in range(200)])
    assert inferir_cadencia(etiquetas) == 1.0


def test_la_cadencia_ignora_unos_pocos_huecos():
    indice = pd.date_range("2026-04-01", periods=100, freq="5min").delete([20, 21, 50])
    assert inferir_cadencia(indice) == 5.0


def test_una_serie_con_una_sola_marca_no_tiene_cadencia():
    with pytest.raises(ErrorDatos) as error:
        inferir_cadencia(pd.DatetimeIndex(["2026-04-01 00:00"]))
    assert "FIX" in str(error.value)


def test_la_demanda_de_15_min_se_adapta_a_una_cadencia_de_5_minutos():
    # 3 muestras esperadas por intervalo: se exigen al menos 2 válidas
    valores = [100.0, 100.0, 100.0, 200.0, np.nan, 200.0, 300.0, np.nan, np.nan]
    serie = pd.Series(valores, index=pd.date_range("2026-04-01 10:00", periods=9, freq="5min"))
    demanda = demanda_15min(serie)
    assert demanda.iloc[0] == 100.0 and demanda.iloc[1] == 200.0 and np.isnan(demanda.iloc[2])


def test_con_cadencia_mayor_que_15_min_no_se_puede_calcular_la_demanda_de_15_min():
    serie = pd.Series([100.0] * 10, index=pd.date_range("2026-04-01", periods=10, freq="60min"))
    with pytest.raises(ErrorDatos) as error:
        demanda_15min(serie)
    assert "FIX" in str(error.value)
    with pytest.raises(ErrorDatos):
        demanda_maxima(serie)


def test_resumen_de_huecos_con_cadencia_de_cinco_minutos():
    indice = pd.date_range("2026-04-01", periods=60, freq="5min").delete([10])
    resumen = resumen_huecos(indice)
    assert resumen.cadencia_min == 5.0
    assert resumen.n_huecos == 1 and resumen.minutos_faltantes == 5
    # con cadencias de 5 min o más una muestra ausente SÍ es pérdida: solo las etiquetas de minuto salteadas de
    # un analizador de ~62 s (cadencia de 1 a 2 min) se toleran como artefacto de cadencia
    assert resumen.huecos_de_un_minuto == 1 and resumen.minutos_perdidos == 5


def test_resumen_de_huecos_con_cadencia_de_cinco_minutos_y_una_perdida_real():
    indice = pd.date_range("2026-04-01", periods=60, freq="5min").delete([10, 30, 31, 32])
    resumen = resumen_huecos(indice)
    assert resumen.n_huecos == 2 and resumen.minutos_faltantes == 20
    assert resumen.minutos_perdidos == 20 and resumen.huecos_largos == 0
