"""Un recibo visto como una fila mensual: energía, demanda, reactiva e importes por moneda, sin inventar nada."""

import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.recibos import Recibo
from agente_energia.recibos.mensual import MesFacturado, mes_facturado, meses_facturados
from tests.recibos_ejemplos import JSON_A, JSON_B, JSON_C, copia


def _mes(datos: dict) -> MesFacturado:
    resultado = mes_facturado(Recibo.model_validate(datos))
    assert resultado is not None
    return resultado


def test_un_recibo_con_dos_monedas_separa_los_importes_sin_convertir():
    m = _mes(JSON_A)
    assert m.mes == "2025-03" and m.dias == 31
    assert m.kwh == pytest.approx(100_000) and m.kwh_en_punta == pytest.approx(12_500)
    assert m.kwh_fuera_de_punta == pytest.approx(87_500)
    assert m.demanda_maxima_kw == pytest.approx(120.5) and m.demanda_facturada_en_punta_kw == pytest.approx(100.0)
    assert m.total_a_pagar == {"USD": 5487.0, "PEN": 6454.6}


def test_la_energia_se_separa_de_los_peajes_y_la_reactiva_se_reconoce_por_su_descripcion():
    m = _mes(JSON_A)
    assert m.energia_sin_igv == {"USD": pytest.approx(4000.0)}  # el «Peaje Secundario» en kWh NO es energía
    assert m.reactiva_sin_igv == {"PEN": pytest.approx(300.0)}
    assert m.exceso_reactiva_kvarh == pytest.approx(10_000)


def test_el_precio_medio_de_la_energia_sale_de_los_conceptos_y_no_se_convierte_de_moneda():
    assert _mes(JSON_A).precio_medio_energia("USD") == pytest.approx(0.04)  # 4 000 US$ entre 100 000 kWh
    assert _mes(JSON_A).precio_medio_energia("PEN") is None
    assert _mes(JSON_B).precio_medio_energia("PEN") == pytest.approx(4125.05 / 10_000)
    assert _mes(JSON_C).precio_medio_energia("USD") == pytest.approx(0.15)


def test_la_tasa_de_igv_sale_del_propio_recibo():
    assert _mes(JSON_A).tasa_igv == pytest.approx(0.18)
    sin_igv = copia(JSON_C)
    sin_igv["facturas"][0]["igv"] = None
    assert _mes(sin_igv).tasa_igv == pytest.approx(0.18)  # sin dato, la tasa legal por defecto


def test_participacion_en_punta_y_consumo_por_dia():
    m = _mes(JSON_B)
    assert m.pct_en_punta == pytest.approx(12.505)
    assert m.kwh_por_dia == pytest.approx(10_000 / 30)


def test_el_factor_de_carga_es_energia_sobre_demanda_por_horas_del_mes():
    m = _mes(JSON_B)
    assert m.factor_de_carga_pct == pytest.approx(100 * 10_000 / (45.3 * 30 * 24))


def test_un_factor_de_carga_imposible_no_se_entrega():
    # 100 MWh con una demanda de 120 kW en 31 días rebasa el 100 %: las dos cifras no pueden ser del mismo periodo
    assert _mes(JSON_A).factor_de_carga_pct is None


def test_sin_periodo_no_se_puede_ubicar_en_un_mes():
    sin_periodo = copia(JSON_B)
    sin_periodo["periodo"] = None
    assert mes_facturado(Recibo.model_validate(sin_periodo)) is None


def test_lo_que_el_recibo_no_dice_queda_en_none():
    m = _mes(JSON_C)
    assert m.kwh_en_punta is None and m.demanda_maxima_kw is None and m.exceso_reactiva_kvarh is None
    assert m.pct_en_punta is None and m.factor_de_carga_pct is None


def test_varios_recibos_salen_ordenados_por_mes_y_avisan_de_los_que_no_tienen_periodo():
    sin_periodo = copia(JSON_B)
    sin_periodo["periodo"] = None
    recibos = [Recibo.model_validate(d) for d in (JSON_B, JSON_A, sin_periodo)]
    meses, avisos = meses_facturados(recibos)
    assert [m.mes for m in meses] == ["2025-03", "2025-09"]
    assert len(avisos) == 1 and "periodo" in avisos[0]


def test_dos_recibos_del_mismo_mes_no_se_adivinan():
    with pytest.raises(ErrorDatos, match="2025-09"):
        meses_facturados([Recibo.model_validate(JSON_B), Recibo.model_validate(JSON_B)])


# --- lo que enseñaron los recibos reales ------------------------------------------------------------------------


def _con_lineas(*lineas: tuple) -> dict:
    """Un recibo en dólares sin el total de energía impreso: solo líneas (descripcion, cantidad, unidad, importe)."""
    datos = copia(JSON_C)
    datos["energia_activa_total"] = None
    datos["facturas"][0]["conceptos"] = [
        {"descripcion": d, "cantidad": c, "unidad": u, "importe": i} for d, c, u, i in lineas
    ]
    return datos


def test_una_linea_de_subtotal_no_es_energia_ni_se_cuenta_dos_veces():
    m = _mes(
        _con_lineas(
            ("Horas Punta (HP)", 50.0, "MWh", 1950.0),
            ("Horas Fuera de Punta (HFP)", 150.0, "MWh", 5850.0),
            ("Sub Total Energía", 200.0, "MWh", 7800.0),
        )
    )
    assert m.energia_sin_igv == {"USD": pytest.approx(7800.0)}
    assert m.kwh == pytest.approx(200_000)


def test_los_cargos_regulados_en_kwh_o_mwh_no_son_la_energia():
    m = _mes(
        _con_lineas(
            ("Horas Punta (HP)", 10.0, "MWh", 390.0),
            ("FOSE", 2629.9, "MWh", 612.66),
            ("FISE", 214.0, "kWh", 3629.75),
            ("LER", 214.0, "MWh", 2349.22),
            ("Peaje Secundario (AD6-MT)", 223271.0, "kWh", 4905.49),
        )
    )
    assert m.energia_sin_igv == {"USD": pytest.approx(390.0)} and m.kwh == pytest.approx(10_000)


def test_sin_el_total_impreso_el_kwh_sale_de_las_lineas_de_energia_y_se_declara():
    m = _mes(
        _con_lineas(
            ("Horas Punta (HP)", 48.433, "MWh", 1869.03), ("Horas Fuera de Punta (HFP)", 178.203, "MWh", 6876.85)
        )
    )
    assert m.kwh == pytest.approx(226_636) and m.kwh_de_las_lineas is True
    assert m.precio_medio_energia("USD") == pytest.approx(8745.88 / 226_636)


def test_con_el_total_impreso_ese_manda_y_no_se_usa_el_respaldo():
    m = _mes(JSON_B)
    assert m.kwh == pytest.approx(10_000) and m.kwh_de_las_lineas is False


def test_sin_total_ni_lineas_de_energia_el_kwh_queda_vacio():
    m = _mes(_con_lineas(("Cargo fijo", None, None, 12.5)))
    assert m.kwh is None and m.kwh_de_las_lineas is False


def test_si_las_lineas_de_energia_suman_el_subtotal_impreso_se_usan():
    m = _mes(
        _con_lineas(
            ("Horas Punta (HP)", 50.0, "MWh", 1950.0),
            ("Horas Fuera de Punta (HFP)", 150.0, "MWh", 5850.0),
            ("Sub Total Energía", 200.0, "MWh", 7800.0),
        )
    )
    assert m.energia_incompleta is False and m.kwh == pytest.approx(200_000)


def test_si_falta_una_linea_de_energia_el_subtotal_impreso_lo_delata_y_no_se_usa_nada():
    # el modelo leyó solo las horas fuera de punta: 150 MWh frente a un subtotal impreso de 200 MWh
    m = _mes(
        _con_lineas(
            ("Horas Fuera de Punta (HFP)", 150.0, "MWh", 5850.0),
            ("Sub Total Energía", 200.0, "MWh", 7800.0),
        )
    )
    assert m.energia_incompleta is True
    assert m.kwh is None and m.energia_sin_igv == {} and m.precio_medio_energia("USD") is None
