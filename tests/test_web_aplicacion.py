"""La aplicación completa: datos sintéticos + herramientas reales + modelo guionado + servidor HTTP."""

import http.client
import json
import threading
import time

import pytest

from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
from agente_energia.agente.revisor import CRITERIOS
from agente_energia.errores import ErrorDatos
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.web.aplicacion import PREGUNTAS_SUGERIDAS, cargar_configuracion, construir_aplicacion


@pytest.fixture(scope="module")
def contexto():
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=20, semilla=5))
    return ContextoLocal.desde_crudo(crudo, nombre="Local sintético")


def llamada(id_, nombre, **args):
    return RespuestaLLM("", (LlamadaHerramienta(id_, nombre, args),), 10, 5, 0.1)


def pedir(puerto, metodo, ruta, cuerpo=None):
    conexion = http.client.HTTPConnection("127.0.0.1", puerto, timeout=10)
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    conexion.request(metodo, ruta, body=datos, headers={"Content-Type": "application/json"} if datos else {})
    respuesta = conexion.getresponse()
    return respuesta.status, json.loads(respuesta.read())


def test_analisis_completo_por_http_con_herramientas_reales(contexto):
    evaluacion = {c: 2 for c in CRITERIOS} | {"observaciones": []}
    energia = llamada("c1", "energia_mensual", punto="S1 Chiller")
    cliente = ClienteGuionado([energia, RespuestaLLM("Informe sin cifras con unidad.", (), 10, 5, 0.1)])
    revisor = ClienteGuionado([RespuestaLLM(json.dumps(evaluacion), (), 50, 10, 0.1)])
    httpd = construir_aplicacion(contexto, cliente, revisor, nombre_modelo="modelo-guionado", puerto=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        puerto = httpd.server_address[1]
        estado, local = pedir(puerto, "GET", "/api/local")
        assert estado == 200 and local["nombre"] == "Local sintético" and local["n_puntos"] == 4
        estado, info = pedir(puerto, "GET", "/api/estado")
        assert info["modelo"] == "modelo-guionado" and info["revisor"] is True
        assert info["preguntas_sugeridas"] == list(PREGUNTAS_SUGERIDAS)
        estado, creado = pedir(puerto, "POST", "/api/analisis", {"pregunta": "¿cuánta energía usa el chiller?"})
        assert estado == 202
        fin = time.monotonic() + 20
        while time.monotonic() < fin:
            _, trabajo = pedir(puerto, "GET", f"/api/analisis/{creado['id']}")
            if trabajo["estado"] != "en_curso":
                break
            time.sleep(0.05)
        assert trabajo["estado"] == "listo", trabajo
        assert trabajo["resultado"]["traza"][0]["herramienta"] == "energia_mensual"
        assert trabajo["resultado"]["traza"][0]["resultado"]["punto"] == "S1 Chiller"
        assert trabajo["resultado"]["veredicto"]["aprobado"] is True
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_sin_revisor_el_estado_lo_dice(contexto):
    httpd = construir_aplicacion(contexto, ClienteGuionado([]), None, nombre_modelo="m", puerto=0)
    try:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        assert pedir(httpd.server_address[1], "GET", "/api/estado")[1]["revisor"] is False
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_la_configuracion_json_se_lee_y_se_valida(tmp_path):
    ruta = tmp_path / "local.json"
    ruta.write_text(
        json.dumps(
            {
                "nombre": "Mi local",
                "jerarquia": {"S1 General": ["S1 Chiller"]},
                "facturas_kwh": {"2026-04": 1000.5},
                "puntos_de_entrada": ["S1 General"],
                "factor_perdidas": 1.015,
            }
        ),
        encoding="utf-8",
    )
    cfg = cargar_configuracion(ruta)
    assert cfg["jerarquia"] == {"S1 General": ("S1 Chiller",)}
    assert cfg["puntos_de_entrada"] == ("S1 General",) and cfg["factor_perdidas"] == 1.015
    assert cfg["nombre"] == "Mi local"


@pytest.mark.parametrize(
    "contenido",
    ["no es json", "[1]", '{"clave_rara": 1}', '{"jerarquia": {"A": "B"}}', '{"factor_perdidas": "x"}'],
)
def test_una_configuracion_mala_da_error_accionable(tmp_path, contenido):
    ruta = tmp_path / "local.json"
    ruta.write_text(contenido, encoding="utf-8")
    with pytest.raises(ErrorDatos) as e:
        cargar_configuracion(ruta)
    assert "FIX" in str(e.value)


def test_una_configuracion_que_no_existe_da_error_accionable(tmp_path):
    with pytest.raises(ErrorDatos):
        cargar_configuracion(tmp_path / "no_existe.json")
