"""Dominio público de la demostración: un único nombre permitido, por HTTPS, sin aflojar la defensa local."""

import http.client
import json
import threading

import pytest

from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.flujo import analizar
from agente_energia.agente.mensajes import RespuestaLLM
from agente_energia.agente.registro import Registro
from agente_energia.errores import ErrorDatos
from agente_energia.web.servidor import crear_servidor
from agente_energia.web.trabajos import GestorDeTrabajos

DOMINIO = "energia.ejemplo.net"


def _crear(tmp_path, dominio_publico):
    estaticos = tmp_path / "estatico"
    estaticos.mkdir()
    for nombre in ("index.html", "estilos.css", "app.js"):
        (estaticos / nombre).write_text("x", encoding="utf-8")
    cliente = ClienteGuionado([RespuestaLLM("Informe listo.", (), 1, 1, 0.1) for _ in range(5)])
    gestor = GestorDeTrabajos(lambda p, o: analizar(cliente, Registro([]), p, revisor=None, observador=o))
    httpd = crear_servidor(
        gestor,
        lambda: {"nombre": "x"},
        {"modelo": "m"},
        carpeta_estatica=estaticos,
        puerto=0,
        dominio_publico=dominio_publico,
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def _pedir(httpd, metodo, ruta, host, origen=None, cuerpo=None):
    conexion = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
    cabeceras = {"Host": host}
    if origen is not None:
        cabeceras["Origin"] = origen
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    if datos is not None:
        cabeceras["Content-Type"] = "application/json"
    conexion.request(metodo, ruta, body=datos, headers=cabeceras)
    respuesta = conexion.getresponse()
    respuesta.read()
    conexion.close()
    return respuesta.status


@pytest.fixture
def publico(tmp_path):
    httpd = _crear(tmp_path, DOMINIO)
    yield httpd
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def solo_local(tmp_path):
    httpd = _crear(tmp_path, None)
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def test_el_dominio_publico_puede_leer_la_pagina_y_preguntar_por_https(publico):
    assert _pedir(publico, "GET", "/", DOMINIO) == 200
    estado = _pedir(publico, "POST", "/api/analisis", DOMINIO, f"https://{DOMINIO}", {"pregunta": "¿ahorro?"})
    assert estado == 202


def test_el_nombre_se_compara_sin_distinguir_mayusculas(publico):
    assert _pedir(publico, "GET", "/", DOMINIO.upper()) == 200


@pytest.mark.parametrize(
    "host",
    [
        "evil.example.com",
        f"{DOMINIO}.evil.com",  # el dominio permitido como prefijo de otro
        f"evil-{DOMINIO}",  # y como sufijo de otro
        f"{DOMINIO}:8443",  # un puerto explícito: detrás del proxy no hay
        f"{DOMINIO}@evil.com",
    ],
)
def test_otros_hosts_siguen_rechazados(publico, host):
    assert _pedir(publico, "GET", "/", host) == 403


@pytest.mark.parametrize(
    "origen",
    [
        "https://evil.example.com",
        f"http://{DOMINIO}",  # el dominio público exige https
        f"https://{DOMINIO}:8443",
        f"https://{DOMINIO}.evil.com",
        f"https://{DOMINIO}@evil.com",
        "null",
    ],
)
def test_un_origen_ajeno_no_puede_preguntar(publico, origen):
    assert _pedir(publico, "POST", "/api/analisis", DOMINIO, origen, {"pregunta": "x"}) == 403


def test_con_dominio_publico_la_defensa_local_sigue_igual(publico):
    puerto = publico.server_address[1]
    assert _pedir(publico, "GET", "/", f"127.0.0.1:{puerto}") == 200
    assert _pedir(publico, "POST", "/api/analisis", f"127.0.0.1:{puerto}", "http://evil.com", {"pregunta": "x"}) == 403


def test_sin_dominio_publico_el_nombre_publico_se_rechaza(solo_local):
    assert _pedir(solo_local, "GET", "/", DOMINIO) == 403


@pytest.mark.parametrize(
    "malo", ["", " ", "http://x.com", "x.com/ruta", "a b.com", "-malo.com", "x.com:80", "localhost", "x"]
)
def test_un_dominio_publico_mal_escrito_se_rechaza_al_crear(tmp_path, malo):
    with pytest.raises(ErrorDatos) as error:
        _crear(tmp_path, malo)
    assert "FIX" in str(error.value)


def test_el_arranque_exige_repetir_una_grabacion_para_exponer_un_dominio(capsys, tmp_path):
    from agente_energia.web import __main__ as arranque

    with pytest.raises(SystemExit):
        arranque.main(["--demo", "--dominio-publico", DOMINIO])
    assert "--repetir" in capsys.readouterr().err


def test_el_arranque_pasa_el_dominio_publico_a_la_aplicacion(monkeypatch, tmp_path):
    from agente_energia.agente.casete import Casete, ClienteGrabador
    from agente_energia.web import __main__ as arranque

    ruta = tmp_path / "demo.json"
    ClienteGrabador(ClienteGuionado([RespuestaLLM("hola", (), 1, 1, 0.1)]), Casete.abrir(ruta)).completar(
        [{"role": "user", "content": "q"}]
    )

    class Falso:
        server_address = ("127.0.0.1", 1)

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    visto = {}

    def construir(contexto, cliente, revisor, nombre_modelo, puerto, **kwargs):
        visto.update(kwargs)
        return Falso()

    monkeypatch.setattr(arranque, "construir_aplicacion", construir)
    assert arranque.main(["--demo", "--repetir", str(ruta), "--dominio-publico", DOMINIO]) == 0
    assert visto["dominio_publico"] == DOMINIO
