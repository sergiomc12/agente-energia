"""Traza por análisis, configuración ampliada del local y arranque (modelo remoto, revisor aparte)."""

import json
import threading
import time

import pytest

from agente_energia.agente.catalogo import crear_registro
from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.flujo import analizar
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
from agente_energia.agente.revisor import CRITERIOS
from agente_energia.agente.traza import escribir_traza
from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.ahorro import Tarifa
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.web import __main__ as arranque
from agente_energia.web.aplicacion import cargar_configuracion, construir_aplicacion

TARIFA = {"precio_kwh_punta": 0.5, "precio_kwh_fuera_punta": 0.3, "precio_kw_hp_mes": 38.0, "precio_kvarh": 0.05}


@pytest.fixture(scope="module")
def contexto():
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=14, inicio="2026-05-04", semilla=3))
    return ContextoLocal.desde_crudo(crudo, nombre="Local de prueba")


def escribir(tmp_path, datos) -> str:
    ruta = tmp_path / "local.json"
    ruta.write_text(json.dumps(datos), encoding="utf-8")
    return str(ruta)


# --- traza por análisis ---------------------------------------------------------------------------------------------


def un_analisis(contexto):
    evaluacion = {c: 2 for c in CRITERIOS} | {"observaciones": ["Bien."]}
    cliente = ClienteGuionado(
        [
            RespuestaLLM("", (LlamadaHerramienta("c1", "energia_mensual", {"punto": "S1 Chiller"}),), 10, 5, 0.1),
            RespuestaLLM("Informe sin cifras con unidad.", (), 10, 5, 0.1),
        ]
    )
    revisor = ClienteGuionado([RespuestaLLM(json.dumps(evaluacion), (), 50, 10, 0.1)])
    return analizar(cliente, crear_registro(contexto), "¿cuánta energía?", revisor=revisor)


def test_la_traza_recoge_resumen_pasos_verificacion_veredicto_y_respuesta(contexto, tmp_path):
    ruta = escribir_traza(un_analisis(contexto), tmp_path / "trazas" / "a.jsonl", pregunta="¿cuánta energía?")
    lineas = [json.loads(linea) for linea in ruta.read_text(encoding="utf-8").splitlines()]
    assert [linea["tipo"] for linea in lineas] == ["resumen", "herramienta", "verificacion", "veredicto", "respuesta"]
    resumen = lineas[0]
    assert resumen["pregunta"] == "¿cuánta energía?" and resumen["aprobado"] is True and resumen["llamadas"] == 1
    assert resumen["tokens_entrada"] == 70 and resumen["correcciones"] == 0
    assert lineas[1]["herramienta"] == "energia_mensual" and json.loads(lineas[1]["resultado"])["punto"] == "S1 Chiller"
    assert lineas[3]["aprobado"] is True and lineas[4]["texto"] == "Informe sin cifras con unidad."
    assert not list(ruta.parent.glob("*.tmp"))


def test_la_traza_no_toma_nada_de_la_pregunta_para_el_nombre_del_archivo(contexto, tmp_path):
    ruta = escribir_traza(un_analisis(contexto), tmp_path / "t.jsonl", pregunta="../../escapa\n" * 100)
    assert ruta.parent == tmp_path
    assert len(json.loads(ruta.read_text(encoding="utf-8").splitlines()[0])["pregunta"]) <= 500


def test_la_aplicacion_escribe_una_traza_por_analisis_en_la_carpeta_pedida(contexto, tmp_path):
    cliente = ClienteGuionado([RespuestaLLM("Sin cifras.", (), 1, 1, 0.1)])
    httpd = construir_aplicacion(contexto, cliente, None, nombre_modelo="m", puerto=0, carpeta_trazas=tmp_path / "t")
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        import http.client

        conexion = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
        conexion.request(
            "POST", "/api/analisis", json.dumps({"pregunta": "hola"}), {"Content-Type": "application/json"}
        )
        id_ = json.loads(conexion.getresponse().read())["id"]
        fin = time.monotonic() + 10
        while time.monotonic() < fin:
            conexion = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
            conexion.request("GET", f"/api/analisis/{id_}")
            if json.loads(conexion.getresponse().read())["estado"] != "en_curso":
                break
            time.sleep(0.05)
        archivos = list((tmp_path / "t").glob("*.jsonl"))
        assert len(archivos) == 1 and archivos[0].name.endswith(".jsonl")
    finally:
        httpd.shutdown()
        httpd.server_close()


# --- configuración ---------------------------------------------------------------------------------------------------


def test_la_configuracion_acepta_tarifa_banco_calendario_horario_y_lectura(tmp_path):
    cfg = cargar_configuracion(
        escribir(
            tmp_path,
            {
                "tarifa": TARIFA,
                "capacidad_kvar": {"S1 General": 140},
                "punto_facturacion": "S1 General",
                "horario_cerrado": [23, 7.5],
                "feriados": ["2026-10-08", "2026-12-08"],
                "lectura": {"separador": ";", "dayfirst": True},
            },
        )
    )
    assert isinstance(cfg["tarifa"], Tarifa) and cfg["tarifa"].precio_kvarh == 0.05
    assert cfg["capacidad_kvar"] == {"S1 General": 140.0} and cfg["punto_facturacion"] == "S1 General"
    assert cfg["horario_cerrado"] == (23.0, 7.5)
    assert cfg["calendario"].feriados == ("2026-10-08", "2026-12-08")
    assert cfg["lectura"] == {"separador": ";", "dayfirst": True}


@pytest.mark.parametrize(
    "malo",
    [
        {"tarifa": {"precio_kwh_punta": -1}},
        {"tarifa": "gratis"},
        {"capacidad_kvar": {"A": "mucho"}},
        {"capacidad_kvar": {"A": -3}},
        {"horario_cerrado": [23]},
        {"horario_cerrado": [23, 30]},
        {"feriados": ["8 de octubre"]},
        {"feriados": "2026-10-08"},
        {"lectura": {"opcion_inventada": 1}},
        {"lectura": "x"},
        {"punto_facturacion": 5},
    ],
)
def test_una_configuracion_con_valores_malos_da_error_accionable(tmp_path, malo):
    with pytest.raises(ErrorDatos) as e:
        cargar_configuracion(escribir(tmp_path, malo))
    assert "FIX" in str(e.value)


def test_la_configuracion_completa_arma_un_contexto_con_tarifa_y_calendario(tmp_path, contexto):
    cfg = cargar_configuracion(escribir(tmp_path, {"tarifa": TARIFA, "feriados": ["2026-05-01"], "nombre": "X"}))
    lectura = cfg.pop("lectura", None)
    ctx = ContextoLocal(contexto.df, contexto.reporte, **cfg)
    assert ctx.tarifa is not None and ctx.calendario.feriados == ("2026-05-01",) and lectura is None


# --- arranque ---------------------------------------------------------------------------------------------------------


class _Falso:
    server_address = ("127.0.0.1", 1)

    def serve_forever(self):
        raise KeyboardInterrupt

    def server_close(self):
        pass


def test_se_avisa_cuando_los_datos_del_local_van_a_un_modelo_que_no_es_local(monkeypatch, capsys):
    monkeypatch.setenv("AGENTE_LLM_URL", "https://usuario:clave@api.ejemplo.com/v1")
    monkeypatch.setattr(arranque, "construir_aplicacion", lambda *a, **k: _Falso())
    assert arranque.main(["--demo"]) == 0
    salida = capsys.readouterr()
    texto = salida.out + salida.err
    assert "api.ejemplo.com" in texto and "AVISO" in texto and "clave" not in texto and "usuario" not in texto


def test_con_un_modelo_local_no_hay_aviso(monkeypatch, capsys):
    monkeypatch.setenv("AGENTE_LLM_URL", "http://127.0.0.1:8100/v1")
    monkeypatch.setattr(arranque, "construir_aplicacion", lambda *a, **k: _Falso())
    arranque.main(["--demo"])
    assert "AVISO" not in capsys.readouterr().out


def test_el_revisor_usa_su_propio_modelo_si_se_configura(monkeypatch):
    recibido = {}

    def falso(contexto, cliente, revisor, nombre_modelo, **kwargs):
        recibido.update(cliente=cliente, revisor=revisor, kwargs=kwargs)
        return _Falso()

    monkeypatch.setenv("AGENTE_LLM_MODELO", "escritor")
    monkeypatch.setenv("AGENTE_REVISOR_MODELO", "otro-modelo")
    monkeypatch.setattr(arranque, "construir_aplicacion", falso)
    arranque.main(["--demo", "--trazas", "salidas/trazas"])
    assert recibido["cliente"].modelo == "escritor" and recibido["revisor"].modelo == "otro-modelo"
    assert str(recibido["kwargs"]["carpeta_trazas"]).replace("\\", "/") == "salidas/trazas"
