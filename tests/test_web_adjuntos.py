"""Adjuntar el plano unifilar (DWG/DXF) y recibos (PDF) en el chat: formato por contenido, cola y local que cambia."""

import http.client
import json
import threading
import time
import urllib.parse

import pytest

from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.mensajes import RespuestaLLM
from agente_energia.errores import ErrorDatos
from agente_energia.recibos.esquema import Recibo
from agente_energia.recibos.leido import ReciboLeido
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.web.adjuntos import Adjuntos, nombre_visible, reconocer_formato
from agente_energia.web.aplicacion import construir_aplicacion
from agente_energia.web.local_en_marcha import LocalEnMarcha
from tests.recibos_ejemplos import JSON_B, JSON_C

ezdxf = pytest.importorskip("ezdxf")

from agente_energia.sintetico.plano import escribir_plano_dxf, plano_del_local_sintetico  # noqa: E402

PDF = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj<<>>endobj\n"
DWG = b"AC1032\x00\x00\x00\x00\x00" + b"\x00" * 100


@pytest.fixture(scope="module")
def local_sin_plano():
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=20, semilla=5))
    return ContextoLocal.desde_crudo(crudo, nombre="Local sintético")


@pytest.fixture
def plano_dxf(tmp_path):
    return escribir_plano_dxf(tmp_path / "plano.dxf", plano_del_local_sintetico())


def _leido(datos: dict, archivo: str) -> ReciboLeido:
    return ReciboLeido.desde_recibo(Recibo.model_validate(datos), archivo)


def _esperar(condicion, segundos=20.0):
    fin = time.monotonic() + segundos
    while time.monotonic() < fin:
        valor = condicion()
        if valor:
            return valor
        time.sleep(0.05)
    raise AssertionError("no terminó a tiempo")


def _terminado(leer_estado, estados=("listo", "error")):
    """Espera a que todos los adjuntos estén en `estados` y devuelve el estado final."""

    def listo():
        estado = leer_estado()
        adjuntos = estado["adjuntos"]
        return estado if adjuntos and all(a["estado"] in estados for a in adjuntos) else None

    return _esperar(listo)


# --- formato por contenido ------------------------------------------------------------------------------------------


def test_el_formato_se_reconoce_por_el_contenido_no_por_la_extension(plano_dxf):
    assert reconocer_formato(PDF) == "pdf"
    assert reconocer_formato(DWG) == "dwg"
    assert reconocer_formato(plano_dxf.read_bytes()) == "dxf"
    assert reconocer_formato(b"AutoCAD Binary DXF\r\n\x1a\x00" + b"\x00" * 20) == "dxf"


@pytest.mark.parametrize("contenido", [b"MZ\x90\x00ejecutable", b"PK\x03\x04zip", b"", b"hola, soy texto"])
def test_un_archivo_que_no_es_plano_ni_recibo_se_rechaza_diciendo_que_se_acepta(contenido):
    with pytest.raises(ErrorDatos, match=r"(?s)ERROR.*DWG.*DXF.*PDF.*FIX"):
        reconocer_formato(contenido)


def test_el_nombre_que_se_muestra_no_trae_rutas_ni_caracteres_de_control():
    assert nombre_visible("C:\\Users\\x\\Recibo\x00 abril.pdf") == "Recibo abril.pdf"
    assert nombre_visible("../../etc/plano.dwg") == "plano.dwg"
    assert len(nombre_visible("a" * 500 + ".pdf")) <= 120
    assert nombre_visible("") == "archivo"


# --- la cola ----------------------------------------------------------------------------------------------------------


def test_la_cola_procesa_en_orden_y_borra_el_archivo_al_terminar(tmp_path):
    vistos = []

    def procesar(formato, ruta, nombre):
        vistos.append((formato, nombre, ruta.read_bytes()[:4]))
        return {"tipo": "recibo", "meses": ["2026-04"]}

    adjuntos = Adjuntos(tmp_path, procesar)
    primero = adjuntos.recibir("abril.pdf", PDF)
    segundo = adjuntos.recibir("plano.dwg", DWG)
    assert primero["formato"] == "pdf" and segundo["formato"] == "dwg"
    estado = _terminado(adjuntos.estado, ("listo",))
    assert [v[:2] for v in vistos] == [("pdf", "abril.pdf"), ("dwg", "plano.dwg")]
    assert estado["version"] == 2 and estado["adjuntos"][0]["resumen"] == {"tipo": "recibo", "meses": ["2026-04"]}
    assert list(tmp_path.iterdir()) == []  # el contenido del cliente no queda en disco


def test_un_fallo_queda_en_el_adjunto_con_su_motivo_y_no_frena_a_los_siguientes(tmp_path):
    def procesar(formato, ruta, nombre):
        if formato == "pdf":
            raise ErrorDatos("ERROR: el PDF es un escaneo sin texto.\nWHY: x\nFIX: y")
        return {"tipo": "plano"}

    adjuntos = Adjuntos(tmp_path, procesar)
    adjuntos.recibir("malo.pdf", PDF)
    adjuntos.recibir("plano.dwg", DWG)
    estado = _terminado(adjuntos.estado)
    malo, bueno = estado["adjuntos"]
    assert malo["estado"] == "error" and "escaneo sin texto" in malo["mensaje"]
    assert bueno["estado"] == "listo" and estado["version"] == 1


def test_un_error_inesperado_no_mata_la_cola(tmp_path):
    def procesar(formato, ruta, nombre):
        if nombre == "raro.pdf":
            raise RuntimeError("se cayó")
        return {"tipo": "recibo"}

    adjuntos = Adjuntos(tmp_path, procesar)
    adjuntos.recibir("raro.pdf", PDF)
    adjuntos.recibir("bueno.pdf", PDF)
    estado = _terminado(adjuntos.estado)
    assert [a["estado"] for a in estado["adjuntos"]] == ["error", "listo"]


def test_hay_un_tope_de_adjuntos_por_sesion(tmp_path):
    adjuntos = Adjuntos(tmp_path, lambda f, r, n: {}, max_adjuntos=2)
    adjuntos.recibir("a.pdf", PDF)
    adjuntos.recibir("b.pdf", PDF)
    with pytest.raises(ErrorDatos, match=r"(?s)ERROR.*FIX"):
        adjuntos.recibir("c.pdf", PDF)


# --- el local que cambia ----------------------------------------------------------------------------------------------


def test_un_plano_adjunto_da_la_jerarquia_y_la_herramienta_del_plano(local_sin_plano, plano_dxf):
    local = LocalEnMarcha(local_sin_plano)
    assert "topologia_del_local" not in local.registro.nombres and "mapa" not in local.ficha
    resumen = local.procesar("dxf", plano_dxf, "Diagrama unifilar.dxf")
    assert resumen["tipo"] == "plano" and resumen["tableros"] >= 1
    assert resumen["medidores_reconocidos"] >= 1
    assert "topologia_del_local" in local.registro.nombres
    assert local.ficha["mapa"]["origen"] == "Diagrama unifilar.dxf"
    assert local.ficha["mapa"]["cuelga"]  # la jerarquía salió del plano
    assert "S1 General" in local.sistema  # el prompt nombra los medidores con su jerarquía nueva


def test_recibos_adjuntos_suman_sus_herramientas_sin_chocar_con_las_de_mediciones(local_sin_plano):
    lecturas = {"b.pdf": _leido(JSON_B, "b.pdf"), "c.pdf": _leido(JSON_C, "c.pdf")}
    local = LocalEnMarcha(local_sin_plano, leer_recibos=lambda ruta: ((lecturas[ruta.name],), ()))
    antes = set(local.registro.nombres)
    resumen = local.procesar("pdf", _ruta("b.pdf"), "Recibo B.pdf")
    assert resumen["tipo"] == "recibo" and len(resumen["meses"]) == 1
    nombres = set(local.registro.nombres)
    assert antes <= nombres  # lo medido sigue igual
    assert {"consumo_por_mes", "resumen_de_recibos", "revision_de_recibos"} <= nombres
    local.procesar("pdf", _ruta("c.pdf"), "Recibo C.pdf")
    meses = local.registro.ejecutar("consumo_por_mes", {}).contenido
    assert len(json.dumps(meses)) > 10
    assert len(local.ficha["recibos"]["meses"]) == 2
    assert "recibos" in local.sistema.lower()


def test_el_mismo_mes_adjunto_dos_veces_reemplaza_al_anterior(local_sin_plano):
    local = LocalEnMarcha(local_sin_plano, leer_recibos=lambda ruta: ((_leido(JSON_B, ruta.name),), ()))
    local.procesar("pdf", _ruta("b.pdf"), "B.pdf")
    resumen = local.procesar("pdf", _ruta("b2.pdf"), "B otra vez.pdf")
    assert len(local.ficha["recibos"]["meses"]) == 1
    assert resumen["reemplazo"] is True


def test_un_pdf_sin_lector_de_recibos_da_un_error_que_explica_por_que(local_sin_plano):
    with pytest.raises(ErrorDatos, match=r"(?s)ERROR.*modelo.*FIX"):
        LocalEnMarcha(local_sin_plano).procesar("pdf", _ruta("b.pdf"), "B.pdf")


def test_un_dwg_sin_convertidor_da_el_error_de_conversion(local_sin_plano, tmp_path):
    dwg = tmp_path / "x.dwg"
    dwg.write_bytes(DWG)
    with pytest.raises(ErrorDatos, match=r"(?s)DWG.*FIX"):
        LocalEnMarcha(local_sin_plano).procesar("dwg", dwg, "plano.dwg")


def _ruta(nombre):
    from pathlib import Path

    return Path(nombre)


# --- de punta a punta por HTTP ---------------------------------------------------------------------------------------


def _subir(puerto, nombre, contenido, tipo="application/octet-stream", origen=None):
    conexion = http.client.HTTPConnection("127.0.0.1", puerto, timeout=10)
    cabeceras = {"Content-Type": tipo, "X-Nombre-Archivo": urllib.parse.quote(nombre)}
    if origen:
        cabeceras["Origin"] = origen
    conexion.request("POST", "/api/adjuntos", body=contenido, headers=cabeceras)
    respuesta = conexion.getresponse()
    return respuesta.status, json.loads(respuesta.read())


def _get(puerto, ruta):
    conexion = http.client.HTTPConnection("127.0.0.1", puerto, timeout=10)
    conexion.request("GET", ruta)
    respuesta = conexion.getresponse()
    return respuesta.status, json.loads(respuesta.read())


@pytest.fixture
def app(local_sin_plano):
    cliente = ClienteGuionado([RespuestaLLM("ok", (), 1, 1, 0.1)])
    httpd = construir_aplicacion(local_sin_plano, cliente, None, nombre_modelo="m", puerto=0, conversacion=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def test_un_plano_subido_por_http_cambia_la_ficha_del_local(app, plano_dxf):
    estado, creado = _subir(app, "Diagrama unifilar.dxf", plano_dxf.read_bytes())
    assert estado == 202 and creado["formato"] == "dxf"
    info = _terminado(lambda: _get(app, "/api/adjuntos")[1])
    assert info["version"] == 1 and info["adjuntos"][0]["nombre"] == "Diagrama unifilar.dxf"
    _, ficha = _get(app, "/api/local")
    assert ficha["mapa"]["origen"] == "Diagrama unifilar.dxf"


def test_por_http_un_formato_desconocido_es_415_y_no_entra_en_la_cola(app):
    estado, cuerpo = _subir(app, "virus.pdf", b"MZ\x90\x00")
    assert estado == 415 and "PDF" in cuerpo["error"]
    assert _get(app, "/api/adjuntos")[1]["adjuntos"] == []


def test_por_http_se_exige_octet_stream_y_un_origen_local(app):
    assert _subir(app, "a.pdf", PDF, tipo="application/json")[0] == 415
    assert _subir(app, "a.pdf", PDF, origen="https://otra-web.example")[0] == 403


def test_sin_lector_de_recibos_el_pdf_queda_en_error_explicado(app):
    _subir(app, "abril.pdf", PDF)
    info = _terminado(lambda: _get(app, "/api/adjuntos")[1])
    assert "modelo" in info["adjuntos"][0]["mensaje"]
    assert _get(app, "/api/estado")[1]["adjuntos"] is True


def test_sin_adjuntos_configurados_la_ruta_no_existe(local_sin_plano):
    from agente_energia.web.servidor import crear_servidor
    from agente_energia.web.trabajos import GestorDeTrabajos

    httpd = crear_servidor(GestorDeTrabajos(lambda p, o: None), lambda: {}, {}, puerto=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        assert _subir(httpd.server_address[1], "a.pdf", PDF)[0] == 404
        assert _get(httpd.server_address[1], "/api/adjuntos")[0] == 404
    finally:
        httpd.shutdown()
        httpd.server_close()
