"""F06: verificador aritmético determinista del recibo (sin modelo de lenguaje)."""

import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.recibos import Recibo, Tolerancias, verificar_recibo
from tests.recibos_ejemplos import JSON_A, JSON_B, JSON_C, copia


def verificar(datos, **tolerancias):
    return verificar_recibo(Recibo.model_validate(datos), Tolerancias(**tolerancias) if tolerancias else None)


def sin_total_a_pagar(datos):
    """Quita el «total a pagar» para que un total alterado no dispare también esa comprobación."""
    return {**datos, "totales_a_pagar": []}


def comprobaciones(resultado):
    return {d.comprobacion for d in resultado.discrepancias}


# ----------------------------------------------------------------------------------- caso bueno


@pytest.mark.parametrize("datos", [JSON_A, JSON_B, JSON_C])
def test_los_recibos_que_cuadran_quedan_validados(datos):
    resultado = verificar(datos)
    assert resultado.veredicto == "validado"
    assert resultado.discrepancias == ()
    assert resultado.comprobaciones_realizadas > 0


def test_el_precio_en_centimos_y_la_energia_en_mwh_se_comparan_con_sus_unidades():
    resultado = verificar(JSON_A)
    assert resultado.veredicto == "validado"  # 100.000 kWh x 2,5 ctm. = 2.500 y 12,5 MWh x 40 US$/MWh = 500


def test_un_precio_por_kwh_con_cantidad_en_mwh_se_convierte():
    datos = copia(JSON_C)
    datos["facturas"][0]["conceptos"][0].update(cantidad=2.0, unidad="MWh")
    assert verificar(datos).veredicto == "validado"  # 2 MWh x 0,15 US$/kWh = 300


# ------------------------------------------------------------------------------ cantidad x precio


def test_un_precio_impreso_que_no_cuadra_con_el_importe_se_describe_como_hecho():
    datos = copia(JSON_A)
    concepto = datos["facturas"][0]["conceptos"][0]
    concepto["precio_unitario"] = 52.0  # el importe impreso sigue siendo 500
    resultado = verificar(datos)
    assert resultado.veredicto == "con_discrepancias"
    (d,) = [d for d in resultado.discrepancias if d.comprobacion == "cantidad_por_precio"]
    assert d.cifra == "importe"
    assert d.esperado == pytest.approx(650.0)  # 12,5 x 52
    assert d.encontrado == pytest.approx(500.0)
    assert d.diferencia == pytest.approx(-150.0)
    assert "factura 1" in d.ubicacion and "Horas Punta" in d.ubicacion
    assert "culpa" not in d.descripcion.lower() and "error de lectura" not in d.descripcion.lower()


def test_la_prima_en_punta_no_se_pierde_aunque_los_subtotales_sumen():
    """Caso típico: el precio impreso es único, pero la energía en punta se cobra con prima."""
    datos = copia(JSON_A)
    concepto = datos["facturas"][0]["conceptos"][0]
    concepto["importe"] = 625.0  # 25 % más que 12,5 x 40
    factura = datos["facturas"][0]
    factura["subtotal"] = 625.0 + 3500.0 + 650.0
    factura["igv"] = round(0.18 * factura["subtotal"], 2)
    factura["total"] = round(factura["subtotal"] + factura["igv"], 2)
    resultado = verificar(sin_total_a_pagar(datos))
    assert comprobaciones(resultado) == {"cantidad_por_precio"}


def test_una_cantidad_con_unidad_incompatible_con_el_precio_se_omite_y_no_se_acusa():
    datos = copia(JSON_A)
    datos["facturas"][0]["conceptos"][2].update(unidad="kW", unidad_precio="US$/MWh")
    resultado = verificar(datos)
    assert resultado.veredicto == "validado"
    assert any("Potencia HP" in o for o in resultado.comprobaciones_omitidas)


def test_un_concepto_con_cantidad_pero_sin_precio_queda_como_omitido():
    datos = copia(JSON_A)
    del datos["facturas"][0]["conceptos"][2]["precio_unitario"]
    datos["facturas"][0]["conceptos"][2].pop("unidad_precio")
    resultado = verificar(datos)
    assert any("precio" in o and "Potencia HP" in o for o in resultado.comprobaciones_omitidas)


# ----------------------------------------------------------------------------- sumas e impuesto


def test_una_suma_de_conceptos_que_no_cuadra_con_el_subtotal():
    datos = copia(JSON_A)
    datos["facturas"][0]["conceptos"][1]["importe"] = 3400.0
    resultado = verificar(datos)
    (d,) = [d for d in resultado.discrepancias if d.comprobacion == "suma_conceptos"]
    assert d.esperado == pytest.approx(4550.0) and d.encontrado == pytest.approx(4650.0)
    assert d.diferencia == pytest.approx(100.0)
    assert d.ubicacion == "factura 1 (USD)"


def test_un_igv_mal_calculado():
    datos = copia(JSON_A)
    factura = datos["facturas"][1]
    factura["igv"] = 900.0
    factura["total"] = factura["subtotal"] + 900.0  # el total sí suma, lo que falla es la tasa
    resultado = verificar(sin_total_a_pagar(datos))
    assert comprobaciones(resultado) == {"igv_sobre_base"}
    (d,) = resultado.discrepancias
    assert d.esperado == pytest.approx(984.6) and d.encontrado == pytest.approx(900.0)


def test_un_total_que_no_es_subtotal_mas_igv():
    datos = copia(JSON_A)
    datos["facturas"][0]["total"] = 5500.0
    resultado = verificar(sin_total_a_pagar(datos))
    assert comprobaciones(resultado) == {"subtotal_mas_igv"}
    assert resultado.discrepancias[0].diferencia == pytest.approx(13.0)


def test_una_diferencia_de_redondeo_se_tolera_y_una_mayor_no():
    datos = copia(JSON_B)
    datos["facturas"][0]["igv"] = 744.75  # la cuenta exacta da 744,759: un céntimo de redondeo
    datos["facturas"][0]["total"] = 4882.30
    assert verificar(sin_total_a_pagar(datos)).veredicto == "validado"
    datos["facturas"][0]["igv"] = 744.81  # 0,05 de más
    datos["facturas"][0]["total"] = 4882.36
    assert comprobaciones(verificar(sin_total_a_pagar(datos))) == {"igv_sobre_base"}


def test_la_tolerancia_es_configurable():
    datos = copia(JSON_B)
    datos["facturas"][0]["igv"] = 744.81
    datos["facturas"][0]["total"] = 4882.36
    assert verificar(sin_total_a_pagar(datos), redondeo=0.1).veredicto == "validado"


def test_la_tasa_de_igv_es_configurable():
    datos = copia(JSON_C)
    factura = datos["facturas"][0]
    factura["igv"], factura["total"] = 57.0, 357.0  # 19 %
    assert comprobaciones(verificar(datos)) == {"igv_sobre_base"}
    assert verificar(datos, tasa_igv=0.19).veredicto == "validado"


def test_la_tasa_de_igv_cero_sirve_para_facturas_exoneradas():
    datos = copia(JSON_C)
    factura = datos["facturas"][0]
    factura["igv"], factura["total"] = 0.0, 300.0
    assert verificar(datos, tasa_igv=0.0).veredicto == "validado"


# --------------------------------------------------------------------------------------- energía


def test_la_energia_en_punta_no_puede_superar_a_la_total():
    datos = copia(JSON_B)
    datos["energia_punta"] = {"valor": 12000.0, "unidad": "kWh"}
    resultado = verificar(datos)
    assert "energia_punta_vs_total" in comprobaciones(resultado)
    (d,) = [d for d in resultado.discrepancias if d.comprobacion == "energia_punta_vs_total"]
    assert d.encontrado == pytest.approx(12000.0) and d.esperado == pytest.approx(10000.0)


def test_punta_mas_fuera_de_punta_debe_dar_la_total():
    datos = copia(JSON_B)
    datos["energia_fuera_punta"] = {"valor": 8000.0, "unidad": "kWh"}
    assert comprobaciones(verificar(datos)) == {"energia_punta_mas_fuera_punta"}


def test_las_energias_en_unidades_distintas_se_comparan_en_kwh():
    datos = copia(JSON_B)
    datos["energia_activa_total"] = {"valor": 10.0, "unidad": "MWh"}
    assert verificar(datos).veredicto == "validado"


def test_una_energia_en_mwh_con_punta_en_kwh_que_excede_se_detecta():
    datos = copia(JSON_B)
    datos["energia_activa_total"] = {"valor": 1.0, "unidad": "MWh"}
    assert "energia_punta_vs_total" in comprobaciones(verificar(datos))


def test_una_magnitud_negativa_es_una_discrepancia():
    datos = copia(JSON_B)
    datos["demanda_maxima"] = {"valor": -45.3, "unidad": "kW"}
    resultado = verificar(datos)
    (d,) = [d for d in resultado.discrepancias if d.comprobacion == "magnitud_negativa"]
    assert d.ubicacion == "demanda_maxima" and d.encontrado == pytest.approx(-45.3)


# ---------------------------------------------------------------------------------- total a pagar


def test_el_total_a_pagar_debe_ser_la_suma_de_los_totales_de_su_moneda():
    datos = copia(JSON_A)
    datos["totales_a_pagar"][1]["importe"] = 7000.0
    resultado = verificar(datos)
    assert comprobaciones(resultado) == {"total_a_pagar"}
    assert "PEN" in resultado.discrepancias[0].ubicacion


def test_el_total_a_pagar_suma_varias_facturas_de_la_misma_moneda():
    datos = copia(JSON_A)
    extra = copia(JSON_A["facturas"][1])
    datos["facturas"].append(extra)
    datos["totales_a_pagar"][1]["importe"] = 2 * 6454.6
    assert verificar(datos).veredicto == "validado"


def test_un_total_a_pagar_sin_facturas_en_esa_moneda_se_omite():
    datos = copia(JSON_B)
    datos["totales_a_pagar"].append({"moneda": "USD", "importe": 10.0})
    resultado = verificar(datos)
    assert resultado.veredicto == "validado"
    assert any("USD" in o and "total a pagar" in o for o in resultado.comprobaciones_omitidas)


def test_un_total_a_pagar_con_una_factura_sin_total_se_omite():
    datos = copia(JSON_A)
    datos["facturas"][1]["total"] = None
    resultado = verificar(datos)
    assert any("PEN" in o and "total a pagar" in o for o in resultado.comprobaciones_omitidas)


# ---------------------------------------------------------------------------- no determinable


def test_sin_campos_suficientes_el_veredicto_es_no_determinable():
    datos = {"facturas": [{"moneda": "USD", "conceptos": [{"descripcion": "Energía", "importe": 10.0}]}]}
    resultado = verificar(datos)
    assert resultado.veredicto == "no_determinable"
    assert resultado.comprobaciones_realizadas == 0
    assert resultado.comprobaciones_omitidas


def test_una_factura_sin_ninguna_comprobacion_impide_validar_el_recibo():
    datos = copia(JSON_B)
    datos["facturas"].append({"moneda": "USD", "conceptos": [{"descripcion": "Otro cargo", "importe": 5.0}]})
    resultado = verificar(datos)
    assert resultado.veredicto == "no_determinable"
    assert resultado.discrepancias == ()
    assert resultado.comprobaciones_realizadas > 0


def test_una_discrepancia_manda_sobre_una_factura_no_determinable():
    datos = copia(JSON_B)
    datos["facturas"][0]["igv"] = 700.0
    datos["facturas"].append({"moneda": "USD", "conceptos": [{"descripcion": "Otro cargo", "importe": 5.0}]})
    assert verificar(datos).veredicto == "con_discrepancias"


def test_con_solo_el_subtotal_se_valida_lo_que_se_puede_y_se_dice_lo_que_falta():
    datos = {
        "facturas": [
            {
                "moneda": "PEN",
                "conceptos": [{"descripcion": "A", "importe": 10.0}, {"descripcion": "B", "importe": 5.5}],
                "subtotal": 15.5,
            }
        ]
    }
    resultado = verificar(datos)
    assert resultado.veredicto == "validado"
    assert resultado.comprobaciones_realizadas == 1
    assert any("igv" in o.lower() for o in resultado.comprobaciones_omitidas)


# ------------------------------------------------------------------------------------ contrato


@pytest.mark.parametrize(
    "parametros",
    [
        {"redondeo": -0.01},
        {"relativa_producto": -1.0},
        {"relativa_energia": -1.0},
        {"tasa_igv": 1.5},
        {"tasa_igv": -0.1},
    ],
)
def test_tolerancias_invalidas_dan_un_error_accionable(parametros):
    with pytest.raises(ErrorDatos) as exc:
        Tolerancias(**parametros)
    assert all(clave in str(exc.value) for clave in ("ERROR:", "WHY:", "FIX:"))


def test_el_resultado_es_inmutable_y_serializable():
    resultado = verificar(JSON_A)
    with pytest.raises(ValueError):
        resultado.veredicto = "con_discrepancias"
    assert '"veredicto":"validado"' in resultado.model_dump_json()


def test_verificar_no_modifica_el_recibo():
    recibo = Recibo.model_validate(JSON_A)
    antes = recibo.model_dump_json()
    verificar_recibo(recibo)
    assert recibo.model_dump_json() == antes
