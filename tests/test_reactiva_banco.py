"""Banco de condensadores: su aporte se estima como la reactiva de los hijos menos la del padre."""

import math

import numpy as np
import pandas as pd
import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.reactiva import perfil_banco
from tests.test_reactiva import INDICE_3_DIAS, assert_error_accionable, construir_punto

HIJOS = ["Hijo A", "Hijo B"]


def construir_jerarquia(q_dia=160.0, q_noche=30.0, banco_dia=60.0, banco_noche=10.0, ts=INDICE_3_DIAS):
    """Padre = hijos - banco. El banco opera de 09:00 a 23:00 (meseta) y casi nada de noche."""
    activo = (ts.hour >= 9) & (ts.hour < 23)
    q_total = np.where(activo, q_dia, q_noche)
    banco = np.where(activo, banco_dia, banco_noche)
    return pd.concat(
        [
            construir_punto("Padre", ts, 140.0, q_total - banco, tablero="TG"),
            construir_punto("Hijo A", ts, 80.0, q_total * 0.5, tablero="TA"),
            construir_punto("Hijo B", ts, 60.0, q_total * 0.5, tablero="TB"),
        ],
        ignore_index=True,
    )


@pytest.fixture(scope="module")
def jerarquia():
    return construir_jerarquia()


def test_el_perfil_describe_la_meseta_las_horas_y_los_percentiles(jerarquia):
    perfil = perfil_banco(jerarquia, "Padre", HIJOS, capacidad_kvar=140.0)
    assert perfil.aporte_mediano_kvar == pytest.approx(60.0)
    assert perfil.aporte_p99_kvar == pytest.approx(60.0)
    assert perfil.aporte_max_kvar == pytest.approx(60.0)
    assert perfil.meseta_kvar == pytest.approx(60.0)
    assert perfil.horas_operacion == tuple(range(9, 23))
    assert perfil.ventana_operacion == "09:00 a 23:00"
    assert perfil.n_lecturas == len(INDICE_3_DIAS)
    assert perfil.hijos == tuple(HIJOS)


def test_un_banco_que_opera_por_debajo_de_su_capacidad_con_reactiva_pendiente_esta_subutilizado(jerarquia):
    perfil = perfil_banco(jerarquia, "Padre", HIJOS, capacidad_kvar=140.0)
    assert perfil.estado == "subutilizado"
    assert perfil.uso_pct == pytest.approx(100 * 60 / 140)
    assert perfil.kvar_libres == pytest.approx(80.0)
    # el padre sigue con 100 kvar de día frente a 0,30 × 140 = 42 permitidos: sobran 58 kvar durante 14 de 24 h
    assert perfil.pendiente_medio_kvar == pytest.approx(58 * 14 / 24, rel=1e-3)
    assert perfil.pendiente_tipico_kvar == pytest.approx(58.0)
    assert "capacidad" in perfil.motivo


def test_un_banco_que_ya_usa_su_capacidad_es_adecuado(jerarquia):
    perfil = perfil_banco(jerarquia, "Padre", HIJOS, capacidad_kvar=70.0)
    assert perfil.estado == "adecuado"
    assert perfil.uso_pct == pytest.approx(100 * 60 / 70)


def test_el_tan_phi_objetivo_cambia_la_reactiva_pendiente(jerarquia):
    perfil = perfil_banco(jerarquia, "Padre", HIJOS, capacidad_kvar=140.0, tan_phi_objetivo=0.8)
    assert perfil.pendiente_medio_kvar == pytest.approx(0.0)  # 100 kvar frente a 0,8 × 140 = 112 permitidos
    assert perfil.estado == "adecuado"


def test_un_banco_subutilizado_sin_reactiva_pendiente_no_es_un_problema():
    df = construir_jerarquia(q_dia=60.0, q_noche=10.0, banco_dia=30.0, banco_noche=5.0)
    perfil = perfil_banco(df, "Padre", HIJOS, capacidad_kvar=140.0)
    assert perfil.estado == "adecuado"
    assert perfil.pendiente_medio_kvar == pytest.approx(0.0)
    assert "no tiene reactiva por compensar" in perfil.motivo


def test_sin_capacidad_no_se_puede_decir_si_esta_subutilizado(jerarquia):
    perfil = perfil_banco(jerarquia, "Padre", HIJOS)
    assert perfil.estado == "no_determinable"
    assert "capacidad" in perfil.motivo
    assert perfil.meseta_kvar == pytest.approx(60.0)  # el perfil sí se describe
    assert math.isnan(perfil.uso_pct)


def test_sin_jerarquia_no_se_adivina_el_banco(jerarquia):
    for hijos in (None, [], ()):
        perfil = perfil_banco(jerarquia, "Padre", hijos, capacidad_kvar=140.0)
        assert perfil.estado == "no_determinable"
        assert "jerarquía" in perfil.motivo
        assert math.isnan(perfil.aporte_mediano_kvar)


def test_un_padre_con_mas_reactiva_que_sus_hijos_no_muestra_banco():
    df = construir_jerarquia(banco_dia=-20.0, banco_noche=-20.0)
    perfil = perfil_banco(df, "Padre", HIJOS, capacidad_kvar=140.0)
    assert perfil.estado == "sin_banco_detectado"
    assert "transformadores" in perfil.motivo
    assert perfil.aporte_p99_kvar < 0


def test_sin_banco_detectado_no_necesita_la_capacidad():
    df = construir_jerarquia(banco_dia=0.0, banco_noche=0.0)
    assert perfil_banco(df, "Padre", HIJOS).estado == "sin_banco_detectado"


def test_el_banco_sin_meseta_clara_se_describe_con_los_percentiles():
    # el banco entra en escalones: 20, 40 y 60 kvar según la hora
    ts = INDICE_3_DIAS
    escalon = np.select([ts.hour < 8, ts.hour < 16], [20.0, 40.0], default=60.0)
    activo_q = np.full(len(ts), 160.0)
    df = pd.concat(
        [
            construir_punto("Padre", ts, 140.0, activo_q - escalon, tablero="TG"),
            construir_punto("Hijo A", ts, 80.0, activo_q * 0.5),
            construir_punto("Hijo B", ts, 60.0, activo_q * 0.5),
        ],
        ignore_index=True,
    )
    perfil = perfil_banco(df, "Padre", HIJOS, capacidad_kvar=200.0)
    assert perfil.aporte_mediano_kvar == pytest.approx(40.0)
    assert perfil.aporte_p99_kvar == pytest.approx(60.0)
    # meseta = mediana de las filas con al menos el 50 % del p99 (30 kvar): mitad en 40 y mitad en 60
    assert perfil.meseta_kvar == pytest.approx(50.0)
    assert perfil.horas_operacion == tuple(range(8, 24))  # las horas en 20 kvar no llegan al 50 % de la meseta
    assert perfil.ventana_operacion == "08:00 a 24:00"


def test_la_ventana_de_operacion_une_horas_contiguas_y_separa_los_tramos():
    ts = INDICE_3_DIAS
    activo = ((ts.hour >= 6) & (ts.hour < 9)) | ((ts.hour >= 14) & (ts.hour < 20))
    q_total = np.full(len(ts), 160.0)
    banco = np.where(activo, 60.0, 5.0)
    df = pd.concat(
        [
            construir_punto("Padre", ts, 140.0, q_total - banco),
            construir_punto("Hijo A", ts, 80.0, q_total * 0.5),
            construir_punto("Hijo B", ts, 60.0, q_total * 0.5),
        ],
        ignore_index=True,
    )
    perfil = perfil_banco(df, "Padre", HIJOS, capacidad_kvar=200.0)
    assert perfil.ventana_operacion == "06:00 a 09:00; 14:00 a 20:00"


# ---------- entradas inválidas ----------


def test_hijos_repetidos_dan_error_accionable(jerarquia):
    with pytest.raises(ErrorDatos) as error:
        perfil_banco(jerarquia, "Padre", ["Hijo A", "Hijo A"], capacidad_kvar=140.0)
    assert_error_accionable(error)


def test_el_padre_no_puede_estar_entre_sus_hijos(jerarquia):
    with pytest.raises(ErrorDatos) as error:
        perfil_banco(jerarquia, "Padre", ["Padre", "Hijo A"], capacidad_kvar=140.0)
    assert_error_accionable(error)


def test_puntos_inexistentes_dan_error_accionable(jerarquia):
    with pytest.raises(ErrorDatos) as error:
        perfil_banco(jerarquia, "Padre", ["Hijo A", "Fantasma"], capacidad_kvar=140.0)
    assert_error_accionable(error)
    assert "Fantasma" in str(error.value)
    with pytest.raises(ErrorDatos):
        perfil_banco(jerarquia, "Sin padre", HIJOS)


@pytest.mark.parametrize("capacidad", [0.0, -5.0, float("nan"), float("inf")])
def test_capacidad_invalida_da_error_accionable(jerarquia, capacidad):
    with pytest.raises(ErrorDatos) as error:
        perfil_banco(jerarquia, "Padre", HIJOS, capacidad_kvar=capacidad)
    assert_error_accionable(error)


def test_un_hijo_sin_reactiva_deja_el_perfil_no_determinable(jerarquia):
    df = jerarquia.copy()
    df.loc[df["punto"] == "Hijo B", "kvar"] = np.nan
    perfil = perfil_banco(df, "Padre", HIJOS, capacidad_kvar=140.0)
    assert perfil.estado == "no_determinable"
    assert "reactiva" in perfil.motivo and "Hijo B" in perfil.motivo


def test_sin_lecturas_simultaneas_el_perfil_es_no_determinable():
    dia1 = INDICE_3_DIAS[:1440]
    dia3 = INDICE_3_DIAS[2880:]
    df = pd.concat(
        [
            construir_punto("Padre", dia1, 140.0, 100.0),
            construir_punto("Hijo A", dia3, 80.0, 80.0),
            construir_punto("Hijo B", dia3, 60.0, 80.0),
        ],
        ignore_index=True,
    )
    perfil = perfil_banco(df, "Padre", HIJOS, capacidad_kvar=140.0)
    assert perfil.estado == "no_determinable"
    assert "simultáneas" in perfil.motivo


def test_el_perfil_no_modifica_los_datos(jerarquia):
    antes = jerarquia.copy(deep=True)
    perfil_banco(jerarquia, "Padre", HIJOS, capacidad_kvar=140.0)
    pd.testing.assert_frame_equal(jerarquia, antes)


def test_un_padre_sin_kw_deja_el_banco_no_determinable_porque_no_se_sabe_que_le_falta(jerarquia):
    df = jerarquia.copy()
    df.loc[df["punto"] == "Padre", "kw"] = np.nan
    perfil = perfil_banco(df, "Padre", HIJOS, capacidad_kvar=140.0)
    assert perfil.estado == "no_determinable"
    assert "kW del padre" in perfil.motivo
    assert math.isnan(perfil.pendiente_medio_kvar)
    assert perfil.meseta_kvar == pytest.approx(60.0)  # el aporte sí se describe


def test_un_hijo_suelto_no_se_parte_en_letras(jerarquia):
    perfil = perfil_banco(jerarquia.query("punto in ['Padre', 'Hijo A']"), "Padre", "Hijo A", capacidad_kvar=140.0)
    assert perfil.hijos == ("Hijo A",)
