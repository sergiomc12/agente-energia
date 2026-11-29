"""Bucle del agente: herramientas, presupuestos, llamadas repetidas, errores devueltos al modelo y traza."""

import json

from agente_energia.agente.bucle import ejecutar_agente
from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
from agente_energia.agente.registro import Herramienta, Registro


def texto(t: str, tokens=(10, 5)) -> RespuestaLLM:
    return RespuestaLLM(t, (), tokens[0], tokens[1], 0.5)


def llamar(*llamadas: tuple[str, str, dict | None], tokens=(10, 5)) -> RespuestaLLM:
    return RespuestaLLM("", tuple(LlamadaHerramienta(i, n, a) for i, n, a in llamadas), tokens[0], tokens[1], 0.5)


class Contador:
    def __init__(self):
        self.veces = 0

    def energia(self, mes: str) -> dict:
        self.veces += 1
        return {"kwh": 1234.5, "mes": mes}


def registro_con(contador: Contador) -> Registro:
    esquema = {"type": "object", "properties": {"mes": {"type": "string"}}, "required": ["mes"]}
    return Registro([Herramienta("energia", "Energía del mes.", esquema, contador.energia)])


def test_respuesta_directa_sin_herramientas():
    cliente = ClienteGuionado([texto("No necesito datos.")])
    r = ejecutar_agente(cliente, registro_con(Contador()), "hola")
    assert r.texto == "No necesito datos."
    assert r.traza == () and r.terminado_por == "respuesta" and r.rondas == 1


def test_una_herramienta_y_luego_la_respuesta():
    c = Contador()
    cliente = ClienteGuionado([llamar(("c1", "energia", {"mes": "2026-04"})), texto("Fueron 1234,5 kWh.")])
    r = ejecutar_agente(cliente, registro_con(c), "¿energía de abril?")
    assert r.texto == "Fueron 1234,5 kWh."
    assert c.veces == 1
    (paso,) = r.traza
    assert paso.herramienta == "energia" and paso.ok and paso.argumentos == {"mes": "2026-04"}
    assert json.loads(paso.texto)["kwh"] == 1234.5
    assert paso.contenido == {"kwh": 1234.5, "mes": "2026-04"}


def test_los_mensajes_siguen_el_orden_del_protocolo():
    cliente = ClienteGuionado([llamar(("c1", "energia", {"mes": "2026-04"})), texto("ok")])
    r = ejecutar_agente(cliente, registro_con(Contador()), "¿energía?", sistema="SISTEMA")
    roles = [m["role"] for m in r.mensajes]
    assert roles == ["system", "user", "assistant", "tool", "assistant"]
    assert r.mensajes[0]["content"] == "SISTEMA"
    assert r.mensajes[2]["tool_calls"][0]["id"] == "c1"
    assert r.mensajes[3]["tool_call_id"] == "c1"


def test_la_segunda_ronda_ve_el_resultado_de_la_herramienta():
    cliente = ClienteGuionado([llamar(("c1", "energia", {"mes": "2026-04"})), texto("ok")])
    ejecutar_agente(cliente, registro_con(Contador()), "q")
    mensajes_segunda_ronda = cliente.pedidos[1][0]
    assert mensajes_segunda_ronda[-1]["role"] == "tool"
    assert "1234.5" in mensajes_segunda_ronda[-1]["content"]


def test_el_modelo_recibe_los_esquemas_de_las_herramientas():
    cliente = ClienteGuionado([texto("ok")])
    ejecutar_agente(cliente, registro_con(Contador()), "q")
    herramientas = cliente.pedidos[0][1]
    assert herramientas[0]["function"]["name"] == "energia"


def test_varias_llamadas_en_una_ronda_se_ejecutan_todas():
    c = Contador()
    cliente = ClienteGuionado(
        [llamar(("a", "energia", {"mes": "2026-04"}), ("b", "energia", {"mes": "2026-05"})), texto("ok")]
    )
    r = ejecutar_agente(cliente, registro_con(c), "q")
    assert c.veces == 2 and len(r.traza) == 2
    assert [m["tool_call_id"] for m in r.mensajes if m["role"] == "tool"] == ["a", "b"]


def test_una_llamada_invalida_vuelve_al_modelo_como_error_y_el_agente_se_corrige():
    c = Contador()
    cliente = ClienteGuionado(
        [llamar(("c1", "energia", {"mess": "x"})), llamar(("c2", "energia", {"mes": "2026-04"})), texto("ok")]
    )
    r = ejecutar_agente(cliente, registro_con(c), "q")
    assert [p.ok for p in r.traza] == [False, True]
    assert r.traza[0].texto.startswith("ERROR")
    assert c.veces == 1 and r.texto == "ok"


def test_json_roto_en_los_argumentos_vuelve_como_error():
    respuesta = RespuestaLLM("", (LlamadaHerramienta("c1", "energia", None, "{mes:"),), 1, 1, 0.0)
    cliente = ClienteGuionado([respuesta, texto("ok")])
    r = ejecutar_agente(cliente, registro_con(Contador()), "q")
    assert not r.traza[0].ok and "JSON" in r.traza[0].texto


def test_llamada_repetida_no_se_ejecuta_de_nuevo():
    c = Contador()
    mismo = ("energia", {"mes": "2026-04"})
    cliente = ClienteGuionado([llamar(("a", *mismo)), llamar(("b", *mismo)), texto("ok")])
    r = ejecutar_agente(cliente, registro_con(c), "q")
    assert c.veces == 1
    assert r.traza[1].repetida and not r.traza[1].ok
    assert "repetid" in r.traza[1].texto.lower()


def test_el_orden_de_las_claves_no_evita_el_descarte_de_repetidas():
    c = Contador()
    esquema = {"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "string"}}}
    registro = Registro([Herramienta("f", "x", esquema, lambda **kw: c.energia("m"))])
    cliente = ClienteGuionado(
        [llamar(("1", "f", {"a": "x", "b": "y"})), llamar(("2", "f", {"b": "y", "a": "x"})), texto("ok")]
    )
    ejecutar_agente(cliente, registro, "q")
    assert c.veces == 1


def test_presupuesto_de_llamadas_rechaza_el_exceso_y_obliga_a_responder_sin_herramientas():
    c = Contador()
    cliente = ClienteGuionado(
        [
            llamar(("a", "energia", {"mes": "2026-04"}), ("b", "energia", {"mes": "2026-05"})),
            llamar(("c", "energia", {"mes": "2026-06"})),
            texto("Con lo que tengo: ..."),
        ]
    )
    r = ejecutar_agente(cliente, registro_con(c), "q", max_llamadas=2)
    assert c.veces == 2
    assert not r.traza[2].ok and "presupuesto" in r.traza[2].texto.lower()
    assert cliente.pedidos[-1][1] is None  # la última ronda no ofrece herramientas
    assert r.terminado_por == "respuesta"


def test_presupuesto_de_rondas_fuerza_una_respuesta_final():
    c = Contador()
    rondas = [llamar((f"c{i}", "energia", {"mes": f"2026-0{i}"})) for i in range(1, 4)]  # 3 rondas = max_rondas
    cliente = ClienteGuionado(rondas + [texto("Resumen parcial.")])
    r = ejecutar_agente(cliente, registro_con(c), "q", max_rondas=3)
    assert r.texto == "Resumen parcial."
    assert r.terminado_por == "presupuesto_rondas"
    assert cliente.pedidos[-1][1] is None


def test_una_respuesta_vacia_se_pide_de_nuevo_una_vez():
    cliente = ClienteGuionado([texto(""), texto("Ahora sí.")])
    r = ejecutar_agente(cliente, registro_con(Contador()), "q")
    assert r.texto == "Ahora sí."
    assert cliente.pedidos[1][0][-1]["role"] == "user"


def test_dos_respuestas_vacias_terminan_sin_texto_en_lugar_de_ciclar():
    cliente = ClienteGuionado([texto(""), texto("")])
    r = ejecutar_agente(cliente, registro_con(Contador()), "q")
    assert r.texto == "" and r.terminado_por == "respuesta"


def test_tokens_y_tiempos_se_acumulan():
    cliente = ClienteGuionado(
        [llamar(("a", "energia", {"mes": "2026-04"}), tokens=(100, 20)), texto("ok", tokens=(150, 30))]
    )
    r = ejecutar_agente(cliente, registro_con(Contador()), "q")
    assert (r.tokens_entrada, r.tokens_salida) == (250, 50)
    assert r.segundos_modelo == 1.0
    assert r.segundos >= 0


def test_se_puede_continuar_una_conversacion():
    cliente = ClienteGuionado([texto("primera"), texto("corregida")])
    r1 = ejecutar_agente(cliente, registro_con(Contador()), "q")
    r2 = ejecutar_agente(
        cliente, registro_con(Contador()), mensajes=[*r1.mensajes, {"role": "user", "content": "corrige"}]
    )
    assert r2.texto == "corregida"
    assert [m["role"] for m in r2.mensajes] == ["system", "user", "assistant", "user", "assistant"]


def test_los_mensajes_de_entrada_no_se_modifican():
    previos = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    copia = [dict(m) for m in previos]
    ejecutar_agente(ClienteGuionado([texto("ok")]), registro_con(Contador()), mensajes=previos)
    assert previos == copia


def test_sin_pregunta_ni_mensajes_es_un_error_accionable():
    import pytest

    from agente_energia.errores import ErrorDatos

    with pytest.raises(ErrorDatos):
        ejecutar_agente(ClienteGuionado([]), registro_con(Contador()))


def test_el_observador_recibe_cada_paso_en_cuanto_ocurre():
    eventos = []
    cliente = ClienteGuionado([llamar(("a", "energia", {"mes": "2026-04"})), texto("ok")])
    ejecutar_agente(cliente, registro_con(Contador()), "q", observador=lambda tipo, dato: eventos.append((tipo, dato)))
    assert [e[0] for e in eventos] == ["paso"]
    assert eventos[0][1].herramienta == "energia" and eventos[0][1].ok


def test_un_observador_que_falla_no_tumba_el_agente():
    def malo(tipo, dato):
        raise RuntimeError("la interfaz se cayó")

    cliente = ClienteGuionado([llamar(("a", "energia", {"mes": "2026-04"})), texto("ok")])
    r = ejecutar_agente(cliente, registro_con(Contador()), "q", observador=malo)
    assert r.texto == "ok"
