"""Dominio público de la demostración: un único nombre permitido, por HTTPS, sin aflojar la defensa local."""

import http.client
import json
import socket
import threading

import pytest

from agente_energia.agente.casete import Casete, ClienteGrabador, ClienteReproductor
from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.flujo import analizar
from agente_energia.agente.mensajes import RespuestaLLM
from agente_energia.agente.registro import Registro
from agente_energia.errores import ErrorDatos
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.web import __main__ as arranque
from agente_energia.web.aplicacion import MAX_SIMULTANEOS_PUBLICO, construir_aplicacion
from agente_energia.web.servidor import _Servidor, crear_servidor, validar_dominio_publico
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


def _pedir(httpd, metodo, ruta, host, origen=None, cuerpo=None, extra=None):
    conexion = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
    cabeceras = {"Host": host, **(extra or {})}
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


def _crudo(httpd, peticion: bytes) -> int | None:
    """El código de estado de una petición escrita a mano (para lo que http.client no deja mandar), o None."""
    with socket.create_connection(("127.0.0.1", httpd.server_address[1]), timeout=5) as conexion:
        conexion.sendall(peticion)
        datos = b""
        while b"\r\n" not in datos:
            trozo = conexion.recv(4096)
            if not trozo:
                break
            datos += trozo
    primera = datos.split(b"\r\n", 1)[0]
    return int(primera.split()[1]) if primera.startswith(b"HTTP/") else None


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


# --- quién entra --------------------------------------------------------------------------------------------------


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
        f"{DOMINIO}:",  # ni un puerto vacío
        f"{DOMINIO}@evil.com",
    ],
)
def test_otros_hosts_siguen_rechazados(publico, host):
    assert _pedir(publico, "GET", "/", host) == 403


def test_un_host_repetido_se_rechaza_aunque_el_primero_sea_valido(publico):
    peticion = f"GET / HTTP/1.1\r\nHost: {DOMINIO}\r\nHost: evil.com\r\nConnection: close\r\n\r\n".encode()
    assert _crudo(publico, peticion) == 403


@pytest.mark.parametrize(
    "origen",
    [
        "https://evil.example.com",
        f"http://{DOMINIO}",  # el dominio público exige https
        f"https://{DOMINIO}:8443",
        f"https://{DOMINIO}:99999",  # puerto fuera de rango
        f"https://{DOMINIO}.evil.com",
        f"https://{DOMINIO}@evil.com",
        f"https://{DOMINIO}/ruta",  # un Origin no lleva ruta, ni consulta, ni fragmento
        f"https://{DOMINIO}?x=1",
        f"https://{DOMINIO}#@evil.com",
        "http://[::1",  # mal formado: se rechaza con 403, no se cae el manejador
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


def test_un_origen_ipv6_local_tambien_comprueba_el_puerto(solo_local):
    puerto = solo_local.server_address[1]
    host = f"[::1]:{puerto}"
    cuerpo = {"pregunta": "x"}
    assert _pedir(solo_local, "POST", "/api/analisis", host, f"http://[::1]:{puerto}", cuerpo) == 202
    assert _pedir(solo_local, "POST", "/api/analisis", host, "http://[::1]:9999", cuerpo) == 403
    assert _pedir(solo_local, "POST", "/api/analisis", host, f"http://evil@[::1]:{puerto}", cuerpo) == 403


def test_una_direccion_mal_formada_da_400_y_no_deja_la_conexion_muda(publico):
    peticion = f"GET http://[::1 HTTP/1.1\r\nHost: {DOMINIO}\r\nConnection: close\r\n\r\n".encode()
    assert _crudo(publico, peticion) == 400


# --- quien llega por un enlace desde otra web ---------------------------------------------------------------------

DESDE_OTRA_WEB = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}


@pytest.mark.parametrize("metodo", ["GET", "HEAD"])
@pytest.mark.parametrize("ruta", ["/", "/estilos.css", "/app.js"])
def test_un_clic_desde_otra_web_llega_a_la_pagina(publico, metodo, ruta):
    assert _pedir(publico, metodo, ruta, DOMINIO, extra=DESDE_OTRA_WEB) == 200


def test_un_clic_desde_otra_web_llega_tambien_en_local(solo_local):
    puerto = solo_local.server_address[1]
    assert _pedir(solo_local, "GET", "/", f"127.0.0.1:{puerto}", extra=DESDE_OTRA_WEB) == 200


@pytest.mark.parametrize("ruta", ["/api/local", "/api/estado"])
def test_pero_la_api_sigue_cerrada_a_otra_web(publico, ruta):
    assert _pedir(publico, "GET", ruta, DOMINIO, extra=DESDE_OTRA_WEB) == 403


@pytest.mark.parametrize("modo", ["cors", "no-cors", "same-origin", None])
def test_una_peticion_que_no_es_navegacion_desde_otra_web_se_rechaza(publico, modo):
    extra = {"Sec-Fetch-Site": "cross-site", **({"Sec-Fetch-Mode": modo} if modo else {})}
    assert _pedir(publico, "GET", "/", DOMINIO, extra=extra) == 403


def test_preguntar_no_es_navegar_aunque_lo_diga_la_cabecera(publico):
    estado = _pedir(publico, "POST", "/api/analisis", DOMINIO, cuerpo={"pregunta": "x"}, extra=DESDE_OTRA_WEB)
    assert estado == 403


def test_el_mensaje_de_rechazo_manda_al_visitante_al_dominio_publico(publico):
    conexion = http.client.HTTPConnection("127.0.0.1", publico.server_address[1], timeout=5)
    conexion.request("GET", "/", headers={"Host": "evil.com"})
    cuerpo = conexion.getresponse().read().decode()
    conexion.close()
    assert f"https://{DOMINIO}" in cuerpo and "127.0.0.1" not in cuerpo


# --- el dominio que se acepta -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "malo",
    [
        "",
        " ",
        "http://x.com",
        "x.com/ruta",
        "a b.com",
        "-malo.com",
        "x.com:80",
        "localhost",
        "x",
        "127.0.0.1",
        "192.168.1.10",
    ],
)
def test_un_dominio_publico_mal_escrito_se_rechaza_al_crear(tmp_path, malo):
    with pytest.raises(ErrorDatos) as error:
        _crear(tmp_path, malo)
    assert "FIX" in str(error.value)


def test_un_dominio_valido_se_normaliza():
    assert validar_dominio_publico("  Energia.Ejemplo.NET ") == DOMINIO
    assert validar_dominio_publico(None) is None


def test_el_servidor_reutiliza_el_puerto_solo_donde_es_seguro():
    # Windows: sin reutilizar (otro socket no puede quitar el puerto). POSIX: sí, para reiniciar tras TIME_WAIT.
    assert _Servidor.allow_reuse_address == (not hasattr(socket, "SO_EXCLUSIVEADDRUSE"))


# --- la aplicación: solo una grabación puede ir a internet -------------------------------------------------------


def _contexto_pequeno():
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=3, semilla=1))
    return ContextoLocal.desde_crudo(crudo, nombre="prueba")


def _grabacion(tmp_path, sinteticos=True) -> str:
    ruta = tmp_path / "demo.json"
    ClienteGrabador(
        ClienteGuionado([RespuestaLLM("hola", (), 1, 1, 0.1)]), Casete.abrir(ruta, sinteticos=sinteticos)
    ).completar([{"role": "user", "content": "q"}])
    return str(ruta)


def _reproductor(tmp_path):
    return ClienteReproductor(Casete.cargar(_grabacion(tmp_path)))


def test_un_modelo_real_no_se_puede_exponer_en_un_dominio_publico():
    with pytest.raises(ErrorDatos) as error:
        construir_aplicacion(_contexto_pequeno(), ClienteGuionado([]), None, "m", puerto=0, dominio_publico=DOMINIO)
    assert "FIX" in str(error.value)


def test_una_grabacion_si_y_atiende_a_varios_visitantes_a_la_vez(tmp_path):
    httpd = construir_aplicacion(
        _contexto_pequeno(), _reproductor(tmp_path), None, "m", puerto=0, dominio_publico=DOMINIO
    )
    try:
        assert httpd.gestor._max_simultaneos == MAX_SIMULTANEOS_PUBLICO > 1
    finally:
        httpd.server_close()


def test_en_local_sigue_atendiendo_un_analisis_a_la_vez(tmp_path):
    httpd = construir_aplicacion(_contexto_pequeno(), _reproductor(tmp_path), None, "m", puerto=0)
    try:
        assert httpd.gestor._max_simultaneos == 1
    finally:
        httpd.server_close()


# --- el arranque: lo que se publica es la demostración grabada con datos sintéticos -------------------------------


@pytest.fixture
def sin_servidor(monkeypatch):
    """Si una guarda se rompe, la prueba falla en vez de arrancar un servidor de verdad y quedarse colgada."""

    def no_deberia(*args, **kwargs):
        pytest.fail("se llegó a construir la aplicación: la guarda no frenó el arranque")

    monkeypatch.setattr(arranque, "construir_aplicacion", no_deberia)


@pytest.mark.parametrize(
    "argumentos",
    [
        ["--csv", "real.csv", "--repetir", "g.json", "--dominio-publico", DOMINIO],
        ["--demo", "--dominio-publico", DOMINIO],  # sin grabación: usaría un modelo
    ],
)
def test_el_dominio_publico_exige_demo_y_repetir(sin_servidor, capsys, argumentos):
    with pytest.raises(SystemExit):
        arranque.main(argumentos)
    assert "exige --demo y --repetir" in capsys.readouterr().err


@pytest.mark.parametrize("extra", [["--trazas", "t"], ["--config", "c.json"]])
def test_el_dominio_publico_no_admite_trazas_ni_configuracion(sin_servidor, capsys, extra):
    with pytest.raises(SystemExit):
        arranque.main(["--demo", "--repetir", "g.json", "--dominio-publico", DOMINIO, *extra])
    assert "no admite --trazas, --config ni --unifilar" in capsys.readouterr().err


def test_un_dominio_mal_escrito_se_rechaza_antes_de_cargar_nada(sin_servidor, capsys):
    with pytest.raises(SystemExit):
        arranque.main(["--demo", "--repetir", "g.json", "--dominio-publico", "http://x.com/ruta"])
    assert "no es un nombre de dominio" in capsys.readouterr().err


def test_una_grabacion_con_datos_reales_no_se_expone(sin_servidor, tmp_path, capsys):
    grabacion = _grabacion(tmp_path, sinteticos=False)
    assert arranque.main(["--demo", "--repetir", grabacion, "--dominio-publico", DOMINIO]) == 2
    assert "datos sintéticos" in capsys.readouterr().err


def test_el_arranque_pasa_el_dominio_publico_a_la_aplicacion(monkeypatch, tmp_path):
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
    assert arranque.main(["--demo", "--repetir", _grabacion(tmp_path), "--dominio-publico", DOMINIO.upper()]) == 0
    assert visto["dominio_publico"] == DOMINIO


def test_un_dominio_publico_no_admite_conversacion(tmp_path):
    with pytest.raises(ErrorDatos, match="FIX"):
        construir_aplicacion(
            _contexto_pequeno(), _reproductor(tmp_path), None, "m", puerto=0, dominio_publico=DOMINIO, conversacion=True
        )
