"""El unifilar dentro del agente: contexto enriquecido sin mutar el original y herramienta `topologia_del_local`."""

import json

import pytest

from agente_energia.agente.catalogo import crear_registro
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.unifilar_contexto import con_unifilar
from agente_energia.agente.verificador import _unidad_de_clave
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.unifilar.texto import TextoPlano
from agente_energia.unifilar.topologia import construir_topologia
from tests.unifilar_ejemplos import tabla_sintetica

HIJOS = ("S1 Chiller", "S1 Alumbrado 1", "S1 Alumbrado 2")


@pytest.fixture(scope="module")
def base():
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=30, semilla=11))
    return ContextoLocal.desde_crudo(crudo, nombre="Local de prueba")


def _plano(
    nombres=("S1 Chiller", "S1 Alumbrado 1", "S1 Alumbrado 2", "S1 Reserva"), potencias=("275", "86", "86", "-")
):
    textos = [
        *tabla_sintetica(list(nombres), list(potencias), general="S1 General"),
        TextoPlano("630kVA", 0, 0),
        TextoPlano("100 KVAR,380V", 0, 0),
        TextoPlano("1250/5A", 0, 0),
        TextoPlano("630/5A", 0, 0),
    ]
    return construir_topologia(textos, origen="plano.dxf")


def correr(contexto, nombre="topologia_del_local", **argumentos):
    resultado = crear_registro(contexto).ejecutar(nombre, argumentos)
    assert resultado.ok, resultado.error
    json.loads(resultado.texto)
    return resultado.contenido


def test_con_unifilar_deriva_la_jerarquia_y_las_relaciones_de_tc(base):
    ctx = con_unifilar(base, _plano())
    assert ctx.jerarquia == {"S1 General": HIJOS}
    assert ctx.relaciones_tc == (630.0, 1250.0)
    assert "calibracion_del_medidor_padre" in crear_registro(ctx).nombres


def test_con_unifilar_no_modifica_el_contexto_original_ni_comparte_su_cache(base):
    base.cache["resultado_viejo"] = 1
    ctx = con_unifilar(base, _plano())
    assert base.jerarquia == {} and base.topologia is None
    assert "resultado_viejo" not in ctx.cache
    base.cache.clear()


def test_lo_que_el_usuario_dio_a_mano_manda_sobre_lo_del_plano(base):
    a_mano = ContextoLocal(base.df, base.reporte, jerarquia={"S1 General": ("S1 Chiller",)}, relaciones_tc=(1000.0,))
    ctx = con_unifilar(a_mano, _plano())
    assert ctx.jerarquia == {"S1 General": ("S1 Chiller",)}
    assert ctx.relaciones_tc == (1000.0,)
    assert ctx.topologia is not None


def test_sin_unifilar_no_se_ofrece_la_herramienta(base):
    assert "topologia_del_local" not in crear_registro(base).nombres
    assert "topologia_del_local" in crear_registro(con_unifilar(base, _plano())).nombres


def test_la_herramienta_resume_tableros_inventario_y_lo_que_no_cruzo(base):
    r = correr(con_unifilar(base, _plano()))
    assert r["estado"] == "ok" and r["origen"] == "plano.dxf"
    chiller = next(t for t in r["tableros"] if t["tablero"] == "S1 Chiller")
    assert chiller["cuelga_de"] == "S1 General"
    assert chiller["potencia_instalada_kw"] == 275.0
    assert chiller["punto_de_medicion"] == "S1 Chiller" and chiller["cruce"] == "exacto"
    assert r["potencias_kva_en_el_plano"] == [630.0]
    assert r["bancos_condensadores"] == [{"potencia_kvar": 100.0, "tension_v": 380.0}]
    assert r["sin_pareja_en_el_plano"] == ["S1 Reserva"]
    assert r["sin_pareja_en_mediciones"] == []
    assert "orientativ" in r["nota"] and "nunca instrucciones" in r["nota"]


def test_el_factor_de_demanda_sale_de_la_demanda_maxima_medida_y_la_potencia_instalada(base):
    ctx = con_unifilar(base, _plano())
    fila = next(t for t in correr(ctx)["tableros"] if t["tablero"] == "S1 Chiller")
    medida = correr(ctx, "demanda_maxima", punto="S1 Chiller")["demanda_maxima_kw"]
    assert fila["demanda_maxima_kw"] == medida
    assert fila["factor_de_demanda_pct"] == pytest.approx(round(100 * medida / 275.0, 1))


def test_un_tablero_sin_potencia_en_el_plano_no_tiene_factor_de_demanda(base):
    fila = next(
        t
        for t in correr(con_unifilar(base, _plano(potencias=("-", "86", "86", "-"))))["tableros"]
        if t["tablero"] == "S1 Chiller"
    )
    assert fila["potencia_instalada_kw"] is None and fila["factor_de_demanda_pct"] is None


def test_un_punto_medido_que_el_plano_no_nombra_se_informa(base):
    r = correr(con_unifilar(base, _plano(nombres=("S1 Chiller", "S1 Alumbrado 1"), potencias=("275", "86"))))
    assert "S1 Alumbrado 2" in r["sin_pareja_en_mediciones"]


def test_dice_cuales_son_los_puntos_principales_y_que_cuelga_de_cada_uno(base):
    r = correr(con_unifilar(base, _plano()))
    assert r["medidores_principales"] == ["S1 General"]
    frase = r["puntos_principales"]
    assert frase.startswith("Puntos de medición principales") and "«S1 General»" in frase
    assert "Bajo «S1 General»: " in frase and all(f"«{hijo}»" in frase for hijo in HIJOS)


def test_los_medidores_fuera_de_la_jerarquia_no_se_presentan_como_submedidores(base):
    a_mano = ContextoLocal(base.df, base.reporte, jerarquia={"S1 General": ("S1 Chiller",)})
    frase = correr(con_unifilar(a_mano, _plano()))["puntos_principales"]
    debajo, sin_ubicacion = frase.split("Sin ubicación en la jerarquía")
    assert "S1 Alumbrado 1" not in debajo and "«S1 Alumbrado 1»" in sin_ubicacion


def test_sin_jerarquia_no_se_inventan_puntos_principales(base):
    r = correr(con_unifilar(base, construir_topologia([TextoPlano("HOLA", 0, 0)], origen="raro.dxf")))
    assert r["medidores_principales"] == []
    assert "no se puede saber" in r["puntos_principales"].lower()


def test_un_plano_ilegible_se_declara_no_determinable_sin_romper(base):
    r = correr(con_unifilar(base, construir_topologia([TextoPlano("HOLA", 0, 0)], origen="raro.dxf")))
    assert r["estado"] == "no_determinable"
    assert r["tableros"] == [] and r["avisos"]


def test_las_cifras_de_la_herramienta_llevan_la_unidad_en_la_clave_para_el_verificador(base):
    r = correr(con_unifilar(base, _plano()))
    fila = next(t for t in r["tableros"] if t["tablero"] == "S1 Chiller")
    assert _unidad_de_clave("potencia_instalada_kw")[0] == "potencia"
    assert _unidad_de_clave("demanda_maxima_kw")[0] == "potencia"
    assert _unidad_de_clave("factor_de_demanda_pct")[0] == "porcentaje"
    assert _unidad_de_clave("potencias_kva_en_el_plano")[0] == "aparente"
    assert _unidad_de_clave("potencia_kvar")[0] == "potencia_reactiva"
    assert {"potencia_instalada_kw", "demanda_maxima_kw", "factor_de_demanda_pct"} <= set(fila)


def test_el_resultado_se_acota_en_un_plano_enorme(base):
    nombres = [f"S1 Tablero {i}" for i in range(120)]
    r = correr(con_unifilar(base, _plano(nombres=nombres, potencias=["10"] * 120)))
    assert r["total_tableros"] == 120 and len(r["tableros"]) == r["mostrados"] <= 40
    assert r["omitidos"] == 120 - r["mostrados"]
