"""F07 sobre perfiles construidos a mano: cada cifra esperada se calcula con aritmética simple.

Todos los datos son inventados. Un punto de 1 minuto con `kw` y `kvar` constantes acumula kWh y kvarh de forma
conocida, así que el exceso esperado es (kvar - tan φ objetivo × kw) × horas.
"""

import math

import numpy as np
import pandas as pd
import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.reactiva import (
    TAN_PHI_OBJETIVO,
    describir_regla,
    factor_potencia_con_carga,
    origen_inductivo,
    reactiva_mensual,
)

INDICE_ABRIL = pd.date_range("2026-04-01", "2026-04-30 23:59", freq="min")  # mes completo: 720 h
INDICE_3_DIAS = pd.date_range("2026-04-01", periods=3 * 1440, freq="min")
HORAS_ABRIL = 720


def construir_punto(punto, ts, kw, kvar, tablero="T1", con_reactiva=True):
    """Punto con contadores acumulados coherentes con `kw` y `kvar` (kvar > 0 inductivo, < 0 capacitivo)."""
    n = len(ts)
    kw = np.broadcast_to(np.asarray(kw, dtype=float), n).copy()
    kvar = np.broadcast_to(np.asarray(kvar, dtype=float), n).copy()
    paso_h = (ts[1] - ts[0]).total_seconds() / 3600
    sin_dato = np.full(n, np.nan)
    return pd.DataFrame(
        {
            "ts": ts,
            "punto": punto,
            "tablero": tablero,
            "kw": kw,
            "kvar": kvar if con_reactiva else sin_dato,
            "kwh_adelante": 1000.0 + np.cumsum(kw) * paso_h,
            "kvarh_adelante": 500.0 + np.cumsum(np.clip(kvar, 0, None)) * paso_h if con_reactiva else sin_dato,
            "kvarh_atras": 50.0 + np.cumsum(np.clip(-kvar, 0, None)) * paso_h if con_reactiva else sin_dato,
        }
    )


def assert_error_accionable(error):
    texto = str(error.value)
    assert "ERROR:" in texto and "WHY:" in texto and "FIX:" in texto


@pytest.fixture(scope="module")
def plano():
    """100 kW y 130 kvar todo el mes: tan φ 1,3."""
    return construir_punto("P-plano", INDICE_ABRIL, 100.0, 130.0)


# ---------- exceso mensual ----------


def test_exceso_mensual_se_calcula_con_incrementos_de_contador(plano):
    filas = reactiva_mensual(plano)
    assert len(filas) == 1
    fila = filas[0]
    assert (fila.punto, fila.mes) == ("P-plano", "2026-04")
    assert fila.activa_kwh == pytest.approx(100 * HORAS_ABRIL, rel=1e-3)
    assert fila.inductiva_kvarh == pytest.approx(130 * HORAS_ABRIL, rel=1e-3)
    assert fila.capacitiva_kvarh == pytest.approx(0.0, abs=1e-6)
    assert fila.exceso_kvarh == pytest.approx((130 - 0.3 * 100) * HORAS_ABRIL, rel=1e-3)
    assert fila.tan_phi == pytest.approx(1.3, rel=1e-3)
    assert fila.factor_potencia == pytest.approx(1 / math.sqrt(1 + 1.3**2), rel=1e-3)
    assert fila.completo and fila.cobertura_pct > 99
    assert fila.reactiva_disponible


def test_la_regla_por_defecto_es_tan_phi_030_sin_restar_la_capacitiva():
    assert pytest.approx(0.30) == TAN_PHI_OBJETIVO
    texto = describir_regla(0.30, restar_capacitiva=False)
    assert "0,30" in texto and "sin restar" in texto


def test_el_tan_phi_objetivo_se_puede_cambiar(plano):
    fila = reactiva_mensual(plano, tan_phi_objetivo=0.5)[0]
    assert fila.exceso_kvarh == pytest.approx((130 - 0.5 * 100) * HORAS_ABRIL, rel=1e-3)
    assert "0,50" in describir_regla(0.5, restar_capacitiva=False)


def test_con_tan_phi_bajo_el_objetivo_el_exceso_es_cero_y_nunca_negativo():
    df = construir_punto("P", INDICE_ABRIL, 100.0, 20.0)
    fila = reactiva_mensual(df)[0]
    assert fila.exceso_kvarh == 0.0
    assert fila.inductiva_kvarh == pytest.approx(20 * HORAS_ABRIL, rel=1e-3)


def test_un_punto_capacitivo_puro_no_tiene_exceso():
    df = construir_punto("LED", INDICE_ABRIL, 100.0, -30.0)
    fila = reactiva_mensual(df)[0]
    assert fila.inductiva_kvarh == pytest.approx(0.0, abs=1e-6)
    assert fila.capacitiva_kvarh == pytest.approx(30 * HORAS_ABRIL, rel=1e-3)
    assert fila.exceso_kvarh == 0.0
    neto = reactiva_mensual(df, restar_capacitiva=True)[0]
    assert neto.exceso_kvarh == 0.0
    assert neto.tan_phi == pytest.approx(-0.3, rel=1e-3)


def test_restar_la_capacitiva_solo_si_se_pide():
    kvar = np.where(INDICE_ABRIL.hour < 12, 130.0, -40.0)
    df = construir_punto("P", INDICE_ABRIL, 100.0, kvar)
    bruto = reactiva_mensual(df)[0]
    neto = reactiva_mensual(df, restar_capacitiva=True)[0]
    assert bruto.exceso_kvarh == pytest.approx((130 * 360) - 0.3 * 100 * HORAS_ABRIL, rel=2e-3)
    assert neto.exceso_kvarh == pytest.approx((130 * 360 - 40 * 360) - 0.3 * 100 * HORAS_ABRIL, rel=2e-3)
    assert "restando la capacitiva" in describir_regla(0.3, restar_capacitiva=True)


def test_restar_la_capacitiva_sin_registro_capacitivo_no_es_determinable():
    df = construir_punto("P", INDICE_ABRIL, 100.0, 130.0).assign(kvarh_atras=np.nan)
    assert math.isnan(reactiva_mensual(df, restar_capacitiva=True)[0].exceso_kvarh)
    assert reactiva_mensual(df)[0].exceso_kvarh > 0  # sin restar, el registro capacitivo no hace falta


def test_un_punto_sin_reactiva_es_no_determinable_y_no_cero():
    df = construir_punto("P-sin", INDICE_ABRIL, 100.0, 0.0, con_reactiva=False)
    fila = reactiva_mensual(df)[0]
    assert fila.activa_kwh == pytest.approx(100 * HORAS_ABRIL, rel=1e-3)
    assert math.isnan(fila.inductiva_kvarh) and math.isnan(fila.exceso_kvarh) and math.isnan(fila.tan_phi)
    assert fila.reactiva_disponible is False


def test_un_dataframe_sin_columnas_de_reactiva_tambien_es_no_determinable():
    df = construir_punto("P", INDICE_ABRIL, 100.0, 0.0, con_reactiva=False).drop(
        columns=["kvar", "kvarh_adelante", "kvarh_atras"]
    )
    assert math.isnan(reactiva_mensual(df)[0].exceso_kvarh)


def test_contador_con_reinicio_suma_incrementos_y_no_ultimo_menos_primero():
    df = construir_punto("P", INDICE_ABRIL, 100.0, 130.0)
    mitad = df.index[len(df) // 2]
    df.loc[mitad:, "kvarh_adelante"] -= df.loc[mitad, "kvarh_adelante"] - 20.0  # el contador vuelve a ~20
    ultimo_menos_primero = df["kvarh_adelante"].iloc[-1] - df["kvarh_adelante"].iloc[0]
    fila = reactiva_mensual(df)[0]
    assert ultimo_menos_primero < 0.6 * 130 * HORAS_ABRIL  # el cálculo ingenuo perdería casi la mitad
    assert fila.inductiva_kvarh == pytest.approx(130 * HORAS_ABRIL, rel=2e-3)


# ---------- meses incompletos ----------


def test_un_mes_incompleto_se_marca_y_se_proyecta_aparte():
    fila = reactiva_mensual(construir_punto("P", INDICE_3_DIAS, 100.0, 130.0))[0]
    assert fila.completo is False
    assert fila.cobertura_pct == pytest.approx(100 * 3 / 30, rel=0.01)
    assert fila.exceso_kvarh == pytest.approx((130 - 30) * 72, rel=1e-3)
    assert fila.exceso_kvarh_mes_equivalente == pytest.approx(fila.exceso_kvarh * 10, rel=0.01)


def test_un_mes_completo_entre_dos_incompletos_usa_la_lectura_previa_del_mes_anterior():
    indice = pd.date_range("2026-03-20", "2026-05-10 23:59", freq="min")
    filas = reactiva_mensual(construir_punto("P", indice, 100.0, 130.0))
    por_mes = {f.mes: f for f in filas}
    assert set(por_mes) == {"2026-03", "2026-04", "2026-05"}
    assert por_mes["2026-04"].completo
    assert not por_mes["2026-03"].completo and not por_mes["2026-05"].completo
    assert por_mes["2026-04"].exceso_kvarh == pytest.approx((130 - 30) * HORAS_ABRIL, rel=1e-3)


def test_un_hueco_enorme_dentro_del_mes_baja_la_cobertura():
    df = construir_punto("P", INDICE_ABRIL, 100.0, 130.0)
    df = df[(df["ts"] < "2026-04-10") | (df["ts"] >= "2026-04-20")].reset_index(drop=True)
    fila = reactiva_mensual(df)[0]
    assert fila.completo  # el contador acumula a través del hueco: no se pierde energía
    df_corto = df[df["ts"] < "2026-04-12"].reset_index(drop=True)
    assert reactiva_mensual(df_corto)[0].completo is False


# ---------- varios puntos y entradas ----------


def test_varios_puntos_se_calculan_por_separado_y_se_pueden_filtrar():
    df = pd.concat(
        [
            construir_punto("A", INDICE_ABRIL, 100.0, 60.0),
            construir_punto("B", INDICE_ABRIL, 50.0, 20.0),
        ],
        ignore_index=True,
    )
    filas = reactiva_mensual(df)
    assert [f.punto for f in filas] == ["A", "B"]
    assert filas[0].exceso_kvarh == pytest.approx((60 - 30) * HORAS_ABRIL, rel=1e-3)
    assert filas[1].exceso_kvarh == pytest.approx(max(0, 20 - 15) * HORAS_ABRIL, rel=1e-3)
    assert [f.punto for f in reactiva_mensual(df, puntos=["B"])] == ["B"]


@pytest.mark.parametrize("objetivo", [-0.1, float("nan"), float("inf")])
def test_tan_phi_objetivo_invalido_da_error_accionable(plano, objetivo):
    with pytest.raises(ErrorDatos) as error:
        reactiva_mensual(plano, tan_phi_objetivo=objetivo)
    assert_error_accionable(error)


def test_un_punto_inexistente_da_error_accionable_con_ejemplos(plano):
    with pytest.raises(ErrorDatos) as error:
        reactiva_mensual(plano, puntos=["no-existe"])
    assert_error_accionable(error)
    assert "no-existe" in str(error.value) and "P-plano" in str(error.value)


def test_un_dataframe_sin_las_columnas_obligatorias_da_error_accionable(plano):
    with pytest.raises(ErrorDatos) as error:
        reactiva_mensual(plano.drop(columns=["kwh_adelante"]))
    assert_error_accionable(error)
    assert "kwh_adelante" in str(error.value)


def test_un_dataframe_vacio_da_error_accionable(plano):
    with pytest.raises(ErrorDatos) as error:
        reactiva_mensual(plano.iloc[0:0])
    assert_error_accionable(error)


def test_las_funciones_no_modifican_el_dataframe_de_entrada():
    df = pd.concat(
        [construir_punto("A", INDICE_3_DIAS, 100.0, 60.0), construir_punto("B", INDICE_3_DIAS, 50.0, -10.0)],
        ignore_index=True,
    )
    antes = df.copy(deep=True)
    reactiva_mensual(df)
    origen_inductivo(df)
    factor_potencia_con_carga(df)
    pd.testing.assert_frame_equal(df, antes)


# ---------- origen del inductivo ----------


def trio():
    return pd.concat(
        [
            construir_punto("A", INDICE_ABRIL, 100.0, 60.0, tablero="T1"),
            construir_punto("B", INDICE_ABRIL, 50.0, 20.0, tablero="T1"),
            construir_punto("C", INDICE_ABRIL, 80.0, -10.0, tablero="T2"),
        ],
        ignore_index=True,
    )


def test_origen_del_inductivo_reparte_entre_los_puntos_y_suma_100():
    aportes = origen_inductivo(trio())
    assert [a.grupo for a in aportes] == ["A", "B", "C"]  # de mayor a menor aporte
    assert aportes[0].inductiva_kvarh == pytest.approx(60 * HORAS_ABRIL, rel=1e-3)
    assert [round(a.pct_del_inductivo) for a in aportes] == [75, 25, 0]
    assert sum(a.pct_del_inductivo for a in aportes) == pytest.approx(100.0)
    assert aportes[0].tan_phi == pytest.approx(0.6, rel=1e-3)


def test_origen_del_inductivo_por_tablero_suma_los_puntos_de_cada_tablero():
    aportes = origen_inductivo(trio(), agrupar_por="tablero")
    assert [a.grupo for a in aportes] == ["T1", "T2"]
    assert aportes[0].inductiva_kvarh == pytest.approx(80 * HORAS_ABRIL, rel=1e-3)
    assert aportes[0].pct_del_inductivo == pytest.approx(100.0)
    assert aportes[1].pct_del_inductivo == pytest.approx(0.0)


def test_origen_del_inductivo_deja_para_el_final_al_punto_sin_reactiva():
    df = pd.concat([trio(), construir_punto("S", INDICE_ABRIL, 10.0, 0.0, con_reactiva=False)], ignore_index=True)
    aportes = origen_inductivo(df)
    assert aportes[-1].grupo == "S"
    assert math.isnan(aportes[-1].inductiva_kvarh) and math.isnan(aportes[-1].pct_del_inductivo)
    assert sum(a.pct_del_inductivo for a in aportes[:-1]) == pytest.approx(100.0)


def test_origen_del_inductivo_acepta_agrupacion_invalida_solo_si_es_punto_o_tablero():
    with pytest.raises(ErrorDatos) as error:
        origen_inductivo(trio(), agrupar_por="piso")
    assert_error_accionable(error)


def test_origen_del_inductivo_con_todo_en_cero_no_divide_entre_cero():
    df = construir_punto("A", INDICE_ABRIL, 100.0, -20.0)
    aportes = origen_inductivo(df)
    assert aportes[0].inductiva_kvarh == pytest.approx(0.0, abs=1e-6)
    assert math.isnan(aportes[0].pct_del_inductivo)


# ---------- factor de potencia con carga propia ----------


def test_factor_de_potencia_con_carga_ignora_el_tiempo_en_vacio():
    horas = INDICE_ABRIL.hour
    kw = np.where(horas < 12, 100.0, 0.5)
    kvar = np.where(horas < 12, 80.0, 11.0)  # en vacío consume reactiva con casi nada de activa
    equipo = factor_potencia_con_carga(construir_punto("EQ", INDICE_ABRIL, kw, kvar))[0]
    assert equipo.tan_phi_mediana == pytest.approx(0.8)
    assert equipo.factor_potencia == pytest.approx(1 / math.sqrt(1.64))
    assert equipo.caracter == "inductivo"
    assert equipo.pct_tiempo_con_carga == pytest.approx(50.0, abs=0.1)
    assert equipo.kw_max == pytest.approx(100.0)


def test_un_equipo_capacitivo_se_reconoce_y_su_factor_de_potencia_es_positivo():
    equipo = factor_potencia_con_carga(construir_punto("LED", INDICE_ABRIL, 100.0, -15.0))[0]
    assert equipo.caracter == "capacitivo"
    assert equipo.tan_phi_mediana == pytest.approx(-0.15)
    assert equipo.factor_potencia == pytest.approx(1 / math.sqrt(1 + 0.15**2))


def test_un_equipo_casi_sin_reactiva_es_neutro():
    equipo = factor_potencia_con_carga(construir_punto("R", INDICE_ABRIL, 100.0, 0.5))[0]
    assert equipo.caracter == "neutro"


def test_factor_de_potencia_de_puntos_sin_reactiva_o_sin_carga_es_no_determinable():
    df = pd.concat(
        [
            construir_punto("SIN", INDICE_3_DIAS, 100.0, 0.0, con_reactiva=False),
            construir_punto("PARADO", INDICE_3_DIAS, 0.0, 0.0),
        ],
        ignore_index=True,
    )
    equipos = {e.punto: e for e in factor_potencia_con_carga(df)}
    for punto in ("SIN", "PARADO"):
        assert equipos[punto].caracter == "no_determinable"
        assert math.isnan(equipos[punto].factor_potencia)
    assert equipos["SIN"].tablero == "T1"


def test_la_fraccion_de_carga_se_puede_cambiar():
    kw = np.where(INDICE_ABRIL.hour < 12, 100.0, 30.0)
    kvar = np.where(INDICE_ABRIL.hour < 12, 80.0, 6.0)
    df = construir_punto("EQ", INDICE_ABRIL, kw, kvar)
    assert factor_potencia_con_carga(df, fraccion_carga=0.2)[0].pct_tiempo_con_carga == pytest.approx(100.0)
    assert factor_potencia_con_carga(df, fraccion_carga=0.5)[0].pct_tiempo_con_carga == pytest.approx(50.0, abs=0.1)
    with pytest.raises(ErrorDatos):
        factor_potencia_con_carga(df, fraccion_carga=1.5)


def test_un_mes_sin_lecturas_de_un_punto_no_aparece_en_sus_filas():
    df = pd.concat(
        [
            construir_punto("A", pd.date_range("2026-03-20", "2026-05-10 23:59", freq="min"), 100.0, 60.0),
            construir_punto("B", INDICE_ABRIL, 50.0, 20.0),  # B solo tiene datos en abril
        ],
        ignore_index=True,
    )
    filas = reactiva_mensual(df)  # juntos: la tabla de energía tiene tres meses y B no tiene lecturas en dos
    meses_de = {p: [f.mes for f in filas if f.punto == p] for p in ("A", "B")}
    assert meses_de == {"A": ["2026-03", "2026-04", "2026-05"], "B": ["2026-04"]}


def test_un_nombre_suelto_cuenta_como_una_lista_de_uno(plano):
    assert [f.punto for f in reactiva_mensual(plano, puntos="P-plano")] == ["P-plano"]
    with pytest.raises(ErrorDatos) as error:
        reactiva_mensual(plano, puntos="P-plan")  # no se parte en letras: el error nombra el punto completo
    assert "P-plan" in str(error.value)
