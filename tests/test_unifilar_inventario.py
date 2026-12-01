"""Inventario del plano por texto: transformadores (kVA), bancos de condensadores y relaciones de TC."""

import pytest

from agente_energia.unifilar.inventario import extraer_inventario
from agente_energia.unifilar.texto import TextoPlano


def _t(valor: str) -> TextoPlano:
    return TextoPlano(valor, 0.0, 0.0)


def test_potencias_en_kva_sin_repetir_y_ordenadas():
    textos = [_t("630kVA"), _t("1250 KVA"), _t("TR-1 630 kVA 22.9/0.40 kV"), _t("80 kVA")]
    assert extraer_inventario(textos).potencias_kva == (80.0, 630.0, 1250.0)


def test_un_kva_dentro_de_una_frase_larga_tambien_cuenta():
    inv = extraer_inventario([_t("ORIENTADO LAMINADO EN FRIO 630 kVA 10-22.9+/-2x2.5%/0.40-0.23 kV")])
    assert inv.potencias_kva == (630.0,)


def test_una_potencia_con_coma_decimal_se_lee():
    assert extraer_inventario([_t("37,5 kVA")]).potencias_kva == (37.5,)


def test_un_banco_de_condensadores_lleva_potencia_y_tension():
    inv = extraer_inventario([_t("100 KVAR,380V, 60Hz"), _t("220.8 kVAR, 460V, 60 Hz")])
    assert [(b.kvar, b.tension_v) for b in inv.bancos] == [(100.0, 380.0), (220.8, 460.0)]


def test_un_escalon_suelto_de_kvar_no_es_un_banco():
    inv = extraer_inventario([_t("20KVAR"), _t("25.8KVAR")])
    assert inv.bancos == ()


def test_relaciones_de_tc_en_amperios_primarios():
    textos = [_t("1250/ 5A"), _t("630/5A"), _t("2000/5A"), _t("TRES TRANSFORMADORES DE CORRIENTE 100/5/5A, 5VA")]
    assert extraer_inventario(textos).relaciones_tc == (100.0, 630.0, 1250.0, 2000.0)


def test_los_kvar_no_se_cuentan_como_kva():
    assert extraer_inventario([_t("100 KVAR,380V")]).potencias_kva == ()


def test_sin_textos_utiles_el_inventario_esta_vacio():
    inv = extraer_inventario([_t("HOLA"), _t("RESERVA")])
    assert (inv.potencias_kva, inv.bancos, inv.relaciones_tc) == ((), (), ())


# --- números con miles y otras formas de escribir una potencia (revisión de calidad) -----------------------------


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("1.250 kVA", (1250.0,)),
        ("1,250 kVA", (1250.0,)),
        ("TR-1 630 kVA", (630.0,)),  # el «1» es del nombre, no un millar
        ("TR1 630 kVA", (630.0,)),
        ("2x630kVA", (630.0,)),
        ("TR 800 kVA", (800.0,)),
        ("37,5 kVA", (37.5,)),
    ],
)
def test_potencias_escritas_con_miles_o_con_multiplicador(texto, esperado):
    assert extraer_inventario([_t(texto)]).potencias_kva == esperado


def test_una_potencia_ambigua_no_se_adivina_y_se_declara():
    inv = extraer_inventario([_t("10.000 kVA")])  # ¿diez mil o diez?
    assert inv.potencias_kva == ()
    assert any("10.000" in o for o in inv.omitidos)


@pytest.mark.parametrize("texto", ["1250 kVAh", "1250 kVAr", "50 kVArh"])
def test_las_energias_y_las_reactivas_no_son_potencias_kva(texto):
    assert extraer_inventario([_t(texto)]).potencias_kva == ()


def test_demasiadas_relaciones_de_tc_no_se_usan_y_se_declaran():
    textos = [_t(f"{100 + i * 10}/5A") for i in range(30)]
    inv = extraer_inventario(textos)
    assert inv.relaciones_tc == () and inv.omitidos


def test_un_numero_razonable_de_relaciones_de_tc_se_conserva():
    textos = [_t(f"{100 + i * 10}/5A") for i in range(12)]
    assert len(extraer_inventario(textos).relaciones_tc) == 12


def test_un_banco_con_miles_de_espacios_no_cuelga_la_lectura():
    import time

    inicio = time.perf_counter()
    extraer_inventario([TextoPlano("100kvar" + " " * 100_000 + "x", 0.0, 0.0)])
    assert time.perf_counter() - inicio < 5.0
