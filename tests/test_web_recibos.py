"""El modo sin mediciones por la línea de comandos y de punta a punta por HTTP, con herramientas reales."""

import http.client
import json
import threading
import time

import pytest

from agente_energia.agente.catalogo import crear_registro
from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.contexto_recibos import ContextoRecibos
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
from agente_energia.agente.revisor import CRITERIOS
from agente_energia.sintetico.plano import escribir_plano_dxf, plano_del_local_sintetico
from agente_energia.web import __main__ as arranque
from agente_energia.web.aplicacion import PREGUNTAS_SUGERIDAS_RECIBOS, construir_aplicacion
from tests.recibos_ejemplos import JSON_B, JSON_C


class _ServidorFalso:
    server_address = ("127.0.0.1", 4321)

    def serve_forever(self):
        raise KeyboardInterrupt

    def server_close(self):
        pass


def _capturar(monkeypatch) -> dict:
    recibido: dict = {}

    def falso(contexto, cliente, revisor, nombre_modelo, puerto, **kwargs):
        recibido.update(contexto=contexto, revisor=revisor, modelo=nombre_modelo)
        return _ServidorFalso()

    monkeypatch.setattr(arranque, "construir_aplicacion", falso)
    return recibido


# --- línea de comandos --------------------------------------------------------------------------------------------


def test_la_demo_de_recibos_trae_ocho_meses_y_un_plano_con_banco(monkeypatch):
    recibido = _capturar(monkeypatch)
    assert arranque.main(["--demo-recibos"]) == 0
    contexto = recibido["contexto"]
    assert isinstance(contexto, ContextoRecibos) and len(contexto.meses) == 8
    assert contexto.topologia is not None and contexto.topologia.inventario.bancos
    assert contexto.nombre.startswith("Local de demostración")


def test_recibos_en_json_arrancan_sin_ningun_modelo(tmp_path, monkeypatch):
    ruta = tmp_path / "recibos.json"
    ruta.write_text(json.dumps([JSON_B, JSON_C]), encoding="utf-8")
    recibido = _capturar(monkeypatch)
    assert arranque.main(["--recibos", str(ruta), "--nombre", "Mi local", "--tipo-cambio", "3.75"]) == 0
    contexto = recibido["contexto"]
    assert contexto.nombre == "Mi local" and contexto.tipo_cambio == pytest.approx(3.75)
    assert [m.mes for m in contexto.meses] == ["2025-04", "2025-09"] and contexto.topologia is None


def test_recibos_con_unifilar_cargan_el_plano(tmp_path, monkeypatch):
    ruta = tmp_path / "recibos.json"
    ruta.write_text(json.dumps([JSON_B]), encoding="utf-8")
    plano = escribir_plano_dxf(tmp_path / "plano.dxf", plano_del_local_sintetico())
    recibido = _capturar(monkeypatch)
    assert arranque.main(["--recibos", str(ruta), "--unifilar", str(plano)]) == 0
    assert recibido["contexto"].topologia is not None


def test_un_recibo_inexistente_termina_con_codigo_2_y_mensaje_accionable(capsys):
    assert arranque.main(["--recibos", "no_existe.json"]) == 2
    assert "FIX" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argumentos",
    [
        ["--demo-recibos", "--unifilar", "x.dxf"],
        ["--recibos", "r.json", "--config", "c.json"],
        ["--demo-recibos", "--csv", "x.csv"],
        ["--demo", "--tipo-cambio", "3.7"],
        ["--demo-recibos", "--tipo-cambio", "-1"],
        ["--demo-recibos", "--tipo-cambio", "nan"],
    ],
)
def test_combinaciones_que_no_tienen_sentido_se_rechazan(argumentos):
    with pytest.raises(SystemExit):
        arranque.main(argumentos)


@pytest.mark.parametrize(("argumentos", "esperada"), [(["--demo-recibos"], True), (["--recibos", "r.json"], False)])
def test_la_grabacion_de_recibos_queda_marcada_como_sintetica_solo_con_la_demo(
    tmp_path, monkeypatch, argumentos, esperada
):
    monkeypatch.setenv("AGENTE_LLM_URL", "http://127.0.0.1:1/v1")
    args = arranque._argumentos([*argumentos, "--grabar", str(tmp_path / "g.json")])
    cliente, _ = arranque._clientes(args)
    assert cliente._casete.sinteticos is esperada


# --- de punta a punta ---------------------------------------------------------------------------------------------


def _llamada(id_, nombre) -> RespuestaLLM:
    return RespuestaLLM("", (LlamadaHerramienta(id_, nombre, {}),), 10, 5, 0.1)


def _pedir(puerto, metodo, ruta, cuerpo=None):
    conexion = http.client.HTTPConnection("127.0.0.1", puerto, timeout=10)
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    conexion.request(metodo, ruta, body=datos, headers={"Content-Type": "application/json"} if datos else {})
    respuesta = conexion.getresponse()
    return respuesta.status, json.loads(respuesta.read())


def test_analisis_completo_sin_mediciones_con_herramientas_reales(monkeypatch):
    contexto = arranque.contexto_demo_recibos()
    acciones = json.loads(crear_registro(contexto).ejecutar("priorizar_acciones", {}).texto)
    graves = [a["punto"] for a in acciones["acciones"] if a["severidad"] == "alta"]
    informe = f"{acciones['resumen']} Revisar: {', '.join(dict.fromkeys(graves))}."
    evaluacion = {c: 2 for c in CRITERIOS} | {"observaciones": []}
    cliente = ClienteGuionado(
        [
            _llamada("c1", "resumen_del_local"),
            _llamada("c2", "priorizar_acciones"),
            RespuestaLLM(informe, (), 10, 5, 0.1),
        ]
    )
    revisor = ClienteGuionado([RespuestaLLM(json.dumps(evaluacion), (), 50, 10, 0.1)])
    httpd = construir_aplicacion(contexto, cliente, revisor, nombre_modelo="modelo-guionado", puerto=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        puerto = httpd.server_address[1]
        _, local = _pedir(puerto, "GET", "/api/local")
        assert local["modo"] == "recibos" and local["periodo"]["desde"] == "2026-01-01 00:00" and local["n_puntos"] == 3
        _, estado = _pedir(puerto, "GET", "/api/estado")
        assert estado["preguntas_sugeridas"] == list(PREGUNTAS_SUGERIDAS_RECIBOS)
        _, creado = _pedir(puerto, "POST", "/api/analisis", {"pregunta": "¿Dónde puedo ahorrar con mis recibos?"})
        fin = time.monotonic() + 20
        while time.monotonic() < fin:
            _, trabajo = _pedir(puerto, "GET", f"/api/analisis/{creado['id']}")
            if trabajo["estado"] != "en_curso":
                break
            time.sleep(0.05)
        assert trabajo["estado"] == "listo", trabajo
        resultado = trabajo["resultado"]
        assert [p["herramienta"] for p in resultado["traza"]] == ["resumen_del_local", "priorizar_acciones"]
        assert resultado["verificacion"]["aprobado"] is True, resultado["verificacion"]
        assert resultado["aprobado"] is True
    finally:
        httpd.shutdown()
        httpd.server_close()
