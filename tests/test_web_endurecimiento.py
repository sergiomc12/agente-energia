"""Servidor, serialización y gestor ante clientes lentos o hostiles y salidas raras del modelo."""

import http.client
import json
import socket
import threading
import time

import pytest

from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.flujo import analizar
from agente_energia.agente.mensajes import RespuestaLLM
from agente_energia.agente.registro import Registro
from agente_energia.web.serializacion import paso_a_dict
from agente_energia.web.servidor import crear_servidor
from agente_energia.web.trabajos import ErrorOcupado, GestorDeTrabajos


def gestor_de(texto="Informe listo.") -> GestorDeTrabajos:
    cliente = ClienteGuionado([RespuestaLLM(texto, (), 1, 1, 0.1) for _ in range(8)])
    return GestorDeTrabajos(lambda p, o: analizar(cliente, Registro([]), p, revisor=None, observador=o))


@pytest.fixture
def servir(tmp_path):
    abiertos = []

    def crear(gestor=None, **opciones):
        estaticos = tmp_path / "estatico"
        estaticos.mkdir(exist_ok=True)
        for nombre in ("index.html", "estilos.css", "app.js"):
            (estaticos / nombre).write_text("x", encoding="utf-8")
        httpd = crear_servidor(
            gestor or gestor_de(),
            lambda: {"nombre": "L"},
            {"modelo": "m"},
            carpeta_estatica=estaticos,
            puerto=0,
            **opciones,
        )
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        abiertos.append(httpd)
        return httpd

    yield crear
    for httpd in abiertos:
        httpd.shutdown()
        httpd.server_close()


def cruda(puerto: int, peticion: bytes, espera_s: float = 3.0) -> bytes:
    """Envía bytes tal cual y devuelve lo que el servidor conteste (b'' si cierra sin responder)."""
    with socket.create_connection(("127.0.0.1", puerto), timeout=espera_s) as s:
        s.sendall(peticion)
        trozos = []
        try:
            while True:
                dato = s.recv(65536)
                if not dato:
                    break
                trozos.append(dato)
        except (TimeoutError, OSError):
            pass
        return b"".join(trozos)


def estado_de(respuesta: bytes) -> int:
    return int(respuesta.split(b" ", 2)[1]) if respuesta.startswith(b"HTTP/") else 0


def post(puerto: int, longitud: str, cuerpo: bytes = b"") -> bytes:
    cabecera = f"POST /api/analisis HTTP/1.1\r\nHost: 127.0.0.1:{puerto}\r\nContent-Type: application/json\r\n"
    return cruda(puerto, f"{cabecera}Content-Length: {longitud}\r\n\r\n".encode() + cuerpo)


# --- entradas hostiles ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("longitud", ["-1", "abc", "1e3", "", " 5x", "99999999999999999999"])
def test_un_content_length_invalido_da_400_o_413_sin_colgar_al_servidor(servir, longitud):
    httpd = servir()
    inicio = time.monotonic()
    respuesta = post(httpd.server_address[1], longitud)
    assert estado_de(respuesta) in (400, 413) and time.monotonic() - inicio < 2.5


def test_un_json_con_miles_de_niveles_da_400_en_lugar_de_cerrar_la_conexion(servir):
    httpd = servir()
    cuerpo = b'{"pregunta": ' + b"[" * 4000 + b"]" * 4000 + b"}"
    assert estado_de(post(httpd.server_address[1], str(len(cuerpo)), cuerpo)) == 400


def test_solo_application_json_exacto_como_tipo_de_contenido(servir):
    httpd = servir()
    for tipo, esperado in (("application/json; charset=utf-8", 202), ("application/jsonx", 415), ("text/json", 415)):
        conexion = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
        conexion.request("POST", "/api/analisis", body=b'{"pregunta": "hola"}', headers={"Content-Type": tipo})
        assert conexion.getresponse().status == esperado, tipo
        time.sleep(0.2)  # el gestor atiende un análisis a la vez


# --- clientes lentos y exceso de conexiones ------------------------------------------------------------------------


def test_una_conexion_que_no_termina_su_peticion_se_cierra_por_tiempo(servir):
    httpd = servir(tiempo_de_espera_s=0.5)
    with socket.create_connection(("127.0.0.1", httpd.server_address[1])) as s:
        s.sendall(b"POST /api/analisis HTTP/1.1\r\nHost: x")  # cabecera incompleta
        s.settimeout(3)
        assert s.recv(1024) == b""  # el servidor la cortó en lugar de esperar para siempre


def test_con_el_limite_de_conexiones_lleno_se_responde_503(servir):
    httpd = servir(tiempo_de_espera_s=5, max_conexiones=2)
    ocupadas = [socket.create_connection(("127.0.0.1", httpd.server_address[1])) for _ in range(2)]
    try:
        for s in ocupadas:
            s.sendall(b"GET /api/local HTTP/1.1\r\nHost: x")
        time.sleep(0.3)
        respuesta = cruda(
            httpd.server_address[1],
            f"GET /api/local HTTP/1.1\r\nHost: 127.0.0.1:{httpd.server_address[1]}\r\n\r\n".encode(),
        )
        assert estado_de(respuesta) == 503
    finally:
        for s in ocupadas:
            s.close()


def test_el_servidor_no_comparte_el_puerto_con_otro_socket(servir):
    httpd = servir()
    assert httpd.allow_reuse_address is False


# --- cabeceras en todo lo que responde -------------------------------------------------------------------------------


def test_hasta_los_errores_que_genera_la_biblioteca_llevan_las_cabeceras_de_seguridad(servir):
    httpd = servir()
    respuesta = cruda(httpd.server_address[1], b"HEAD / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n").lower()
    assert b"content-security-policy" in respuesta and b"x-content-type-options: nosniff" in respuesta


def test_la_politica_de_recursos_y_ventanas_cruzadas_esta_activa(servir):
    httpd = servir()
    conexion = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
    conexion.request("GET", "/api/local")
    cabeceras = dict(conexion.getresponse().getheaders())
    assert cabeceras["Cross-Origin-Resource-Policy"] == "same-origin"
    assert cabeceras["Cross-Origin-Opener-Policy"] == "same-origin"


@pytest.mark.parametrize("origen", ["http://evil.example", "https://127.0.0.1.evil.com", "null"])
def test_una_peticion_con_un_origen_ajeno_se_rechaza(servir, origen):
    httpd = servir()
    for metodo, ruta, cuerpo in (("GET", "/api/local", None), ("POST", "/api/analisis", b'{"pregunta": "x"}')):
        conexion = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
        conexion.request(metodo, ruta, body=cuerpo, headers={"Origin": origen, "Content-Type": "application/json"})
        assert conexion.getresponse().status == 403


def test_el_propio_origen_local_si_se_acepta(servir):
    httpd = servir()
    puerto = httpd.server_address[1]
    conexion = http.client.HTTPConnection("127.0.0.1", puerto, timeout=5)
    conexion.request("GET", "/api/local", headers={"Origin": f"http://127.0.0.1:{puerto}"})
    assert conexion.getresponse().status == 200


# --- salidas raras del modelo ---------------------------------------------------------------------------------------


def test_un_sustituto_utf16_suelto_en_el_informe_no_impide_mostrarlo(servir):
    gestor = gestor_de("Informe con \ud800 suelto y 5 kW.")
    httpd = servir(gestor)
    id_ = gestor.iniciar("pregunta con \udfff suelto")
    fin = time.monotonic() + 5
    while time.monotonic() < fin and gestor.consultar(id_)["estado"] == "en_curso":
        time.sleep(0.02)
    conexion = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
    conexion.request("GET", f"/api/analisis/{id_}")
    respuesta = conexion.getresponse()
    cuerpo = json.loads(respuesta.read())  # JSON válido: el navegador puede leerlo
    assert respuesta.status == 200 and cuerpo["estado"] == "listo"


def test_nan_e_infinito_de_una_herramienta_no_llegan_como_json_invalido():
    paso = PasoTraza(1, "h", {}, True, '{"kw": 1.0}', {"kw": float("nan"), "otro": [float("inf")]}, 0.0)
    texto = json.dumps(paso_a_dict(paso), allow_nan=False)
    assert "NaN" not in texto and "Infinity" not in texto


def test_el_panel_muestra_lo_que_vio_el_modelo_y_no_el_contenido_completo():
    visto = '{"kw": 1.0, "_recortado": "x"}'
    paso = PasoTraza(1, "h", {}, True, visto, {"kw": 1.0, "filas": list(range(100000))}, 0.0)
    assert paso_a_dict(paso)["resultado"] == {"kw": 1.0, "_recortado": "x"}


def test_un_nombre_de_herramienta_no_textual_se_muestra_como_texto():
    paso = PasoTraza(1, 5, {}, False, "ERROR: x", None, 0.0)
    assert paso_a_dict(paso)["herramienta"] == "5"


def test_argumentos_y_errores_enormes_se_acortan_en_lo_que_se_envia_a_la_pantalla():
    paso = PasoTraza(1, "h", {"punto": "x" * 3_000_000}, False, "ERROR: " + "y" * 3_000_000, None, 0.0)
    assert len(json.dumps(paso_a_dict(paso))) < 10_000


# --- gestor ----------------------------------------------------------------------------------------------------------


def test_si_el_hilo_no_arranca_el_trabajo_queda_en_error_y_el_cupo_se_libera(monkeypatch):
    gestor = gestor_de()
    original = threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start", lambda self: (_ for _ in ()).throw(RuntimeError("sin hilos")))
    id_ = gestor.iniciar("hola")
    assert gestor.consultar(id_)["estado"] == "error" and "FIX" in gestor.consultar(id_)["error"]
    monkeypatch.setattr(threading.Thread, "start", original)
    assert gestor.iniciar("otra")  # el cupo no quedó ocupado
    assert ErrorOcupado  # (el tipo sigue disponible para quien lo capture)
