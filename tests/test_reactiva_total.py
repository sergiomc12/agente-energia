"""Medidor de facturación virtual: el exceso se cobra sobre la suma de generales, no sobre un general aislado."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.energia import incrementos_contador
from agente_energia.herramientas.reactiva import hallazgos_reactiva, punto_total, reactiva_mensual
from tests.test_reactiva import HORAS_ABRIL, INDICE_3_DIAS, INDICE_ABRIL, assert_error_accionable, construir_punto
from tests.test_reactiva_banco import HIJOS, construir_jerarquia


def dos_puntos():
    return pd.concat(
        [
            construir_punto("A", INDICE_ABRIL, 100.0, 60.0),
            construir_punto("B", INDICE_ABRIL, 50.0, -10.0),
        ],
        ignore_index=True,
    )


def test_el_total_suma_kw_contadores_y_la_parte_inductiva_de_la_reactiva():
    total = punto_total(dos_puntos(), ["A", "B"], nombre="Facturación")
    assert set(total["punto"]) == {"Facturación"}
    assert len(total) == len(INDICE_ABRIL)
    fila = total.iloc[0]
    assert fila["kw"] == pytest.approx(150.0)
    assert fila["kvar"] == pytest.approx(60.0)  # el kvar capacitivo de B no resta: se suman los registros inductivos
    assert fila["tablero"] == "(total)"
    mensual = reactiva_mensual(total)[0]
    assert mensual.activa_kwh == pytest.approx(150 * HORAS_ABRIL, rel=1e-3)
    assert mensual.inductiva_kvarh == pytest.approx(60 * HORAS_ABRIL, rel=1e-3)
    assert mensual.capacitiva_kvarh == pytest.approx(10 * HORAS_ABRIL, rel=1e-3)


def test_los_incrementos_del_total_son_la_suma_de_los_incrementos_de_cada_punto():
    df = dos_puntos()
    total = punto_total(df, ["A", "B"])
    suma = sum(incrementos_contador(df[df["punto"] == p].set_index("ts")["kwh_adelante"]).sum() for p in ("A", "B"))
    assert incrementos_contador(total.set_index("ts")["kwh_adelante"]).sum() == pytest.approx(suma, rel=1e-6)


def test_los_factores_escalan_cada_punto_antes_de_sumar():
    total = punto_total(dos_puntos(), ["A", "B"], factores={"B": 2.0})
    assert total["kw"].iloc[0] == pytest.approx(100 + 2 * 50)
    mensual = reactiva_mensual(total)[0]
    assert mensual.activa_kwh == pytest.approx(200 * HORAS_ABRIL, rel=1e-3)


def test_el_exceso_de_un_general_aislado_no_es_el_del_total():
    df = pd.concat(
        [
            construir_punto("General 1", INDICE_ABRIL, 100.0, 90.0),
            construir_punto("General 2", INDICE_ABRIL, 400.0, 0.0),
        ],
        ignore_index=True,
    )
    aislado = reactiva_mensual(df, puntos=["General 1"])[0]
    total = reactiva_mensual(punto_total(df, ["General 1", "General 2"]))[0]
    assert aislado.exceso_kvarh == pytest.approx((90 - 30) * HORAS_ABRIL, rel=1e-3)
    assert total.exceso_kvarh == 0.0  # 90 kvar frente a 0,30 × 500 kW = 150 permitidos
    assert total.tan_phi == pytest.approx(0.18, rel=1e-3)


def test_el_total_solo_existe_donde_estan_todos_los_puntos():
    df = pd.concat(
        [
            construir_punto("A", INDICE_3_DIAS, 100.0, 60.0),
            construir_punto("B", INDICE_3_DIAS[:2880], 50.0, 20.0),  # B termina un día antes
        ],
        ignore_index=True,
    )
    total = punto_total(df, ["A", "B"])
    assert total["kw"].notna().sum() == 2880
    assert total["ts"].max() == INDICE_3_DIAS[2879]


def test_un_punto_sin_reactiva_deja_el_total_sin_reactiva():
    df = pd.concat(
        [
            construir_punto("A", INDICE_ABRIL, 100.0, 60.0),
            construir_punto("S", INDICE_ABRIL, 50.0, 0.0, con_reactiva=False),
        ],
        ignore_index=True,
    )
    total = punto_total(df, ["A", "S"])
    assert total["kvar"].isna().all() and total["kvarh_adelante"].isna().all()
    assert total["kw"].notna().all()
    assert reactiva_mensual(total)[0].reactiva_disponible is False


@pytest.mark.parametrize(
    "puntos",
    [[], ["A", "A"]],
)
def test_puntos_vacios_o_repetidos_dan_error_accionable(puntos):
    with pytest.raises(ErrorDatos) as error:
        punto_total(dos_puntos(), puntos)
    assert_error_accionable(error)


@pytest.mark.parametrize("factores", [{"C": 1.0}, {"A": -1.0}, {"A": float("nan")}])
def test_factores_invalidos_dan_error_accionable(factores):
    with pytest.raises(ErrorDatos) as error:
        punto_total(dos_puntos(), ["A", "B"], factores=factores)
    assert_error_accionable(error)


def test_un_punto_inexistente_da_error_accionable():
    with pytest.raises(ErrorDatos) as error:
        punto_total(dos_puntos(), ["A", "Fantasma"])
    assert_error_accionable(error)


def test_el_total_no_modifica_los_datos():
    df = dos_puntos()
    antes = df.copy(deep=True)
    punto_total(df, ["A", "B"], factores={"A": 1.5})
    pd.testing.assert_frame_equal(df, antes)


# ---------- hallazgos sobre el punto de facturación ----------


def jerarquia_con_otro_general():
    base = construir_jerarquia()
    otro = construir_punto("Otro", INDICE_3_DIAS, 100.0, np.full(len(INDICE_3_DIAS), 10.0), tablero="TO")
    todos = pd.concat([base, otro], ignore_index=True)
    return pd.concat([todos, punto_total(todos, ["Padre", "Otro"], nombre="Total")], ignore_index=True)


def test_el_hallazgo_del_total_usa_lo_que_mide_la_factura_y_el_banco_se_simula_contra_el_total():
    df = jerarquia_con_otro_general()
    contra_total = hallazgos_reactiva(
        df,
        puntos=["Total"],
        hijos={"Padre": HIJOS},
        capacidad_kvar={"Padre": 140.0},
        punto_facturacion="Total",
    )
    assert [h.punto for h in contra_total] == ["Total", "Padre"]
    assert contra_total[1].evidencia["punto_simulado"] == "Total"
    contra_padre = hallazgos_reactiva(df, puntos=["Total"], hijos={"Padre": HIJOS}, capacidad_kvar={"Padre": 140.0})
    assert contra_padre[1].evidencia["punto_simulado"] == "Padre"
    # el padre aislado tiene más exceso que el total (que reparte la reactiva entre más kW): exagera lo evitable
    assert contra_total[1].evidencia["exceso_kvarh_mes"] < contra_padre[1].evidencia["exceso_kvarh_mes"]
    assert contra_total[1].evidencia["kvarh_evitables_mes"] <= contra_total[1].evidencia["exceso_kvarh_mes"] + 1e-6
