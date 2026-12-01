"""Conciliación: manda lo medido, y el cliente recibe la diferencia directa entre lo medido y lo facturado.

Criterio que dio la organización del reto: medidor y factura nunca coinciden al 100 %, el agente toma el consumo del
sistema y al cliente le sirve conocer la diferencia para revisarla con su proveedor."""

import pytest

from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.catalogo import crear_registro
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.verificador import verificar_cifras
from agente_energia.formato import numero_es
from agente_energia.sintetico.generador import ConfigSintetica, generar

PADRE = "S1 General"


@pytest.fixture(scope="module")
def crudo():
    datos, _, _ = generar(ConfigSintetica(sedes=1, dias=100, semilla=11))
    return datos


def _medido(crudo) -> dict[str, float]:
    base = ContextoLocal.desde_crudo(crudo)
    meses = crear_registro(base).ejecutar("energia_mensual", {"punto": PADRE}).contenido["meses"]
    return {m["mes"]: m["kwh"] for m in meses if m["dias_con_datos"] >= 28}


def _conciliar(crudo, factor: float):
    real = _medido(crudo)
    contexto = ContextoLocal.desde_crudo(
        crudo, facturas_kwh={mes: kwh * factor for mes, kwh in real.items()}, puntos_de_entrada=(PADRE,)
    )
    resultado = crear_registro(contexto).ejecutar("conciliar_con_factura", {})
    assert resultado.ok, resultado.error
    return real, resultado


def test_trae_la_diferencia_directa_entre_lo_medido_y_lo_facturado_de_cada_mes(crudo):
    real, resultado = _conciliar(crudo, 1.5)  # la factura cuenta una vez y media lo que mide el sistema
    filas = resultado.contenido["diferencia_medido_vs_facturado_por_mes"]
    assert {f["mes"] for f in filas} == set(real)
    for fila in filas:
        assert fila["medido_kwh"] == pytest.approx(real[fila["mes"]], abs=0.1)
        assert fila["facturado_kwh"] == pytest.approx(real[fila["mes"]] * 1.5, abs=0.1)
        assert fila["diferencia_pct"] == pytest.approx(-33.3, abs=0.1)  # lo medido queda 33,3 % bajo lo facturado


def test_la_diferencia_se_informa_aunque_el_factor_la_explique(crudo):
    # con factor 2 el modelo «con_factor» reproduce la factura: la diferencia cruda sigue siendo lo que se revisa
    _, resultado = _conciliar(crudo, 2.0)
    assert resultado.contenido["estado"] == "con_factor"
    assert all(
        f["diferencia_pct"] == pytest.approx(-50.0, abs=0.1)
        for f in resultado.contenido["diferencia_medido_vs_facturado_por_mes"]
    )


def test_sin_diferencia_las_cifras_coinciden(crudo):
    _, resultado = _conciliar(crudo, 1.0)
    assert all(
        f["diferencia_pct"] == pytest.approx(0.0, abs=0.1)
        for f in resultado.contenido["diferencia_medido_vs_facturado_por_mes"]
    )


def test_la_nota_dice_que_manda_lo_medido_y_que_el_factor_es_una_hipotesis(crudo):
    _, resultado = _conciliar(crudo, 2.0)
    nota = resultado.contenido["nota"].lower()
    assert "manda lo medido" in nota and "hipótesis" in nota and "proveedor" in nota


def test_la_descripcion_de_la_herramienta_no_habla_de_corregir_el_medidor(crudo):
    real = _medido(crudo)
    contexto = ContextoLocal.desde_crudo(
        crudo, facturas_kwh={m: k for m, k in real.items()}, puntos_de_entrada=(PADRE,)
    )
    herramienta = next(
        h for h in crear_registro(contexto).esquemas() if h["function"]["name"] == "conciliar_con_factura"
    )
    descripcion = herramienta["function"]["description"].lower()
    assert "diferencia" in descripcion and "medido" in descripcion
    assert "necesita un factor de escala" not in descripcion


def test_las_cifras_de_la_diferencia_se_pueden_citar_y_se_verifican(crudo):
    _, resultado = _conciliar(crudo, 1.5)
    fila = resultado.contenido["diferencia_medido_vs_facturado_por_mes"][0]
    paso = PasoTraza(1, "conciliar_con_factura", {}, True, resultado.texto, resultado.contenido, 0.0)
    medido, facturado = numero_es(fila["medido_kwh"], 1), numero_es(fila["facturado_kwh"], 1)
    informe = (
        f"En {fila['mes']} el sistema midió {medido} kWh y la factura dice {facturado} kWh, "
        f"una diferencia de {numero_es(fila['diferencia_pct'], 1)} %."
    )
    assert [c.texto for c in verificar_cifras(informe, [paso]).sin_respaldo] == []
