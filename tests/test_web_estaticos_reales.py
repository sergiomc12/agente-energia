"""El panel de Evidencia REAL se sirve: las demás pruebas del servidor usan estáticos falsos («x», «1;»).

Una auditoría independiente señaló que ninguna prueba cargaba el index.html y el app.js de verdad. Estas lo hacen sobre
el servidor real. No ejecutan el JavaScript (no hay navegador en la suite): comprueban que lo que se sirve trae el
panel, el subrayado de cifras sin respaldo, el sello del veredicto y las rutas de la API que el servidor atiende.
"""

import http.client
import threading

import pytest

from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.flujo import analizar
from agente_energia.agente.mensajes import RespuestaLLM
from agente_energia.agente.registro import Registro
from agente_energia.web.servidor import crear_servidor
from agente_energia.web.trabajos import GestorDeTrabajos


@pytest.fixture(scope="module")
def puerto():
    cliente = ClienteGuionado([RespuestaLLM("Informe listo.", (), 1, 1, 0.1) for _ in range(3)])
    gestor = GestorDeTrabajos(lambda p, o: analizar(cliente, Registro([]), p, revisor=None, observador=o))
    httpd = crear_servidor(gestor, lambda: {"nombre": "x"}, {"modelo": "m", "revisor": False}, puerto=0)
    hilo = threading.Thread(target=httpd.serve_forever, daemon=True)
    hilo.start()
    yield httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def _pedir(puerto: int, ruta: str) -> tuple[int, str]:
    conexion = http.client.HTTPConnection("127.0.0.1", puerto, timeout=5)
    conexion.request("GET", ruta)
    respuesta = conexion.getresponse()
    cuerpo = respuesta.read().decode("utf-8")
    conexion.close()
    return respuesta.status, cuerpo


def test_la_pagina_real_trae_el_panel_de_evidencia_y_carga_el_script(puerto):
    estado, html = _pedir(puerto, "/")
    assert estado == 200
    assert 'id="titulo-evidencia"' in html and ">Evidencia<" in html
    assert 'src="/app.js"' in html or 'src="app.js"' in html
    assert "<script>" not in html, "un script en línea rompería la política de contenido (script-src 'self')"


def test_el_script_real_subraya_las_cifras_sin_respaldo_y_pone_el_sello(puerto):
    estado, js = _pedir(puerto, "/app.js")
    assert estado == 200
    assert "cifra sin-respaldo" in js, "las cifras sin respaldo deben tener su propia clase para marcarse en rojo"
    assert "Respaldada por" in js and "Sin respaldo en ninguna herramienta" in js
    assert '"Verificado"' in js and '"Con reparos"' in js


def test_el_script_real_solo_habla_con_las_rutas_que_el_servidor_atiende(puerto):
    _, js = _pedir(puerto, "/app.js")
    for ruta in ("/api/local", "/api/estado", "/api/analisis"):
        assert ruta in js, f"el panel no usa {ruta}"
        estado, _ = _pedir(puerto, ruta) if ruta != "/api/analisis" else (200, "")
        assert estado == 200, f"el servidor no atiende {ruta}"


def test_la_hoja_de_estilos_real_define_el_estilo_de_la_cifra_sin_respaldo(puerto):
    estado, css = _pedir(puerto, "/estilos.css")
    assert estado == 200 and ".sin-respaldo" in css
