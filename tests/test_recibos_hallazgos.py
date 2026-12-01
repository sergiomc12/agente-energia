"""Reglas sobre los meses facturados: consumo atípico (+30 % frente al mes anterior), precio, reactiva y calidad."""

import pytest

from agente_energia.recibos import Recibo
from agente_energia.recibos.hallazgos import (
    hallazgos_contra_el_plano,
    hallazgos_de_calidad,
    hallazgos_de_consumo,
    hallazgos_de_precio,
    hallazgos_de_reactiva,
)
from agente_energia.recibos.leido import ReciboLeido
from agente_energia.recibos.mensual import MesFacturado
from agente_energia.unifilar.carga import CargaConectada
from tests.recibos_ejemplos import JSON_B, copia


def _mes(mes: str, kwh: float, dias: int = 30, **resto) -> MesFacturado:
    return MesFacturado(mes=mes, dias=dias, kwh=kwh, **resto)


def _con_precio(mes: str, kwh: float, precio_por_kwh: float, moneda: str = "USD", **resto) -> MesFacturado:
    return _mes(
        mes,
        kwh,
        energia_sin_igv={moneda: kwh * precio_por_kwh},
        energia_facturada_kwh={moneda: kwh},
        **resto,
    )


# --- consumo ----------------------------------------------------------------------------------------------------


def test_un_consumo_30_por_ciento_sobre_el_mes_anterior_es_una_anomalia_media():
    h = hallazgos_de_consumo([_mes("2026-02", 10_000), _mes("2026-03", 14_500)])
    assert len(h) == 1
    assert (
        h[0].tipo == "consumo_mensual_atipico"
        and h[0].punto == "recibo 2026-03 (consumo)"
        and h[0].severidad == "media"
    )
    assert h[0].evidencia["variacion_pct"] == pytest.approx(45.0)
    assert h[0].evidencia["exceso_kwh_del_mes"] == pytest.approx(4_500)


def test_un_salto_de_mas_del_60_por_ciento_es_grave():
    h = hallazgos_de_consumo([_mes("2026-02", 10_000), _mes("2026-03", 18_000)])
    assert h[0].severidad == "alta"


def test_un_aumento_menor_al_umbral_no_se_marca():
    assert hallazgos_de_consumo([_mes("2026-02", 10_000), _mes("2026-03", 12_900)]) == []


def test_meses_no_consecutivos_no_se_comparan():
    assert hallazgos_de_consumo([_mes("2026-01", 10_000), _mes("2026-03", 20_000)]) == []


def test_se_compara_por_dia_y_no_por_mes_calendario():
    # febrero tiene 28 días: la misma energía diaria no es una caída
    assert hallazgos_de_consumo([_mes("2026-01", 31_000, dias=31), _mes("2026-02", 28_000, dias=28)]) == []


def test_una_caida_fuerte_tambien_se_informa_pero_como_menos_grave():
    h = hallazgos_de_consumo([_mes("2026-02", 10_000), _mes("2026-03", 6_000)])
    assert h[0].evidencia["sentido"] == "bajo" and h[0].severidad == "baja"
    assert "exceso_kwh_del_mes" not in h[0].evidencia


def test_la_vuelta_a_lo_normal_tras_un_pico_no_se_reporta_como_una_caida():
    # 10 000 -> 14 500 (+45 %) -> 10 000 (-31 %): el segundo salto solo deshace el primero
    meses = [_mes("2026-02", 10_000), _mes("2026-03", 14_500), _mes("2026-04", 10_000)]
    assert [h.punto for h in hallazgos_de_consumo(meses)] == ["recibo 2026-03 (consumo)"]


def test_una_caida_despues_de_un_mes_normal_si_se_reporta():
    meses = [_mes("2026-02", 10_000), _mes("2026-03", 10_400), _mes("2026-04", 6_000)]
    assert [h.punto for h in hallazgos_de_consumo(meses)] == ["recibo 2026-04 (consumo)"]


def test_sin_energia_en_alguno_de_los_dos_meses_no_hay_comparacion():
    assert hallazgos_de_consumo([MesFacturado("2026-02", 28), _mes("2026-03", 99_000)]) == []


# --- precio -----------------------------------------------------------------------------------------------------


def test_un_salto_de_precio_de_la_energia_es_grave_y_calcula_cuanto_se_pago_de_mas():
    h = hallazgos_de_precio([_con_precio("2026-06", 240_000, 0.0392), _con_precio("2026-07", 228_000, 0.10385)])
    assert len(h) == 1 and h[0].tipo == "precio_energia_atipico" and h[0].severidad == "alta"
    assert h[0].punto == "recibo 2026-07 (precio)" and h[0].evidencia["moneda"] == "USD"
    assert h[0].evidencia["sobrecosto_periodo_dolares"] == pytest.approx((0.10385 - 0.0392) * 228_000)
    assert h[0].evidencia["precio_dolares_por_mwh"] == pytest.approx(103.85)
    assert h[0].evidencia["precio_dolares_por_mwh_antes_del_alza"] == pytest.approx(39.2)


def test_el_precio_en_soles_va_por_kwh():
    h = hallazgos_de_precio([_con_precio("2026-01", 10_000, 0.40, "PEN"), _con_precio("2026-02", 10_000, 0.55, "PEN")])
    assert h[0].severidad == "media" and h[0].evidencia["moneda"] == "PEN"
    assert h[0].evidencia["sobrecosto_periodo_soles"] == pytest.approx(1_500)
    assert h[0].evidencia["precio_soles_por_kwh"] == pytest.approx(0.55)


def test_un_precio_que_baja_o_sube_poco_no_se_marca():
    assert hallazgos_de_precio([_con_precio("2026-01", 10_000, 0.40), _con_precio("2026-02", 10_000, 0.30)]) == []
    assert hallazgos_de_precio([_con_precio("2026-01", 10_000, 0.40), _con_precio("2026-02", 10_000, 0.50)]) == []


def test_los_precios_de_monedas_distintas_no_se_comparan():
    assert hallazgos_de_precio([_con_precio("2026-01", 10_000, 0.40, "PEN"), _con_precio("2026-02", 10_000, 9.0)]) == []


# --- reactiva ---------------------------------------------------------------------------------------------------


def _con_reactiva(mes: str, exceso: float | None, importe: float, total: float = 1000.0, **resto) -> MesFacturado:
    return _mes(
        mes,
        10_000,
        exceso_reactiva_kvarh=exceso,
        reactiva_sin_igv={"PEN": importe} if importe else {},
        total_a_pagar={"PEN": total * 1.18},
        **resto,
    )


def test_un_exceso_en_varios_meses_es_persistente_y_calcula_su_peso_en_la_factura():
    meses = [_con_reactiva(f"2026-0{m}", 5_000.0 if m != 3 else 0.0, 60.0 if m != 3 else 0.0) for m in range(1, 6)]
    h = hallazgos_de_reactiva(meses)
    assert len(h) == 1 and h[0].tipo == "exceso_reactiva" and h[0].punto == "suministro general (reactiva)"
    assert h[0].evidencia["persistente"] == 1 and h[0].evidencia["meses_con_exceso"] == 4
    assert h[0].evidencia["meses_analizados"] == 5
    assert h[0].evidencia["reactiva_mensual_media_soles"] == pytest.approx(48.0)  # 240 entre 5 meses
    assert h[0].evidencia["participacion_en_la_factura_pct"] == pytest.approx(4.8)
    assert h[0].severidad == "media"


def test_un_exceso_que_pesa_mas_del_5_por_ciento_es_grave():
    h = hallazgos_de_reactiva([_con_reactiva("2026-01", 9_000.0, 80.0), _con_reactiva("2026-02", 9_000.0, 80.0)])
    assert h[0].severidad == "alta"


def test_un_solo_mes_con_exceso_no_es_persistente():
    h = hallazgos_de_reactiva([_con_reactiva("2026-01", 0.0, 0.0), _con_reactiva("2026-02", 4_000.0, 50.0)])
    assert h[0].evidencia["persistente"] == 0 and h[0].evidencia["meses_con_exceso"] == 1


def test_sin_exceso_no_hay_hallazgo():
    assert hallazgos_de_reactiva([_con_reactiva("2026-01", 0.0, 0.0), _con_reactiva("2026-02", None, 0.0)]) == []


def test_con_un_banco_en_el_plano_el_hallazgo_lo_dice():
    meses = [_con_reactiva("2026-01", 8_000.0, 70.0), _con_reactiva("2026-02", 8_000.0, 70.0)]
    h = hallazgos_de_reactiva(meses, bancos_kvar=(100.0,))
    assert h[0].evidencia["banco_en_el_plano_kvar"] == pytest.approx(100.0)
    assert "banco" in h[0].explicacion.lower()


def test_sin_banco_se_orienta_una_potencia_minima_en_kvar():
    meses = [_con_reactiva("2026-01", 7_300.0, 70.0), _con_reactiva("2026-02", 7_300.0, 70.0)]
    h = hallazgos_de_reactiva(meses)
    assert "banco_en_el_plano_kvar" not in h[0].evidencia
    assert h[0].evidencia["kvar_minimo_orientativo_kvar"] == pytest.approx(7_300.0 / (30 * 24), abs=0.01)


# --- calidad de la lectura ----------------------------------------------------------------------------------------


def test_un_recibo_que_no_cuadra_aritmeticamente_es_un_posible_error_de_facturacion():
    malo = copia(JSON_B)
    malo["facturas"][0]["total"] = 9_999.0  # el total no es subtotal + IGV
    lectura = ReciboLeido.desde_recibo(Recibo.model_validate(malo))
    h = hallazgos_de_calidad([lectura])
    assert [x.tipo for x in h] == ["recibo_no_cuadra"] and h[0].punto == "recibo 2025-09 (facturación)"
    assert h[0].severidad == "media" and h[0].evidencia["discrepancias"] >= 1


def test_un_recibo_que_cuadra_no_genera_hallazgo():
    assert hallazgos_de_calidad([ReciboLeido.desde_recibo(Recibo.model_validate(JSON_B))]) == []


def test_una_cifra_que_el_texto_no_respalda_vuelve_dudosa_la_lectura_y_no_se_acusa_al_proveedor():
    dudosa = ReciboLeido(
        recibo=Recibo.model_validate(JSON_B),
        veredicto="con_discrepancias",
        archivo="x.pdf",
        cifras_no_citadas=2,
        citas_verificadas=True,
    )
    h = hallazgos_de_calidad([dudosa])
    assert [x.tipo for x in h] == ["lectura_de_recibo_dudosa"] and h[0].evidencia["cifras_sin_respaldo"] == 2


# --- contraste con el plano -------------------------------------------------------------------------------------


def test_una_energia_que_la_carga_del_plano_no_permite_es_una_incoherencia_grave():
    # 100 kW conectados en 30 días dan como máximo 72 000 kWh: facturar más no es posible
    carga = CargaConectada(100.0, ("TG-X1",), False)
    h = hallazgos_contra_el_plano([_mes("2026-01", 50_000), _mes("2026-02", 90_000)], carga)
    energia = [x for x in h if x.tipo == "energia_sobre_el_plano"]
    assert len(energia) == 1 and energia[0].severidad == "alta" and energia[0].mes == "2026-02"
    assert energia[0].evidencia["kwh_maximo_del_mes_segun_el_plano"] == pytest.approx(72_000)
    assert energia[0].evidencia["meses_afectados"] == 1


def test_una_demanda_facturada_mayor_que_la_carga_del_plano_dice_que_el_plano_esta_incompleto():
    carga = CargaConectada(100.0, ("TG-X1",), False)
    h = hallazgos_contra_el_plano([_mes("2026-01", 10_000, demanda_maxima_kw=140.0)], carga)
    demanda = [x for x in h if x.tipo == "demanda_sobre_el_plano"]
    assert len(demanda) == 1 and demanda[0].severidad == "media"
    assert demanda[0].evidencia["demanda_maxima_kw"] == pytest.approx(140.0)
    assert demanda[0].evidencia["carga_conectada_kw"] == pytest.approx(100.0)


def test_dentro_de_lo_que_el_plano_permite_no_hay_hallazgo():
    carga = CargaConectada(500.0, ("TG-X1",), False)
    assert hallazgos_contra_el_plano([_mes("2026-01", 40_000, demanda_maxima_kw=140.0)], carga) == []


def test_una_lectura_hecha_por_un_modelo_que_no_cuadra_no_se_le_atribuye_al_proveedor():
    # los recibos reales leídos por el modelo local salieron con subtotales metidos como conceptos: es la lectura
    malo = copia(JSON_B)
    malo["facturas"][0]["total"] = 9_999.0
    de_pdf = ReciboLeido(
        recibo=Recibo.model_validate(malo),
        veredicto="con_discrepancias",
        archivo="r.pdf",
        discrepancias=ReciboLeido.desde_recibo(Recibo.model_validate(malo)).discrepancias,
        citas_verificadas=True,
    )
    h = hallazgos_de_calidad([de_pdf])
    assert [x.tipo for x in h] == ["lectura_de_recibo_dudosa"]
    assert h[0].evidencia["discrepancias"] >= 1 and "modelo" in h[0].explicacion


def test_un_precio_alto_que_se_mantiene_se_reporta_una_vez_con_el_sobrecosto_de_todo_el_tramo():
    meses = [
        _con_precio("2026-06", 100_000, 0.04),
        _con_precio("2026-07", 100_000, 0.10),
        _con_precio("2026-08", 100_000, 0.11),
        _con_precio("2026-09", 100_000, 0.14),  # sube otro 27 %: sigue siendo el mismo tramo
    ]
    h = hallazgos_de_precio(meses)
    assert len(h) == 1 and h[0].punto == "recibo 2026-07 (precio)" and h[0].evidencia["meses_con_precio_alto"] == 3
    assert h[0].evidencia["sobrecosto_periodo_dolares"] == pytest.approx((0.06 + 0.07 + 0.10) * 100_000)


def test_el_tramo_de_precio_alto_termina_cuando_el_precio_vuelve_a_lo_normal_y_otro_salto_es_otro_hallazgo():
    meses = [
        _con_precio("2026-01", 10_000, 0.04),
        _con_precio("2026-02", 10_000, 0.10),
        _con_precio("2026-03", 10_000, 0.04),
        _con_precio("2026-04", 10_000, 0.12),
    ]
    h = hallazgos_de_precio(meses)
    assert [(x.punto, x.evidencia["meses_con_precio_alto"]) for x in h] == [
        ("recibo 2026-02 (precio)", 1),
        ("recibo 2026-04 (precio)", 1),
    ]


def test_un_mes_sin_precio_conocido_corta_el_tramo():
    meses = [_con_precio("2026-01", 10_000, 0.04), _con_precio("2026-02", 10_000, 0.10), _mes("2026-03", 10_000)]
    assert hallazgos_de_precio(meses)[0].evidencia["meses_con_precio_alto"] == 1


def test_varias_lecturas_dudosas_dan_una_sola_alerta_con_sus_meses():
    def dudosa(datos):
        return ReciboLeido(
            recibo=Recibo.model_validate(datos),
            veredicto="con_discrepancias",
            cifras_no_citadas=1,
            citas_verificadas=True,
        )

    otro = copia(JSON_B)
    otro["periodo"] = {"mes": 10, "anio": 2025}
    h = hallazgos_de_calidad([dudosa(JSON_B), dudosa(otro)])
    assert len(h) == 1 and h[0].tipo == "lectura_de_recibo_dudosa" and h[0].punto == "suministro general (lecturas)"
    assert h[0].evidencia["recibos_dudosos"] == 2 and h[0].evidencia["cifras_sin_respaldo"] == 2
    assert "2025-09" in h[0].explicacion and "2025-10" in h[0].explicacion
