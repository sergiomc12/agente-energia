"""Servidor HTTP de la interfaz: rutas, validación de entradas, límites y cabeceras de seguridad."""

import http.client
import json
import threading
import time

import pytest

from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.flujo import analizar
from agente_energia.agente.mensajes import RespuestaLLM
from agente_energia.agente.registro import Registro
from agente_energia.web.servidor import crear_servidor
from agente_energia.web.trabajos import GestorDeTrabajos


class Cliente:
    def __init__(self, puerto: int):
        self.puerto = puerto

    def pedir(self, metodo, ruta, cuerpo=None, encabezados=None, host=None):
        conexion = http.client.HTTPConnection("127.0.0.1", self.puerto, timeout=5)
        cabeceras = dict(encabezados or {})
        if host is not None:
            cabeceras["Host"] = host
        datos = cuerpo if isinstance(cuerpo, bytes) else (json.dumps(cuerpo).encode() if cuerpo is not None else None)
        if datos is not None and "Content-Type" not in cabeceras:
            cabeceras["Content-Type"] = "application/json"
        conexion.request(metodo, ruta, body=datos, headers=cabeceras)
        respuesta = conexion.getresponse()
        crudo = respuesta.read()
        conexion.close()
        return respuesta.status, dict(respuesta.getheaders()), crudo


@pytest.fixture
def servidor(tmp_path):
    estaticos = tmp_path / "estatico"
    estaticos.mkdir()
    (estaticos / "index.html").write_text("<!doctype html><title>x</title>", encoding="utf-8")
    (estaticos / "estilos.css").write_text("body{}", encoding="utf-8")
    (estaticos / "app.js").write_text("1;", encoding="utf-8")
    (tmp_path / "secreto.txt").write_text("no se debe servir", encoding="utf-8")
    respuestas = [RespuestaLLM("Informe listo.", (), 1, 1, 0.1) for _ in range(5)]
    cliente = ClienteGuionado(respuestas)
    registro = Registro([])
    gestor = GestorDeTrabajos(lambda p, o: analizar(cliente, registro, p, revisor=None, observador=o))
    httpd = crear_servidor(
        gestor,
        lambda: {"nombre": "Local de prueba", "n_puntos": 3},
        {"modelo": "modelo-falso", "revisor": False},
        carpeta_estatica=estaticos,
        puerto=0,
    )
    hilo = threading.Thread(target=httpd.serve_forever, daemon=True)
    hilo.start()
    yield Cliente(httpd.server_address[1]), gestor
    httpd.shutdown()
    httpd.server_close()


def test_la_pagina_principal_se_sirve_con_cabeceras_de_seguridad(servidor):
    cliente, _ = servidor
    estado, cabeceras, cuerpo = cliente.pedir("GET", "/")
    assert estado == 200 and b"<title>x</title>" in cuerpo
    assert cabeceras["Content-Type"].startswith("text/html")
    assert "script-src 'self'" in cabeceras["Content-Security-Policy"]
    assert "'unsafe-inline'" not in cabeceras["Content-Security-Policy"]
    assert cabeceras["X-Content-Type-Options"] == "nosniff"
    assert cabeceras["Cache-Control"] == "no-store"


def test_los_estaticos_permitidos_tienen_su_tipo(servidor):
    cliente, _ = servidor
    assert cliente.pedir("GET", "/estilos.css")[1]["Content-Type"].startswith("text/css")
    assert cliente.pedir("GET", "/app.js")[1]["Content-Type"].startswith("text/javascript")


@pytest.mark.parametrize(
    "ruta", ["/secreto.txt", "/../secreto.txt", "/%2e%2e/secreto.txt", "/estatico/../secreto.txt", "/nada"]
)
def test_cualquier_otra_ruta_o_intento_de_salirse_da_404(servidor, ruta):
    cliente, _ = servidor
    estado, _, cuerpo = cliente.pedir("GET", ruta)
    assert estado == 404 and b"no se debe servir" not in cuerpo


def test_api_local_y_estado(servidor):
    cliente, _ = servidor
    assert json.loads(cliente.pedir("GET", "/api/local")[2]) == {"nombre": "Local de prueba", "n_puntos": 3}
    assert json.loads(cliente.pedir("GET", "/api/estado")[2])["modelo"] == "modelo-falso"


def test_se_inicia_un_analisis_y_se_consulta(servidor):
    cliente, _ = servidor
    estado, _, cuerpo = cliente.pedir("POST", "/api/analisis", {"pregunta": "¿dónde ahorro?"})
    assert estado == 202
    id_ = json.loads(cuerpo)["id"]
    fin = time.monotonic() + 5
    while time.monotonic() < fin:
        estado, _, cuerpo = cliente.pedir("GET", f"/api/analisis/{id_}")
        trabajo = json.loads(cuerpo)
        if trabajo["estado"] != "en_curso":
            break
        time.sleep(0.01)
    assert estado == 200 and trabajo["estado"] == "listo"
    assert trabajo["resultado"]["texto"] == "Informe listo."


def test_un_analisis_desconocido_da_404(servidor):
    cliente, _ = servidor
    assert cliente.pedir("GET", "/api/analisis/noexiste")[0] == 404


@pytest.mark.parametrize(
    "cuerpo",
    [b"no es json", b"[1, 2]", b'{"otra": 1}', b'{"pregunta": 5}', b'{"pregunta": ""}'],
)
def test_entradas_invalidas_dan_400_con_mensaje_accionable(servidor, cuerpo):
    cliente, _ = servidor
    estado, _, respuesta = cliente.pedir("POST", "/api/analisis", cuerpo)
    assert estado == 400 and "FIX" in json.loads(respuesta)["error"]


def test_el_cuerpo_demasiado_grande_da_413(servidor):
    cliente, _ = servidor
    estado, _, _ = cliente.pedir("POST", "/api/analisis", b'{"pregunta": "' + b"x" * 20000 + b'"}')
    assert estado == 413


def test_exige_json_como_tipo_de_contenido(servidor):
    cliente, _ = servidor
    estado, _, _ = cliente.pedir(
        "POST", "/api/analisis", b'{"pregunta": "hola"}', encabezados={"Content-Type": "text/plain"}
    )
    assert estado == 415


def test_un_segundo_analisis_mientras_corre_el_primero_da_429(servidor):
    cliente, gestor = servidor
    liberar = threading.Event()
    gestor._ejecutar = lambda p, o: (
        liberar.wait(5),
        analizar(ClienteGuionado([RespuestaLLM("ok", (), 1, 1, 0)]), Registro([]), p, observador=o),
    )[1]
    assert cliente.pedir("POST", "/api/analisis", {"pregunta": "uno"})[0] == 202
    estado, _, cuerpo = cliente.pedir("POST", "/api/analisis", {"pregunta": "dos"})
    liberar.set()
    assert estado == 429 and "FIX" in json.loads(cuerpo)["error"]


@pytest.mark.parametrize("host", ["evil.example.com", "127.0.0.1.evil.com", "evil.com:80"])
def test_un_host_ajeno_se_rechaza_contra_dns_rebinding(servidor, host):
    cliente, _ = servidor
    assert cliente.pedir("GET", "/api/local", host=host)[0] == 403


def test_localhost_tambien_es_un_host_valido(servidor):
    cliente, _ = servidor
    assert cliente.pedir("GET", "/api/local", host=f"localhost:{cliente.puerto}")[0] == 200


def test_metodos_no_permitidos_dan_405(servidor):
    cliente, _ = servidor
    assert cliente.pedir("DELETE", "/api/analisis/x")[0] in (405, 501)
    assert cliente.pedir("PUT", "/api/analisis", {"pregunta": "x"})[0] in (405, 501)


def test_head_devuelve_las_mismas_cabeceras_que_get_y_ningun_cuerpo(servidor):
    cliente, _ = servidor
    estado_get, cab_get, cuerpo_get = cliente.pedir("GET", "/")
    estado, cabeceras, cuerpo = cliente.pedir("HEAD", "/")
    assert estado == estado_get == 200 and cuerpo == b""
    assert cabeceras["Content-Length"] == str(len(cuerpo_get)) == cab_get["Content-Length"]
    assert cabeceras["Content-Type"] == cab_get["Content-Type"]
    assert "script-src 'self'" in cabeceras["Content-Security-Policy"]


def test_head_conserva_las_defensas_de_host(servidor):
    cliente, _ = servidor
    estado, _, cuerpo = cliente.pedir("HEAD", "/", host="evil.example.com")
    assert estado == 403 and cuerpo == b""


def test_head_de_una_ruta_inexistente_es_404_sin_cuerpo(servidor):
    cliente, _ = servidor
    estado, _, cuerpo = cliente.pedir("HEAD", "/no-existe")
    assert estado == 404 and cuerpo == b""


def test_un_head_no_deja_la_conexion_sin_cuerpo_para_el_siguiente_get(servidor):
    cliente, _ = servidor
    cliente.pedir("HEAD", "/")
    estado, _, cuerpo = cliente.pedir("GET", "/")
    assert estado == 200 and b"<title>x</title>" in cuerpo
