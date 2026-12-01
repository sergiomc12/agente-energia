"""Una lectura dudosa (PDF leído por un modelo que no cuadra) no puede fabricar hallazgos de confianza normal."""

import json

import pytest

from agente_energia.agente.catalogo import crear_registro
from agente_energia.agente.contexto_recibos import ContextoRecibos
from agente_energia.recibos.hallazgos import hallazgos_de_consumo, hallazgos_de_precio, hallazgos_de_reactiva
from agente_energia.recibos.leido import ReciboLeido
from agente_energia.recibos.mensual import MesFacturado
from agente_energia.sintetico.recibos import ConfigRecibos, recibos_sinteticos


def _mes(mes: str, kwh: float, **resto) -> MesFacturado:
    return MesFacturado(mes=mes, dias=30, kwh=kwh, **resto)


def _con_precio(mes: str, kwh: float, precio: float, **resto) -> MesFacturado:
    return _mes(mes, kwh, energia_sin_igv={"USD": kwh * precio}, energia_facturada_kwh={"USD": kwh}, **resto)


def test_un_recibo_leido_por_un_modelo_con_discrepancias_es_dudoso_y_uno_estructurado_no():
    recibos, _ = recibos_sinteticos(ConfigRecibos(meses=2))
    de_pdf = ReciboLeido(recibo=recibos[0], veredicto="con_discrepancias", citas_verificadas=True, cifras_no_citadas=1)
    assert de_pdf.dudosa is True
    assert ReciboLeido.desde_recibo(recibos[1]).dudosa is False


def test_el_contexto_marca_los_meses_de_lectura_dudosa():
    recibos, _ = recibos_sinteticos(ConfigRecibos(meses=3))
    dudoso = ReciboLeido(recibo=recibos[1], veredicto="con_discrepancias", citas_verificadas=True, cifras_no_citadas=1)
    lecturas = (ReciboLeido.desde_recibo(recibos[0]), dudoso, ReciboLeido.desde_recibo(recibos[2]))
    assert [m.lectura_dudosa for m in ContextoRecibos(lecturas).meses] == [False, True, False]


def test_no_se_compara_el_consumo_sacado_de_las_lineas_de_una_lectura_dudosa():
    # agosto: el modelo omitió las horas punta; setiembre parece +31 % solo por eso
    meses = [
        _mes("2026-08", 168_156, kwh_de_las_lineas=True, lectura_dudosa=True),
        _mes("2026-09", 213_565, kwh_de_las_lineas=True, lectura_dudosa=True),
    ]
    assert hallazgos_de_consumo(meses) == []


def test_el_consumo_con_total_impreso_si_se_compara_aunque_la_lectura_sea_dudosa():
    meses = [_mes("2026-08", 100_000, lectura_dudosa=True), _mes("2026-09", 150_000, lectura_dudosa=True)]
    assert len(hallazgos_de_consumo(meses)) == 1


def test_el_consumo_de_las_lineas_de_una_lectura_sin_dudas_si_se_compara():
    meses = [_mes("2026-08", 100_000, kwh_de_las_lineas=True), _mes("2026-09", 150_000, kwh_de_las_lineas=True)]
    assert len(hallazgos_de_consumo(meses)) == 1


def test_un_salto_de_precio_con_lectura_dudosa_se_marca_y_baja_su_confianza():
    meses = [_con_precio("2026-06", 100_000, 0.04), _con_precio("2026-07", 100_000, 0.10, lectura_dudosa=True)]
    h = hallazgos_de_precio(meses)
    assert h[0].evidencia["lectura_dudosa"] == 1 and "PDF" in h[0].explicacion


def test_la_dudosa_del_mes_de_antes_del_alza_tambien_cuenta():
    meses = [_con_precio("2026-06", 100_000, 0.04, lectura_dudosa=True), _con_precio("2026-07", 100_000, 0.10)]
    assert hallazgos_de_precio(meses)[0].evidencia["lectura_dudosa"] == 1


def test_con_lecturas_sin_dudas_el_hallazgo_no_lleva_la_marca():
    meses = [_con_precio("2026-06", 100_000, 0.04), _con_precio("2026-07", 100_000, 0.10)]
    assert hallazgos_de_precio(meses)[0].evidencia["lectura_dudosa"] == 0


def test_la_reactiva_calculada_con_lecturas_dudosas_lo_declara():
    meses = [
        _mes(m, 10_000, exceso_reactiva_kvarh=5_000.0, reactiva_sin_igv={"PEN": 60.0}, lectura_dudosa=True)
        for m in ("2026-01", "2026-02")
    ]
    assert hallazgos_de_reactiva(meses)[0].evidencia["lectura_dudosa"] == 1


def test_la_accion_de_un_hallazgo_con_lectura_dudosa_sale_con_confianza_baja_y_lo_explica():
    recibos, _ = recibos_sinteticos(ConfigRecibos(meses=6, mes_con_precio_alto=3, reactiva_desde=1))
    lecturas = tuple(
        ReciboLeido(recibo=r, veredicto="con_discrepancias", citas_verificadas=True, cifras_no_citadas=1)
        for r in recibos
    )
    acciones = json.loads(crear_registro(ContextoRecibos(lecturas)).ejecutar("priorizar_acciones", {}).texto)[
        "acciones"
    ]
    valoradas = [a for a in acciones if a["confianza"] is not None]
    assert valoradas and all(a["confianza"] == "baja" for a in valoradas)
    assert all(any("PDF" in s for s in a["supuestos"]) for a in valoradas)


@pytest.mark.parametrize("campo", ["lectura_dudosa"])
def test_el_campo_no_aparece_en_las_filas_de_consumo_ni_cambia_el_resto(campo):
    recibos, _ = recibos_sinteticos(ConfigRecibos(meses=2))
    fila = json.loads(
        crear_registro(ContextoRecibos(tuple(ReciboLeido.desde_recibo(r) for r in recibos)))
        .ejecutar("consumo_por_mes", {})
        .texto
    )["meses"][0]
    assert campo not in fila
