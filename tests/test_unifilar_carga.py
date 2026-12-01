"""Carga conectada del plano: lo que suman los alimentadores de los tableros generales (cota superior, de diseño)."""

import pytest

from agente_energia.unifilar.carga import carga_conectada
from agente_energia.unifilar.topologia import Tablero, Topologia, construir_topologia
from tests.unifilar_ejemplos import tabla_sintetica


def _topologia(*tableros: Tablero) -> Topologia:
    from agente_energia.unifilar.inventario import Inventario

    return Topologia("t", "ok", (), tuple(tableros), Inventario(), ())


def _t(nombre: str, general: str | None, kw: float | None) -> Tablero:
    return Tablero(nombre, general, kw, None, None, None)


def test_suma_los_alimentadores_de_un_general():
    carga = carga_conectada(_topologia(_t("A", "G1", 100.0), _t("B", "G1", 50.0)))
    assert carga is not None and carga.kw == pytest.approx(150.0) and carga.generales == ("G1",)
    assert not carga.incompleta


def test_un_tablero_que_es_hijo_de_un_general_y_tiene_su_propio_cuadro_no_se_cuenta_dos_veces():
    # G1 alimenta a A (100 kW) y A alimenta a A1 y A2: la carga de A ya incluye la de sus hijos
    carga = carga_conectada(_topologia(_t("A", "G1", 100.0), _t("A1", "A", 60.0), _t("A2", "A", 40.0)))
    assert carga is not None and carga.kw == pytest.approx(100.0) and carga.generales == ("G1",)


def test_varios_generales_sin_padre_se_suman_y_se_avisa_de_que_es_una_cota_superior():
    carga = carga_conectada(_topologia(_t("A", "G1", 100.0), _t("B", "G2", 30.0)))
    assert carga is not None and carga.kw == pytest.approx(130.0) and carga.generales == ("G1", "G2")
    assert "dos generales" in carga.nota


def test_un_cuadro_sin_titulo_deja_la_carga_incompleta():
    carga = carga_conectada(_topologia(_t("A", "G1", 100.0), _t("B", None, 30.0)))
    assert carga is not None and carga.kw == pytest.approx(100.0) and carga.incompleta


def test_un_tablero_sin_potencia_deja_la_carga_incompleta():
    carga = carga_conectada(_topologia(_t("A", "G1", 100.0), _t("B", "G1", None)))
    assert carga is not None and carga.kw == pytest.approx(100.0) and carga.incompleta


def test_sin_ninguna_potencia_no_hay_carga_que_dar():
    assert carga_conectada(_topologia(_t("A", "G1", None))) is None
    assert carga_conectada(_topologia()) is None


def test_con_un_plano_leido_de_verdad():
    topologia = construir_topologia(tabla_sintetica(["TD-Q1", "TD-Q2"], ["100", "50"], general="TG-X1"))
    carga = carga_conectada(topologia)
    assert carga is not None and carga.kw == pytest.approx(150.0)
