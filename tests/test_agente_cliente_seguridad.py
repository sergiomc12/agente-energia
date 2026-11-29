"""Cliente del modelo ante servidores hostiles o defectuosos: redirecciones, proxies, tamaños y formas raras."""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from agente_energia.agente.cliente import ClienteOpenAI, ErrorModelo
from agente_energia.agente.mensajes import RespuestaLLM

MENSAJES = [{"role": "user", "content": "hola"}]


class Servidor:
    """Servidor HTTP mínimo: responde con lo programado y registra lo que recibe."""

    def __init__(self, estado=200, cuerpo=None, encabezados=None):
        self.visto: list[dict] = []
        cuerpo_bytes = cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo or {}).encode()
        extra = dict(encabezados or {})
        servidor = self

        class Manejador(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                largo = int(self.headers.get("Content-Length", 0))
                self.rfile.read(largo)
                servidor.visto.append(dict(self.headers))
                self.send_response(estado)
                self.send_header("Content-Type", "application/json")
                for nombre, valor in extra.items():
                    self.send_header(nombre, valor)
                self.send_header("Content-Length", str(len(cuerpo_bytes)))
                self.end_headers()
                self.wfile.write(cuerpo_bytes)

            do_GET = do_POST  # noqa: N815

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Manejador)
        self.puerto = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.puerto}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def cerrar(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def servir():
    abiertos = []

    def crear(*args, **kwargs):
        s = Servidor(*args, **kwargs)
        abiertos.append(s)
        return s

    yield crear
    for s in abiertos:
        s.cerrar()


def respuesta_ok(**mensaje):
    return {"choices": [{"message": {"role": "assistant", "content": "ok", **mensaje}}]}


# --- truncado por longitud ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(("motivo", "esperado"), [("length", True), ("stop", False), (None, False)])
def test_una_respuesta_cortada_por_max_tokens_se_marca_truncada(servir, motivo, esperado):
    cuerpo = respuesta_ok()
    cuerpo["choices"][0]["finish_reason"] = motivo
    r = ClienteOpenAI(servir(200, cuerpo).url, "m").completar(MENSAJES)
    assert r.truncado is esperado


def test_la_respuesta_guionada_no_esta_truncada_por_defecto():
    assert RespuestaLLM("x", (), 0, 0, 0.0).truncado is False


# --- lectura interrumpida y formas raras ---------------------------------------------------------------------------


def test_una_conexion_cortada_a_mitad_de_la_lectura_es_un_error_accionable():
    escucha = socket.socket()
    escucha.bind(("127.0.0.1", 0))
    escucha.listen(1)

    def atender():
        conexion, _ = escucha.accept()
        conexion.recv(65536)
        conexion.sendall(b'HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: 5000\r\n\r\n{"cho')
        conexion.close()

    threading.Thread(target=atender, daemon=True).start()
    with pytest.raises(ErrorModelo) as e:
        ClienteOpenAI(f"http://127.0.0.1:{escucha.getsockname()[1]}/v1", "m", timeout_s=3).completar(MENSAJES)
    escucha.close()
    assert "FIX" in str(e.value)


@pytest.mark.parametrize(
    "cuerpo",
    [
        {"choices": [{"message": "solo texto"}]},
        {"choices": ["x"]},
        {"choices": [{"message": {"tool_calls": [{"function": "x"}]}}]},
        {"choices": [{"message": {"tool_calls": "x"}}]},
        {"choices": [{"message": {"content": "ok"}}], "usage": [1, 2]},
        {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": "abc"}},
        {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": "9" * 5000}},
        {"choices": [{"message": {"content": [{"type": "text", "text": "ok"}]}}]},
        {"choices": [{"message": {"content": 5}}]},
        {"choices": [{"message": {"tool_calls": [{"function": {"name": ["a"], "arguments": "{}"}}]}}]},
        [1, 2, 3],
        "texto",
    ],
)
def test_cualquier_forma_de_respuesta_da_una_respuesta_o_un_error_accionable_nunca_otra_excepcion(servir, cuerpo):
    try:
        r = ClienteOpenAI(servir(200, cuerpo).url, "m").completar(MENSAJES)
    except ErrorModelo as error:
        assert "FIX" in str(error)
    else:
        assert isinstance(r, RespuestaLLM) and isinstance(r.texto, str)
        assert all(isinstance(c.nombre, str) for c in r.llamadas)


# --- destino y redirecciones ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url", ["file:///etc/passwd", "ftp://host/v1", "javascript:alert(1)", "", "sin-esquema", "http://"]
)
def test_solo_se_aceptan_urls_http_o_https(url):
    with pytest.raises(ErrorModelo) as e:
        ClienteOpenAI(url, "m")
    assert "FIX" in str(e.value)


@pytest.mark.parametrize("estado", [301, 302, 303, 307, 308])
def test_las_redirecciones_no_se_siguen_y_no_reenvian_la_clave(servir, estado):
    destino = servir(200, respuesta_ok())
    origen = servir(estado, b"", {"Location": f"http://localhost:{destino.puerto}/v1/chat/completions"})
    with pytest.raises(ErrorModelo):
        ClienteOpenAI(origen.url, "m", api_key="secreta").completar(MENSAJES)
    assert destino.visto == []


def test_el_proxy_del_sistema_no_se_usa_para_destinos_locales(servir, monkeypatch):
    proxy = servir(200, respuesta_ok())
    for variable in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.setenv(variable, f"http://127.0.0.1:{proxy.puerto}")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    modelo = servir(200, respuesta_ok(content="directo"))
    r = ClienteOpenAI(modelo.url, "m").completar(MENSAJES)
    assert r.texto == "directo" and proxy.visto == []


# --- tamaño y secretos ---------------------------------------------------------------------------------------------


def test_una_respuesta_mas_grande_que_el_tope_se_rechaza(servir):
    gigante = respuesta_ok(content="x" * 50_000)
    with pytest.raises(ErrorModelo) as e:
        ClienteOpenAI(servir(200, gigante).url, "m", max_bytes_respuesta=10_000).completar(MENSAJES)
    assert "FIX" in str(e.value)


def test_la_clave_que_el_servidor_repite_en_un_error_se_enmascara(servir):
    eco = {"error": {"message": "Invalid Authorization: Bearer secreta-123"}}
    with pytest.raises(ErrorModelo) as e:
        ClienteOpenAI(servir(401, eco).url, "m", api_key="secreta-123").completar(MENSAJES)
    assert "secreta-123" not in str(e.value) and "***" in str(e.value)


def test_las_credenciales_dentro_de_la_url_no_se_muestran_nunca():
    cliente = ClienteOpenAI("http://usuario:clave@127.0.0.1:9/v1", "m", timeout_s=1)
    assert cliente.url_visible == "http://127.0.0.1:9"
    assert "clave" not in repr(cliente)
    with pytest.raises(ErrorModelo) as e:
        cliente.completar(MENSAJES)
    assert "clave" not in str(e.value) and "usuario" not in str(e.value)


# --- configuración -------------------------------------------------------------------------------------------------


def test_el_revisor_puede_tener_su_propio_modelo_por_variables_de_entorno(monkeypatch):
    monkeypatch.setenv("AGENTE_LLM_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("AGENTE_LLM_MODELO", "escritor")
    monkeypatch.setenv("AGENTE_REVISOR_MODELO", "revisor-distinto")
    monkeypatch.delenv("AGENTE_REVISOR_URL", raising=False)
    revisor = ClienteOpenAI.desde_entorno(prefijo="AGENTE_REVISOR")
    assert revisor.modelo == "revisor-distinto"
    assert revisor.url_base == "http://127.0.0.1:1/v1"  # lo que no se define para el revisor se hereda


def test_se_avisa_cuando_el_modelo_no_es_local():
    assert ClienteOpenAI("http://127.0.0.1:1/v1", "m").es_local
    assert ClienteOpenAI("http://localhost:1/v1", "m").es_local
    assert not ClienteOpenAI("https://api.ejemplo.com/v1", "m").es_local
