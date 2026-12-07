"""Varios locales en una sesión: uno nuevo no pisa al anterior y el agente puede consultar a otro local."""

import http.client
import json
import threading
from pathlib import Path

import pytest

from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.mensajes import RespuestaLLM
from agente_energia.errores import ErrorDatos
from agente_energia.recibos.esquema import Recibo
from agente_energia.recibos.leido import ReciboLeido
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.web.adjuntos import Adjuntos
from agente_energia.web.aplicacion import construir_aplicacion
from agente_energia.web.local_en_marcha import LocalEnMarcha
from agente_energia.web.locales import HERRAMIENTA_CRUZADA, Locales
from tests.recibos_ejemplos import JSON_B, JSON_C
from tests.test_web_adjuntos import PDF, _terminado

ezdxf = pytest.importorskip("ezdxf")

from agente_energia.sintetico.plano import escribir_plano_dxf, plano_del_local_sintetico  # noqa: E402

RECIBOS = {"b.pdf": JSON_B, "c.pdf": JSON_C}


@pytest.fixture(scope="module")
def medido():
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=20, semilla=5))
    return ContextoLocal.desde_crudo(crudo, nombre="Tienda sintética")


def _leer_recibos(ruta: Path):
    return ((ReciboLeido.desde_recibo(Recibo.model_validate(RECIBOS[ruta.name]), ruta.name),), ())


def _locales(medido) -> Locales:
    primero = LocalEnMarcha(medido, leer_recibos=_leer_recibos)
    return Locales(primero, lambda nombre: LocalEnMarcha(None, leer_recibos=_leer_recibos, nombre=nombre))


def test_un_local_nuevo_nace_vacio_activo_y_no_toca_al_de_arranque(medido):
    locales = _locales(medido)
    antes = set(locales.activo.registro.nombres)
    estado = locales.crear("Sucursal Norte")
    assert [local["nombre"] for local in estado["locales"]] == ["Tienda sintética", "Sucursal Norte"]
    assert estado["locales"][1]["activo"] and not estado["locales"][1]["con_datos"]
    assert locales.activo.ficha["vacio"] is True
    locales.procesar("pdf", Path("b.pdf"), "Recibo B.pdf")  # va al activo: el nuevo
    assert locales.activo.tiene_datos and locales.activo.ficha["nombre"] == "Sucursal Norte"
    locales.activar(estado["locales"][0]["id"])
    assert set(locales.activo.registro.nombres) == antes  # el de arranque sigue sin recibos


def test_preguntar_a_un_local_sin_datos_explica_que_falta(medido):
    locales = _locales(medido)
    locales.crear("Vacío")
    with pytest.raises(ErrorDatos, match=r"(?s)todavía no tiene datos.*FIX.*recibos"):
        locales.para_preguntar()


def test_el_plano_de_un_local_vacio_espera_a_sus_recibos(medido, tmp_path):
    locales = _locales(medido)
    locales.crear("Con plano")
    plano = escribir_plano_dxf(tmp_path / "p.dxf", plano_del_local_sintetico())
    resumen = locales.procesar("dxf", plano, "Plano norte.dxf")
    assert resumen["local"] == "Con plano" and resumen["reemplaza_a"] is None
    assert locales.activo.ficha["plano"]["origen"] == "Plano norte.dxf" and not locales.activo.tiene_datos
    locales.procesar("pdf", Path("c.pdf"), "C.pdf")
    assert "topologia_del_local" in locales.activo.registro.nombres
    otro = escribir_plano_dxf(tmp_path / "q.dxf", plano_del_local_sintetico())
    assert locales.procesar("dxf", otro, "Plano v2.dxf")["reemplaza_a"] == "Plano norte.dxf"


def test_los_nombres_no_se_repiten_y_hay_un_tope(medido):
    locales = Locales(
        LocalEnMarcha(medido), lambda n: LocalEnMarcha(None, nombre=n), max_locales=3
    )
    locales.crear("Tienda sintética")
    assert locales.activo.nombre == "Tienda sintética (2)"
    locales.crear(" \t\x00 ")  # solo espacios y control: se nombra solo
    assert locales.activo.nombre == "Local 3"
    with pytest.raises(ErrorDatos, match="ya hay 3 locales"):
        locales.crear("otro")
    with pytest.raises(ErrorDatos, match="no existe el local"):
        locales.activar("l99")


def test_con_otro_local_con_datos_el_agente_puede_consultarlo_sin_mezclarlo(medido):
    locales = _locales(medido)
    registro, sistema = locales.para_preguntar()
    assert HERRAMIENTA_CRUZADA not in registro.nombres  # un solo local: nada que cruzar
    locales.crear("Sucursal Norte")
    locales.procesar("pdf", Path("b.pdf"), "B.pdf")
    locales.activar(locales.estado()["locales"][0]["id"])
    registro, sistema = locales.para_preguntar()
    assert HERRAMIENTA_CRUZADA in registro.nombres
    assert "«Tienda sintética»" in sistema and "«Sucursal Norte»" in sistema
    resultado = registro.ejecutar(HERRAMIENTA_CRUZADA, {"local": "Sucursal Norte", "herramienta": "consumo_por_mes"})
    assert resultado.ok and resultado.contenido["local"] == "Sucursal Norte"
    assert resultado.contenido["resultado"]["meses"]
    malo = registro.ejecutar(HERRAMIENTA_CRUZADA, {"local": "Tienda sintética", "herramienta": "consumo_por_mes"})
    assert not malo.ok  # el activo no se consulta a sí mismo por esta vía


def test_un_adjunto_va_al_local_activo_al_subirlo_aunque_despues_se_cambie(medido, tmp_path):
    locales = _locales(medido)
    bloqueo = threading.Event()

    def procesar(formato, ruta, nombre, destino=None):
        bloqueo.wait(5)
        return locales.procesar(formato, ruta, nombre, destino=destino)

    adjuntos = Adjuntos(tmp_path, procesar, destino=locales.destino_activo)
    locales.crear("Sucursal Norte")
    adjuntos.recibir("b.pdf", PDF)
    locales.activar(locales.estado()["locales"][0]["id"])  # se cambia antes de que se procese
    bloqueo.set()
    # el archivo se guarda como <id>.pdf: el lector de prueba necesita el nombre original
    final = _terminado(adjuntos.estado)
    assert final["adjuntos"][0]["local"] == "Sucursal Norte"


# --- por HTTP --------------------------------------------------------------------------------------------------------


def _pedir(puerto, metodo, ruta, cuerpo=None):
    conexion = http.client.HTTPConnection("127.0.0.1", puerto, timeout=10)
    cabeceras = {"Content-Type": "application/json"} if cuerpo is not None else {}
    conexion.request(metodo, ruta, body=json.dumps(cuerpo) if cuerpo is not None else None, headers=cabeceras)
    respuesta = conexion.getresponse()
    return respuesta.status, json.loads(respuesta.read())


@pytest.fixture
def app(medido):
    cliente = ClienteGuionado([RespuestaLLM("ok", (), 1, 1, 0.1)])
    httpd = construir_aplicacion(medido, cliente, None, nombre_modelo="m", puerto=0, conversacion=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def test_por_http_se_crean_y_se_eligen_locales_y_la_ficha_sigue_al_activo(app):
    estado, lista = _pedir(app, "GET", "/api/locales")
    assert estado == 200 and len(lista["locales"]) == 1
    estado, lista = _pedir(app, "POST", "/api/locales", {"nombre": "<b>Norte</b>"})
    assert estado == 201 and lista["locales"][1]["nombre"] == "<b>Norte</b>"  # es texto: el front no lo interpreta
    assert _pedir(app, "GET", "/api/local")[1]["vacio"] is True
    assert _pedir(app, "GET", "/api/estado")[1]["locales"] is True
    estado, _ = _pedir(app, "POST", "/api/locales/activar", {"id": lista["locales"][0]["id"]})
    assert estado == 200 and _pedir(app, "GET", "/api/local")[1]["nombre"] == "Tienda sintética"
    assert _pedir(app, "POST", "/api/locales/activar", {"id": "nada"})[0] == 404
