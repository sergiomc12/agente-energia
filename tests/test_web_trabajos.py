"""Serialización del resultado y gestor de trabajos de la interfaz web: avance en vivo, errores y límites."""

import json
import threading
import time

import pytest

from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.flujo import analizar
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
from agente_energia.agente.registro import Herramienta, Registro
from agente_energia.agente.revisor import CRITERIOS
from agente_energia.web.serializacion import resultado_a_dict
from agente_energia.web.trabajos import ErrorOcupado, GestorDeTrabajos


def texto(t):
    return RespuestaLLM(t, (), 10, 5, 0.5)


def llamar():
    return RespuestaLLM("", (LlamadaHerramienta("c1", "ahorro", {"mes": "2026-04"}),), 10, 5, 0.5)


def evaluacion():
    datos = {c: 2 for c in CRITERIOS} | {"observaciones": ["Bien."]}
    return RespuestaLLM(json.dumps(datos), (), 100, 20, 0.3)


def registro(espera: threading.Event | None = None) -> Registro:
    def ahorro(mes):
        if espera is not None:
            espera.wait(5)
        return {"soles_mes": 1090.0, "mes": mes}

    esquema = {"type": "object", "properties": {"mes": {"type": "string"}}, "required": ["mes"]}
    return Registro([Herramienta("ahorro", "Ahorro.", esquema, ahorro)])


def esperar(gestor, id_, estados=("listo", "error"), limite_s=5.0):
    fin = time.monotonic() + limite_s
    while time.monotonic() < fin:
        trabajo = gestor.consultar(id_)
        if trabajo["estado"] in estados:
            return trabajo
        time.sleep(0.01)
    raise AssertionError(f"el trabajo no llegó a {estados}: {gestor.consultar(id_)}")


def gestor_con(cliente, reg=None, revisor=None, **kwargs) -> GestorDeTrabajos:
    reg = reg or registro()
    return GestorDeTrabajos(
        lambda pregunta, observador: analizar(cliente, reg, pregunta, revisor=revisor, observador=observador),
        **kwargs,
    )


def test_resultado_a_dict_es_json_y_trae_todo_lo_que_la_interfaz_necesita():
    cliente = ClienteGuionado([llamar(), texto("Ahorra S/ 1090 al mes.")])
    r = analizar(cliente, registro(), "¿cuánto?", revisor=ClienteGuionado([evaluacion()]))
    d = resultado_a_dict(r)
    json.dumps(d)
    assert d["texto"] == "Ahorra S/ 1090 al mes." and d["aprobado"] is True
    assert d["traza"][0]["herramienta"] == "ahorro" and d["traza"][0]["resultado"] == {
        "soles_mes": 1090.0,
        "mes": "2026-04",
    }
    assert d["verificacion"]["cifras"][0] == {
        "texto": "S/ 1090",
        "unidad": "soles",
        "respaldada": True,
        "fuente": "ahorro (paso 1)",
        "paso": 1,
    }
    assert d["veredicto"]["aprobado"] is True and d["veredicto"]["puntajes"]["claridad_para_gerente"] == 2
    assert d["costo"]["llamadas"] == 1 and d["costo"]["tokens_entrada"] == 120


def test_resultado_a_dict_sin_revisor_deja_el_veredicto_en_nulo():
    r = analizar(ClienteGuionado([texto("Sin cifras.")]), registro(), "q", revisor=None)
    assert resultado_a_dict(r)["veredicto"] is None


def test_un_trabajo_termina_con_resultado_y_pasos():
    gestor = gestor_con(ClienteGuionado([llamar(), texto("Ahorra S/ 1090.")]), revisor=ClienteGuionado([evaluacion()]))
    id_ = gestor.iniciar("¿cuánto?")
    trabajo = esperar(gestor, id_)
    assert trabajo["estado"] == "listo" and trabajo["fase"] == "listo"
    assert trabajo["resultado"]["aprobado"] is True
    assert [p["herramienta"] for p in trabajo["pasos"]] == ["ahorro"]
    assert trabajo["pregunta"] == "¿cuánto?"


def test_los_pasos_se_ven_mientras_el_trabajo_sigue_en_curso():
    espera = threading.Event()
    gestor = gestor_con(ClienteGuionado([llamar(), texto("ok")]), reg=registro(espera))
    id_ = gestor.iniciar("q")
    trabajo = esperar(gestor, id_, estados=("en_curso",))
    assert trabajo["resultado"] is None and trabajo["fase"] == "consultando"
    espera.set()
    assert esperar(gestor, id_)["estado"] == "listo"


def test_la_fase_cambia_durante_el_trabajo_y_los_pasos_aparecen_antes_del_final():
    vistos = []
    espera = threading.Event()

    def registrar():
        fin = time.monotonic() + 5
        while time.monotonic() < fin:
            t = gestor.consultar(id_)
            vistos.append((t["fase"], len(t["pasos"])))
            if t["estado"] != "en_curso":
                return
            time.sleep(0.005)

    gestor = gestor_con(ClienteGuionado([llamar(), texto("ok")]), reg=registro(espera))
    id_ = gestor.iniciar("q")
    hilo = threading.Thread(target=registrar)
    hilo.start()
    time.sleep(0.1)
    espera.set()
    hilo.join()
    assert any(n == 0 for _, n in vistos) and any(n == 1 for _, n in vistos)
    assert vistos[-1][0] == "listo"


def test_un_error_del_modelo_deja_el_trabajo_en_error_con_mensaje_accionable():
    gestor = gestor_con(ClienteGuionado([]))
    trabajo = esperar(gestor, gestor.iniciar("q"))
    assert trabajo["estado"] == "error" and "FIX" in trabajo["error"]
    assert trabajo["resultado"] is None


def test_un_fallo_inesperado_no_filtra_detalles_internos_pero_si_el_tipo():
    def explota(pregunta, observador):
        raise ZeroDivisionError("detalle interno")

    gestor = GestorDeTrabajos(explota)
    trabajo = esperar(gestor, gestor.iniciar("q"))
    assert trabajo["estado"] == "error" and "ZeroDivisionError" in trabajo["error"]


def test_no_se_aceptan_mas_trabajos_simultaneos_que_el_limite():
    espera = threading.Event()
    gestor = gestor_con(ClienteGuionado([llamar(), texto("ok")]), reg=registro(espera), max_simultaneos=1)
    primero = gestor.iniciar("q")
    esperar(gestor, primero, estados=("en_curso",))
    with pytest.raises(ErrorOcupado) as e:
        gestor.iniciar("otra")
    assert "FIX" in str(e.value)
    espera.set()
    esperar(gestor, primero)
    gestor.iniciar("ahora sí")  # ya hay lugar


def test_consultar_un_id_desconocido_devuelve_none():
    assert GestorDeTrabajos(lambda p, o: None).consultar("no-existe") is None


def test_solo_se_conservan_los_ultimos_trabajos():
    gestor = gestor_con(ClienteGuionado([texto("a"), texto("b"), texto("c")]), max_conservados=2)
    ids = []
    for pregunta in ("1", "2", "3"):
        ids.append(gestor.iniciar(pregunta))
        esperar(gestor, ids[-1])
    assert gestor.consultar(ids[0]) is None
    assert gestor.consultar(ids[2]) is not None


def test_la_pregunta_vacia_o_demasiado_larga_se_rechaza():
    gestor = gestor_con(ClienteGuionado([]))
    for mala in ("", "   ", "x" * 2001):
        with pytest.raises(ValueError):
            gestor.iniciar(mala)


def test_cada_consulta_devuelve_una_copia_independiente():
    gestor = gestor_con(ClienteGuionado([llamar(), texto("ok")]))
    id_ = gestor.iniciar("q")
    trabajo = esperar(gestor, id_)
    trabajo["pasos"].clear()
    assert len(gestor.consultar(id_)["pasos"]) == 1
