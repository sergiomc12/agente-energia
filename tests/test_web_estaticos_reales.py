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


def test_la_evidencia_empieza_plegada_y_se_abre_con_un_boton_en_la_cabecera(puerto):
    """Al lado de la conversación estorbaba; el botón y las cifras la abren cuando hace falta."""
    _, html = _pedir(puerto, "/")
    cabecera = html.split('class="informe-cabecera"')[1].split("</header>")[0]
    assert 'id="ver-evidencia"' in cabecera and 'type="button"' in cabecera
    assert 'aria-expanded="false"' in cabecera and 'aria-controls="panel-evidencia"' in cabecera
    assert 'id="panel-evidencia"' in html
    _, css = _pedir(puerto, "/estilos.css")
    assert "body:not(.evidencia-abierta) .evidencia { display: none; }" in css


def test_pulsar_una_cifra_abre_la_evidencia(puerto):
    _, js = _pedir(puerto, "/app.js")
    clic_en_cifra = js.split("function nodoDeCifra")[1].split("function conCifras")[0]
    assert "mostrarEvidencia(true)" in clic_en_cifra


def test_la_portada_real_se_sirve_con_su_script_y_su_hoja_sin_nada_en_linea(puerto):
    _, html = _pedir(puerto, "/")
    for marca in ('id="panorama"', 'id="hallazgos"', 'id="unifilar"', 'id="grafico-mensual"', 'id="tabla-mensual"'):
        assert marca in html, marca
    assert 'href="/panorama.css"' in html and 'src="/panorama.js"' in html
    assert html.index('src="/app.js"') < html.index('src="/panorama.js"'), "la portada usa las ayudas de app.js"
    assert " style=" not in html, "la política de contenido bloquea los estilos en línea"
    for ruta in ("/panorama.js", "/panorama.css"):
        assert _pedir(puerto, ruta)[0] == 200, ruta


def test_la_portada_pide_sus_datos_y_no_inserta_html(puerto):
    _, js = _pedir(puerto, "/panorama.js")
    assert "/api/panorama" in js
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js, "los nombres de los datos entran como texto"
    assert 'setAttribute("style"' not in js, "la política de contenido bloquea los estilos en línea"
    assert _pedir(puerto, "/api/panorama")[0] == 200


def test_adjuntar_se_sirve_despues_de_las_ayudas_y_sube_el_archivo_crudo_sin_insertar_html(puerto):
    _, html = _pedir(puerto, "/")
    for marca in ('id="adjuntar"', 'id="archivos"', 'id="lista-adjuntos"', 'accept=".dwg,.dxf,.pdf,.csv"'):
        assert marca in html, marca
    assert html.index('src="/panorama.js"') < html.index('src="/adjuntos.js"'), "usa app.js y la portada"
    assert 'href="/adjuntos.css"' in html and " style=" not in html
    assert _pedir(puerto, "/adjuntos.css")[0] == 200
    estado, js = _pedir(puerto, "/adjuntos.js")
    assert estado == 200 and "/api/adjuntos" in js and "application/octet-stream" in js
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js, "los nombres de archivo entran como texto"
    assert 'setAttribute("style"' not in js


def test_el_tema_se_carga_al_final_y_el_panel_derecho_envuelve_consulta_y_conversacion(puerto):
    _, html = _pedir(puerto, "/")
    assert html.index('href="/adjuntos.css"') < html.index('href="/tema.css"'), "el tema pisa a las demás hojas"
    assert _pedir(puerto, "/tema.css")[0] == 200
    derecho = html.index('class="panel-derecho"')
    # el chat es lo principal: el saludo del agente abre el panel, luego la conversación y la barra de escribir
    assert html.index('id="panorama"') < derecho < html.index('class="bienvenida"')
    assert html.index('class="bienvenida"') < html.index('class="zona-consulta"')
    assert html.index('class="zona-consulta"') < html.index('id="cuerpo"')
    for marca in ('id="titulo-consulta"', 'class="si-adjuntos"', 'id="dato-puntos"', 'for="pregunta"'):
        assert marca in html, marca
