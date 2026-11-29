"""Cliente del modelo: formato OpenAI de ida y vuelta, errores accionables y cliente guionado para pruebas."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from agente_energia.agente.cliente import ClienteGuionado, ClienteOpenAI, ErrorModelo
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM, mensaje_asistente


class _Servidor:
    """Servidor HTTP mínimo que imita /chat/completions y guarda lo que recibe."""

    def __init__(self, estado: int, cuerpo: bytes | dict, retardo_s: float = 0.0):
        self.recibido: list[dict] = []
        self.encabezados: list[dict] = []
        servidor = self
        payload = cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo).encode()

        class Manejador(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                largo = int(self.headers.get("Content-Length", 0))
                servidor.recibido.append(json.loads(self.rfile.read(largo)))
                servidor.encabezados.append(dict(self.headers))
                if retardo_s:
                    threading.Event().wait(retardo_s)
                self.send_response(estado)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):  # silencio
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Manejador)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        self.hilo = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.hilo.start()

    def cerrar(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def servir():
    abiertos = []

    def _crear(*args, **kwargs):
        s = _Servidor(*args, **kwargs)
        abiertos.append(s)
        return s

    yield _crear
    for s in abiertos:
        s.cerrar()


def _respuesta_texto(texto="hola"):
    return {
        "choices": [{"message": {"role": "assistant", "content": texto}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 3},
    }


def test_respuesta_de_texto_se_lee_con_tokens(servir):
    s = servir(200, _respuesta_texto("listo"))
    r = ClienteOpenAI(s.url, "modelo-x").completar([{"role": "user", "content": "hola"}])
    assert r.texto == "listo"
    assert r.llamadas == ()
    assert (r.tokens_entrada, r.tokens_salida) == (11, 3)
    assert r.segundos >= 0


def test_la_peticion_lleva_modelo_mensajes_herramientas_y_temperatura(servir):
    s = servir(200, _respuesta_texto())
    herramientas = [{"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}}]
    ClienteOpenAI(s.url, "modelo-x", temperatura=0.0, max_tokens=77).completar(
        [{"role": "user", "content": "hola"}], herramientas
    )
    pedido = s.recibido[0]
    assert pedido["model"] == "modelo-x"
    assert pedido["messages"] == [{"role": "user", "content": "hola"}]
    assert pedido["tools"] == herramientas
    assert pedido["temperature"] == 0.0
    assert pedido["max_tokens"] == 77


def test_sin_herramientas_no_se_envia_el_campo_tools(servir):
    s = servir(200, _respuesta_texto())
    ClienteOpenAI(s.url, "m").completar([{"role": "user", "content": "hola"}])
    assert "tools" not in s.recibido[0]


def test_llamadas_a_herramientas_con_argumentos_en_texto_json(servir):
    cuerpo = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "energia", "arguments": '{"mes": "2026-04"}'},
                        }
                    ],
                }
            }
        ],
        "usage": {"prompt_tokens": 5, "completion_tokens": 9},
    }
    s = servir(200, cuerpo)
    r = ClienteOpenAI(s.url, "m").completar([{"role": "user", "content": "q"}], [])
    assert r.texto == ""
    assert r.llamadas == (LlamadaHerramienta("c1", "energia", {"mes": "2026-04"}),)


def test_argumentos_ya_como_objeto_tambien_se_aceptan(servir):
    cuerpo = {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [{"id": "c1", "function": {"name": "energia", "arguments": {"mes": "2026-04"}}}],
                }
            }
        ]
    }
    s = servir(200, cuerpo)
    r = ClienteOpenAI(s.url, "m").completar([{"role": "user", "content": "q"}], [])
    assert r.llamadas[0].argumentos == {"mes": "2026-04"}


def test_argumentos_con_json_roto_no_tumban_y_quedan_marcados(servir):
    cuerpo = {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [{"id": "c1", "function": {"name": "energia", "arguments": "{mes:"}}],
                }
            }
        ]
    }
    s = servir(200, cuerpo)
    r = ClienteOpenAI(s.url, "m").completar([{"role": "user", "content": "q"}], [])
    assert r.llamadas[0].argumentos is None
    assert r.llamadas[0].argumentos_crudos == "{mes:"


def test_id_ausente_se_reemplaza_por_uno_unico(servir):
    cuerpo = {
        "choices": [
            {
                "message": {
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": "a", "arguments": "{}"}},
                        {"function": {"name": "b", "arguments": "{}"}},
                    ],
                }
            }
        ]
    }
    s = servir(200, cuerpo)
    r = ClienteOpenAI(s.url, "m").completar([{"role": "user", "content": "q"}], [])
    assert len({c.id for c in r.llamadas}) == 2


def test_la_clave_de_api_va_en_el_encabezado_de_autorizacion(servir):
    s = servir(200, _respuesta_texto())
    ClienteOpenAI(s.url, "m", api_key="secreta").completar([{"role": "user", "content": "q"}])
    assert s.encabezados[0]["Authorization"] == "Bearer secreta"


def test_sin_clave_no_hay_encabezado_de_autorizacion(servir):
    s = servir(200, _respuesta_texto())
    ClienteOpenAI(s.url, "m").completar([{"role": "user", "content": "q"}])
    assert "Authorization" not in s.encabezados[0]


def test_error_http_es_accionable_y_no_filtra_la_clave(servir):
    s = servir(401, {"error": {"message": "clave inválida"}})
    with pytest.raises(ErrorModelo) as e:
        ClienteOpenAI(s.url, "m", api_key="secreta").completar([{"role": "user", "content": "q"}])
    mensaje = str(e.value)
    assert "ERROR" in mensaje and "WHY" in mensaje and "FIX" in mensaje
    assert "401" in mensaje
    assert "secreta" not in mensaje


def test_servidor_apagado_da_error_accionable():
    with pytest.raises(ErrorModelo) as e:
        ClienteOpenAI("http://127.0.0.1:9/v1", "m", timeout_s=2).completar([{"role": "user", "content": "q"}])
    assert "FIX" in str(e.value)


def test_respuesta_que_no_es_json_da_error_accionable(servir):
    s = servir(200, b"<html>no soy json</html>")
    with pytest.raises(ErrorModelo) as e:
        ClienteOpenAI(s.url, "m").completar([{"role": "user", "content": "q"}])
    assert "JSON" in str(e.value)


def test_respuesta_sin_choices_da_error_accionable(servir):
    s = servir(200, {"choices": []})
    with pytest.raises(ErrorModelo):
        ClienteOpenAI(s.url, "m").completar([{"role": "user", "content": "q"}])


def test_tiempo_de_espera_agotado_da_error_accionable(servir):
    s = servir(200, _respuesta_texto(), retardo_s=1.5)
    with pytest.raises(ErrorModelo) as e:
        ClienteOpenAI(s.url, "m", timeout_s=0.3).completar([{"role": "user", "content": "q"}])
    assert "tiempo" in str(e.value).lower()


def test_desde_entorno_lee_las_variables(monkeypatch):
    monkeypatch.setenv("AGENTE_LLM_URL", "http://ejemplo:1/v1/")
    monkeypatch.setenv("AGENTE_LLM_MODELO", "mi-modelo")
    monkeypatch.setenv("AGENTE_LLM_API_KEY", "k")
    c = ClienteOpenAI.desde_entorno()
    assert c.url_base == "http://ejemplo:1/v1"
    assert c.modelo == "mi-modelo"


def test_desde_entorno_usa_el_modelo_local_por_defecto(monkeypatch):
    for v in ("AGENTE_LLM_URL", "AGENTE_LLM_MODELO", "AGENTE_LLM_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    c = ClienteOpenAI.desde_entorno()
    assert c.url_base.startswith("http://127.0.0.1")


def test_repr_no_expone_la_clave():
    assert "secreta" not in repr(ClienteOpenAI("http://x/v1", "m", api_key="secreta"))


def test_mensaje_asistente_reconstruye_las_llamadas_en_formato_openai():
    r = RespuestaLLM("", (LlamadaHerramienta("c1", "energia", {"mes": "2026-04"}),), 1, 1, 0.0)
    m = mensaje_asistente(r)
    assert m["role"] == "assistant"
    assert m["content"] is None
    llamada = m["tool_calls"][0]
    assert llamada["id"] == "c1" and llamada["type"] == "function"
    assert json.loads(llamada["function"]["arguments"]) == {"mes": "2026-04"}


def test_mensaje_asistente_de_solo_texto():
    assert mensaje_asistente(RespuestaLLM("hola", (), 1, 1, 0.0)) == {"role": "assistant", "content": "hola"}


def test_mensaje_asistente_conserva_argumentos_rotos_tal_cual():
    r = RespuestaLLM("", (LlamadaHerramienta("c1", "f", None, "{mes:"),), 1, 1, 0.0)
    assert mensaje_asistente(r)["tool_calls"][0]["function"]["arguments"] == "{mes:"


def test_cliente_guionado_entrega_las_respuestas_en_orden_y_registra_lo_recibido():
    a, b = RespuestaLLM("uno", (), 1, 1, 0.0), RespuestaLLM("dos", (), 1, 1, 0.0)
    c = ClienteGuionado([a, b])
    assert c.completar([{"role": "user", "content": "x"}]) is a
    assert c.completar([{"role": "user", "content": "y"}], [{"herramienta": 1}]) is b
    assert len(c.pedidos) == 2
    assert c.pedidos[1][1] == [{"herramienta": 1}]


def test_cliente_guionado_agotado_da_error_accionable():
    c = ClienteGuionado([])
    with pytest.raises(ErrorModelo) as e:
        c.completar([{"role": "user", "content": "x"}])
    assert "FIX" in str(e.value)


def test_cliente_guionado_acepta_funciones_que_miran_los_mensajes():
    c = ClienteGuionado([lambda mensajes, herramientas: RespuestaLLM(str(len(mensajes)), (), 0, 0, 0.0)])
    assert c.completar([{"role": "user", "content": "x"}]).texto == "1"
