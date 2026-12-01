"""El periodo del recibo se recupera del texto por código cuando el modelo no lo trae (falla real con Qwen 9B)."""

import pytest

from agente_energia.recibos import Periodo, extraer_recibo
from agente_energia.recibos.periodo import periodo_del_texto
from tests.recibos_ejemplos import JSON_A, JSON_B, TEXTO_A, TEXTO_B, como_respuesta, copia


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("Mes: Abril 2026", (4, 2026)),
        ("Mes: Setiembre 2025", (9, 2025)),
        ("MES: DICIEMBRE DE 2026", (12, 2026)),
        ("Periodo de consumo 04/2025", (4, 2025)),
        ("Período de facturación: 10-2026", (10, 2026)),
        ("Periodo: Sept. 2026", (9, 2026)),
        ("Mes: Mayo 2026\nOtra línea\nMes: mayo 2026", (5, 2026)),
    ],
)
def test_lee_el_periodo_de_formas_comunes(texto, esperado):
    assert periodo_del_texto(texto) == Periodo(mes=esperado[0], anio=esperado[1])


@pytest.mark.parametrize(
    "texto",
    [
        "",
        "Demanda Mensual Coincidente (kW): 14/04/2026 19:00",  # una fecha no es el periodo
        "Información de Consumo del Mes\nDemanda Máxima en HP (kW): 16/04/2026 19:15",
        "Mes: Abril",  # sin año
        "Mes: Abril 2026\nMes: Mayo 2026",  # dos periodos distintos: ambiguo
        "Periodo de consumo 13/2026",  # el mes 13 no existe
        "Mes: Abril 1850",
    ],
)
def test_no_adivina_cuando_el_texto_no_lo_dice_claro(texto):
    assert periodo_del_texto(texto) is None


def test_si_el_modelo_no_trae_el_periodo_el_codigo_lo_toma_del_texto_y_lo_avisa():
    sin_periodo = copia(JSON_B)
    sin_periodo["periodo"] = None
    resultado = extraer_recibo(TEXTO_B, lambda prompt: como_respuesta(sin_periodo))
    assert resultado.recibo.periodo == Periodo(mes=9, anio=2025)
    assert any("periodo" in aviso and "texto" in aviso for aviso in resultado.avisos)
    assert resultado.veredicto == "validado"


def test_si_el_texto_tampoco_lo_dice_el_periodo_sigue_vacio():
    sin_periodo = copia(JSON_B)
    sin_periodo["periodo"] = None
    texto = TEXTO_B.replace("Mes: Setiembre 2025\n", "")
    assert extraer_recibo(texto, lambda prompt: como_respuesta(sin_periodo)).recibo.periodo is None


def test_un_periodo_del_modelo_que_contradice_al_texto_baja_el_veredicto():
    equivocado = copia(JSON_B)
    equivocado["periodo"] = {"mes": 1, "anio": 2024}
    resultado = extraer_recibo(TEXTO_B, lambda prompt: como_respuesta(equivocado))
    assert resultado.veredicto == "con_discrepancias"
    assert any("periodo" in aviso and "contradice" in aviso for aviso in resultado.avisos)
    assert resultado.recibo.periodo == Periodo(mes=1, anio=2024)  # no se pisa en silencio: se avisa


def test_un_periodo_correcto_no_genera_aviso_extra():
    resultado = extraer_recibo(TEXTO_A, lambda prompt: como_respuesta(copia(JSON_A)))
    assert not any("periodo" in aviso for aviso in resultado.avisos)
