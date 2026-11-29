"""Endurecimiento del registro y del bucle ante lo que la revisión independiente encontró."""

import json

import pytest

from agente_energia.agente.bucle import ejecutar_agente
from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
from agente_energia.agente.prompts import PEDIDO_RESPONDER_YA
from agente_energia.agente.registro import Herramienta, Registro


def herramienta(funcion=lambda **kw: {"ok": True, **kw}, **propiedades) -> Herramienta:
    esquema = {"type": "object", "properties": propiedades or {"punto": {"type": "string"}}}
    return Herramienta("f", "x", esquema, funcion)


def texto(t: str) -> RespuestaLLM:
    return RespuestaLLM(t, (), 1, 1, 0.1)


def llamar(*llamadas: tuple[str, dict | None]) -> RespuestaLLM:
    return RespuestaLLM("", tuple(LlamadaHerramienta(f"c{i}", n, a) for i, (n, a) in enumerate(llamadas)), 1, 1, 0.1)


# --- recorte estructural: el modelo y el verificador ven siempre un JSON válido ------------------------------------


def test_un_resultado_grande_se_recorta_por_estructura_y_sigue_siendo_json():
    grande = herramienta(lambda: {"nota": "n", "filas": [{"kwh": 36548.5 + i} for i in range(3000)]})
    r = Registro([Herramienta("g", "x", {"type": "object", "properties": {}}, grande.funcion)], max_chars_resultado=800)
    resultado = r.ejecutar("g", {})
    visto = json.loads(resultado.texto)  # nunca corta a mitad de un número ni deja el JSON roto
    assert visto["_recortado"] and visto["nota"] == "n"
    assert 0 < len(visto["filas"]) < 3000 and visto["filas"][0] == {"kwh": 36548.5}
    assert len(resultado.texto) <= 800
    assert resultado.contenido["filas"][2999] == {"kwh": 36548.5 + 2999}  # el contenido completo se conserva


def test_un_dict_gigante_de_escalares_tambien_se_recorta():
    r = Registro(
        [Herramienta("g", "x", {"type": "object", "properties": {}}, lambda: {f"k{i}": i for i in range(2000)})],
        max_chars_resultado=500,
    )
    texto_visto = r.ejecutar("g", {}).texto
    assert len(texto_visto) <= 500 and json.loads(texto_visto)["_recortado"]


def test_una_cadena_enorme_se_acorta_cuando_no_queda_nada_mas_que_recortar():
    r = Registro(
        [Herramienta("g", "x", {"type": "object", "properties": {}}, lambda: {"nota": "x" * 100_000})],
        max_chars_resultado=500,
    )
    texto_visto = r.ejecutar("g", {}).texto
    assert len(texto_visto) <= 500 and json.loads(texto_visto)["_recortado"]


def test_un_resultado_que_cabe_no_se_marca_como_recortado():
    r = Registro([herramienta()], max_chars_resultado=500)
    assert "_recortado" not in json.loads(r.ejecutar("f", {"punto": "a"}).texto)


# --- argumentos ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("vacio", [None, ""])
def test_un_opcional_vacio_se_trata_como_ausente(vacio):
    r = Registro([herramienta(lambda punto="TODOS": {"punto": punto})])
    resultado = r.ejecutar("f", {"punto": vacio})
    assert resultado.ok and resultado.contenido == {"punto": "TODOS"}


def test_un_requerido_vacio_sigue_faltando():
    esquema = {"type": "object", "properties": {"punto": {"type": "string"}}, "required": ["punto"]}
    r = Registro([Herramienta("f", "x", esquema, lambda punto: {"punto": punto})])
    assert not r.ejecutar("f", {"punto": None}).ok and not r.ejecutar("f", {"punto": ""}).ok


@pytest.mark.parametrize("nombre", [["a"], {"a": 1}, 5, None, 1.5])
def test_un_nombre_de_herramienta_no_textual_es_un_error_accionable_no_una_excepcion(nombre):
    resultado = Registro([herramienta()]).ejecutar(nombre, {})
    assert not resultado.ok and resultado.invalida and "FIX" in resultado.error


def test_un_argumento_gigante_no_se_repite_entero_en_el_error():
    r = Registro([herramienta(n={"type": "integer"})])
    resultado = r.ejecutar("f", {"n": "x" * 1_000_000})
    assert not resultado.ok and len(resultado.error) < 1000


@pytest.mark.parametrize("valor", [float("nan"), float("inf"), float("-inf")])
def test_nan_e_infinito_no_son_numeros_validos(valor):
    r = Registro([herramienta(n={"type": "number"})])
    assert not r.ejecutar("f", {"n": valor}).ok


def test_una_llamada_invalida_se_marca_invalida_y_una_que_falla_dentro_no():
    def falla(**kw):
        raise RuntimeError("x")

    r = Registro([herramienta(falla)])
    assert r.ejecutar("f", {"otro": 1}).invalida
    assert r.ejecutar("noexiste", {}).invalida
    assert r.ejecutar("f", None, argumentos_crudos="{a:").invalida
    fallida = r.ejecutar("f", {})
    assert not fallida.ok and not fallida.invalida


# --- bucle ----------------------------------------------------------------------------------------------------------


def test_las_llamadas_invalidas_no_gastan_el_presupuesto():
    ejecutadas = []
    r = Registro([herramienta(lambda punto="t": ejecutadas.append(punto) or {"punto": punto})])
    cliente = ClienteGuionado(
        [llamar(("f", {"otro": 1}), ("f", {"punto": 5})), llamar(("f", {"punto": "ok"})), texto("fin")]
    )
    resultado = ejecutar_agente(cliente, r, "q", max_llamadas=1)
    assert ejecutadas == ["ok"]
    assert [p.ok for p in resultado.traza] == [False, False, True]


def test_una_respuesta_con_miles_de_llamadas_no_infla_la_traza_pero_responde_a_todas():
    r = Registro([herramienta()])
    muchas = llamar(*[("f", {"punto": f"p{i}"}) for i in range(500)])
    cliente = ClienteGuionado([muchas, texto("fin")])
    resultado = ejecutar_agente(cliente, r, "q", max_llamadas=1000)
    respuestas = [m for m in resultado.mensajes if m["role"] == "tool"]
    assert len(respuestas) == 500  # el protocolo exige una respuesta por llamada
    assert len(resultado.traza) <= 20
    assert any("demasiadas" in p.texto.lower() for p in resultado.traza)


def test_al_continuar_se_quita_el_aviso_de_presupuesto_agotado_de_la_ronda_anterior():
    r = Registro([herramienta()])
    cliente = ClienteGuionado([llamar(("f", {"punto": "a"})), texto("primera"), texto("corregida")])
    primera = ejecutar_agente(cliente, r, "q", max_llamadas=1)
    assert any(m.get("content") == PEDIDO_RESPONDER_YA for m in primera.mensajes)
    continuada = ejecutar_agente(cliente, r, mensajes=[*primera.mensajes, {"role": "user", "content": "corrige"}])
    enviados = cliente.pedidos[-1][0]
    assert all(m.get("content") != PEDIDO_RESPONDER_YA for m in enviados)
    assert continuada.texto == "corregida"
