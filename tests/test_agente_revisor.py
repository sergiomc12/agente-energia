"""Revisor independiente: contexto limpio, rúbrica 0 a 2, reintento ante JSON inválido y compuerta de cifras."""

import json

from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.mensajes import RespuestaLLM
from agente_energia.agente.prompts import PROMPT_SISTEMA
from agente_energia.agente.revisor import CRITERIOS, revisar
from agente_energia.agente.verificador import verificar_cifras

INFORME = "Ahorra S/ 1090 al mes si se ajusta el banco de condensadores."


def traza() -> list[PasoTraza]:
    contenido = {"soles_mes": 1090.0}
    return [PasoTraza(1, "ahorro", {"mes": "2026-04"}, True, json.dumps(contenido), contenido, 0.1)]


def respuesta(texto: str, tokens=(100, 20)) -> RespuestaLLM:
    return RespuestaLLM(texto, (), tokens[0], tokens[1], 0.2)


def evaluacion(puntaje=2, **cambios) -> str:
    datos = {c: puntaje for c in CRITERIOS} | {"observaciones": ["Todo bien."]} | cambios
    return json.dumps(datos)


def revisar_con(*respuestas: RespuestaLLM, informe=INFORME, pasos=None, **kwargs):
    pasos = traza() if pasos is None else pasos
    cliente = ClienteGuionado(list(respuestas))
    verificacion = verificar_cifras(informe, pasos)
    return revisar(cliente, informe, pasos, "¿Qué hago?", verificacion, **kwargs), cliente


def test_evaluacion_buena_se_aprueba():
    v, _ = revisar_con(respuesta(evaluacion(2)))
    assert v.valido and v.aprobado
    assert v.puntajes == {c: 2 for c in CRITERIOS}
    assert v.observaciones == ("Todo bien.",)


def test_el_json_puede_venir_con_texto_o_cercos_de_codigo():
    v, _ = revisar_con(respuesta("Claro:\n```json\n" + evaluacion(2) + "\n```\nListo."))
    assert v.valido and v.aprobado


def test_un_criterio_en_cero_rechaza_aunque_el_total_sea_alto():
    v, _ = revisar_con(respuesta(evaluacion(2, causa_plausible=0)))
    assert v.valido and not v.aprobado
    assert "causa_plausible" in v.motivo


def test_total_insuficiente_rechaza():
    v, _ = revisar_con(respuesta(evaluacion(1)), minimo_total=7)  # 5 puntos de 10
    assert not v.aprobado and "5" in v.motivo


def test_total_justo_en_el_minimo_aprueba():
    datos = json.loads(evaluacion(1)) | {"cifras_trazables": 2, "claridad_para_gerente": 2}
    v, _ = revisar_con(respuesta(json.dumps(datos)), minimo_total=7)
    assert v.aprobado


def test_cifras_sin_respaldo_rechazan_aunque_el_revisor_apruebe():
    v, _ = revisar_con(respuesta(evaluacion(2)), informe="Ahorra S/ 9999 al mes.")
    assert v.valido and not v.aprobado
    assert "S/ 9999" in v.motivo


def test_json_invalido_se_reintenta_con_el_error():
    v, c = revisar_con(respuesta("no sé"), respuesta(evaluacion(2)))
    assert v.valido and v.aprobado and v.intentos == 2
    assert "ERROR" in c.pedidos[1][0][-1]["content"]


def test_puntaje_fuera_de_rango_cuenta_como_invalido():
    v, _ = revisar_con(respuesta(evaluacion(3)), respuesta(evaluacion(2)))
    assert v.intentos == 2 and v.aprobado


def test_puntaje_que_no_es_entero_cuenta_como_invalido():
    v, _ = revisar_con(respuesta(evaluacion("2")), respuesta(evaluacion(2)))
    assert v.intentos == 2


def test_criterio_faltante_cuenta_como_invalido():
    datos = json.loads(evaluacion(2))
    del datos["claridad_para_gerente"]
    v, _ = revisar_con(respuesta(json.dumps(datos)), respuesta(evaluacion(2)))
    assert v.intentos == 2 and v.valido


def test_dos_respuestas_invalidas_dejan_el_veredicto_sin_validar_y_sin_aprobar():
    v, _ = revisar_con(respuesta("a"), respuesta("b"))
    assert not v.valido and not v.aprobado and v.puntajes == {}
    assert "válida" in v.motivo


def test_un_error_del_modelo_no_tumba_la_revision():
    cliente = ClienteGuionado([])  # sin respuestas: lanza ErrorModelo
    v = revisar(cliente, INFORME, traza(), "q", verificar_cifras(INFORME, traza()))
    assert not v.valido and not v.aprobado and "no disponible" in v.motivo.lower()


def test_el_contexto_del_revisor_esta_limpio():
    _, c = revisar_con(respuesta(evaluacion(2)))
    mensajes, herramientas = c.pedidos[0]
    assert [m["role"] for m in mensajes] == ["system", "user"]
    assert herramientas is None
    assert PROMPT_SISTEMA not in mensajes[0]["content"]


def test_el_pedido_incluye_informe_evidencia_y_pregunta():
    _, c = revisar_con(respuesta(evaluacion(2)))
    usuario = c.pedidos[0][0][1]["content"]
    assert INFORME in usuario
    assert "ahorro" in usuario and "1090" in usuario
    assert "¿Qué hago?" in usuario


def test_el_pedido_lista_las_cifras_sin_respaldo():
    _, c = revisar_con(respuesta(evaluacion(2)), informe="Ahorra S/ 9999 al mes.")
    assert "S/ 9999" in c.pedidos[0][0][1]["content"]


def test_la_evidencia_larga_se_trunca_en_el_pedido():
    contenido = {"filas": list(range(5000))}
    largo = [PasoTraza(1, "perfil", {}, True, json.dumps(contenido), contenido, 0.1)]
    _, c = revisar_con(respuesta(evaluacion(2)), pasos=largo, informe="Sin cifras.")
    pedido = c.pedidos[0][0][1]["content"]
    assert "[recortado]" in pedido and len(pedido) < 12000  # tope por paso = lo que ve el agente


def test_los_pasos_fallidos_se_listan_como_fallidos():
    pasos = [*traza(), PasoTraza(2, "reactiva", {}, False, "ERROR: x", None, 0.1)]
    _, c = revisar_con(respuesta(evaluacion(2)), pasos=pasos)
    usuario = c.pedidos[0][0][1]["content"]
    assert "reactiva" in usuario and "FALLÓ" in usuario


def test_los_tokens_se_acumulan_entre_intentos():
    v, _ = revisar_con(respuesta("a", (100, 10)), respuesta(evaluacion(2), (200, 30)))
    assert (v.tokens_entrada, v.tokens_salida) == (300, 40)


def test_las_observaciones_se_limitan_y_se_ignoran_si_no_son_texto():
    obs = [f"obs {i}" for i in range(10)] + [3, None]
    v, _ = revisar_con(respuesta(evaluacion(2, observaciones=obs)))
    assert len(v.observaciones) == 5 and all(isinstance(o, str) for o in v.observaciones)


def test_un_hallazgo_grave_omitido_rechaza_aunque_el_revisor_apruebe():
    hallazgo = {"tipo": "lectura_imposible", "punto": "S1 Alumbrado 1", "severidad": "alta"}
    contenido = {"hallazgos": [hallazgo]}
    pasos = [PasoTraza(1, "calidad", {}, True, json.dumps(contenido), contenido, 0.1)]
    v, c = revisar_con(respuesta(evaluacion(2)), informe="Todo bien.", pasos=pasos)
    assert not v.aprobado and "S1 Alumbrado 1" in v.motivo
    assert "S1 Alumbrado 1" in c.pedidos[0][0][1]["content"]
