"""La portada: el estado del local antes de preguntar, con las mismas cifras que dan las herramientas."""

import http.client
import json
import threading
import time

import pytest

from agente_energia.agente.casete import Casete, ClienteReproductor
from agente_energia.agente.catalogo import crear_registro, resumen_del_local
from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.formato import numero_es
from agente_energia.herramientas.ahorro import Tarifa
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.web.aplicacion import construir_aplicacion
from agente_energia.web.panorama import (
    CALCULANDO,
    NO_DISPONIBLE,
    Panorama,
    _proyeccion,
    _tarjeta_de_ahorro,
    _tarjeta_de_anomalia,
    construir_panorama,
)

# el chiller como «general» del resto: un general que mide menos que lo que cuelga de él, a propósito
JERARQUIA = {"S1 Alumbrado 1": ("S1 General",), "S1 General": ("S1 Chiller",)}


@pytest.fixture(scope="module")
def contexto():
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=75, semilla=5))
    return ContextoLocal.desde_crudo(crudo, nombre="Local", jerarquia=JERARQUIA)


@pytest.fixture(scope="module")
def registro(contexto):
    return crear_registro(contexto)


@pytest.fixture(scope="module")
def portada(contexto, registro):
    return construir_panorama(registro, resumen_del_local(contexto), contexto.jerarquia)


def test_las_cifras_de_cada_medidor_son_las_de_la_herramienta_sin_recalcular(portada, registro):
    mensual = registro.ejecutar("energia_mensual", {}).contenido["meses"]
    assert portada["estado"] == "listo"
    assert portada["meses"] == [m["mes"] for m in mensual]
    por_nombre = {m["nombre"]: m for m in portada["medidores"]}
    assert set(por_nombre) == set(mensual[0]["kwh_por_punto"])
    for nombre, medidor in por_nombre.items():
        assert medidor["kwh"] == [m["kwh_por_punto"].get(nombre) for m in mensual]


def test_cada_medidor_sabe_de_quien_cuelga_y_cuales_son_principales(portada, contexto):
    por_nombre = {m["nombre"]: m for m in portada["medidores"]}
    assert por_nombre["S1 Chiller"]["padre"] == "S1 General"
    assert por_nombre["S1 General"]["padre"] == "S1 Alumbrado 1"
    assert por_nombre["S1 Alumbrado 1"]["padre"] is None
    principales = resumen_del_local(contexto)["medidores_principales"]
    assert [m["nombre"] for m in portada["medidores"] if m["principal"]] == sorted(
        principales, key=list(por_nombre).index
    )
    assert all(
        m["en_unifilar"] == (m["nombre"] in {"S1 Alumbrado 1", "S1 General", "S1 Chiller"}) or m["principal"]
        for m in portada["medidores"]
    )


def test_los_principales_traen_los_dias_con_datos_de_cada_mes(portada, registro):
    principal = next(m for m in portada["medidores"] if m["principal"])
    herramienta = registro.ejecutar("energia_mensual", {"punto": principal["nombre"]}).contenido["meses"]
    assert principal["dias_con_datos"] == [m["dias_con_datos"] for m in herramienta]


def test_un_general_que_mide_de_menos_es_la_primera_tarjeta_y_marca_su_nodo(portada, registro):
    cruce = registro.ejecutar("detectar_anomalias", {}).contenido["inconsistencias_entre_medidores"]
    assert cruce, "los datos de la prueba deben tener un general que mida de menos"
    primera = portada["hallazgos"][0]
    assert primera["tipo"] == "medicion"
    assert primera["punto"] == cruce[0]["punto"]
    assert primera["cifra"] == f"{numero_es(cruce[0]['el_general_marca_de_menos_pct'], 1)} %"
    assert numero_es(cruce[0]["kwh_de_sus_submedidores"]) in primera["detalle"]
    assert portada["alertas"][cruce[0]["punto"]]["nivel"] == "grave"


def test_cada_tarjeta_trae_titulo_cifra_detalle_y_una_pregunta_lista_para_enviar(portada):
    assert portada["hallazgos"]
    for tarjeta in portada["hallazgos"]:
        for clave in ("tipo", "titulo", "cifra", "detalle", "pregunta"):
            assert isinstance(tarjeta[clave], str) and tarjeta[clave].strip(), (clave, tarjeta)
        assert len(tarjeta["pregunta"]) <= 2000


def test_la_proyeccion_copia_las_cifras_de_la_herramienta(portada, registro):
    proyeccion = registro.ejecutar("proyectar_consumo", {}).contenido
    assert portada["proyeccion"]["mes"] == proyeccion["mes_proyectado"]
    esperadas = {m["punto"]: m["kwh_proyectado"] for m in proyeccion["medidores"]}
    assert {m["nombre"]: m["kwh"] for m in portada["proyeccion"]["medidores"]} == esperadas


def test_sin_tarifa_no_inventa_soles(portada):
    assert not any("S/" in t["cifra"] for t in portada["hallazgos"])


def test_con_tarifa_el_ahorro_es_el_de_priorizar_acciones():
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=75, semilla=5))
    tarifa = Tarifa(precio_kwh_punta=0.52, precio_kwh_fuera_punta=0.31, precio_kw_hp_mes=38.0, precio_kvarh=0.05)
    contexto = ContextoLocal.desde_crudo(crudo, nombre="Local", jerarquia=JERARQUIA, tarifa=tarifa)
    registro = crear_registro(contexto)
    acciones = registro.ejecutar("priorizar_acciones", {}).contenido["acciones"]
    portada = construir_panorama(registro, resumen_del_local(contexto), contexto.jerarquia)
    ahorro = next(t for t in portada["hallazgos"] if t["tipo"] == "ahorro")
    primera = acciones[0]
    monto = (primera["ahorro_soles_anio"] or primera["ahorro_soles_evento"])["con_igv"]
    assert ahorro["cifra"] == f"S/ {numero_es(monto)}"
    assert primera["punto"] in ahorro["detalle"] or primera["punto"] == ahorro["punto"]


def test_se_calcula_en_segundo_plano_una_sola_vez():
    soltar, llamadas = threading.Event(), []

    def calcular():
        llamadas.append(1)
        soltar.wait(5)
        return {"estado": "listo"}

    portada = Panorama(calcular)
    assert portada() == CALCULANDO and portada() == CALCULANDO
    soltar.set()
    limite = time.time() + 5
    while portada() == CALCULANDO and time.time() < limite:
        time.sleep(0.01)
    assert portada() == {"estado": "listo"} and llamadas == [1]


def test_un_fallo_al_calcular_no_rompe_la_pagina(capsys):
    def calcular():
        raise RuntimeError("se rompió")

    portada = Panorama(calcular)
    portada()
    limite = time.time() + 5
    while portada() == CALCULANDO and time.time() < limite:
        time.sleep(0.01)
    assert portada() == NO_DISPONIBLE
    error = capsys.readouterr().err
    assert "ERROR:" in error and "WHY:" in error and "FIX:" in error


def test_la_aplicacion_sirve_la_portada_en_su_ruta(contexto):
    httpd = construir_aplicacion(contexto, ClienteGuionado([]), None, nombre_modelo="m", puerto=0, conversacion=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        limite, cuerpo = time.time() + 60, CALCULANDO
        while cuerpo == CALCULANDO and time.time() < limite:
            conexion = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
            conexion.request("GET", "/api/panorama")
            respuesta = conexion.getresponse()
            assert respuesta.status == 200
            cuerpo = json.loads(respuesta.read())
            conexion.close()
            time.sleep(0.05)
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert cuerpo["estado"] == "listo" and cuerpo["medidores"] and cuerpo["hallazgos"]


def test_con_pocos_dias_no_hay_rango_pero_la_portada_sigue_entera():
    """Sin un mes anterior con el que medir el error la proyección no trae mínimo ni máximo."""
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=40, semilla=3))
    contexto = ContextoLocal.desde_crudo(crudo, nombre="Local", jerarquia=JERARQUIA)
    registro = crear_registro(contexto)
    medidores = registro.ejecutar("proyectar_consumo", {}).contenido["medidores"]
    assert any("sin_rango" in m for m in medidores), "los datos de la prueba deben quedarse sin rango"
    portada = construir_panorama(registro, resumen_del_local(contexto), contexto.jerarquia)
    assert portada["estado"] == "listo"
    tarjeta = next(t for t in portada["hallazgos"] if t["tipo"] == "proyeccion")
    assert "entre" not in tarjeta["detalle"] and "sin rango" in tarjeta["detalle"].lower()
    assert any(m["minimo"] is None for m in portada["proyeccion"]["medidores"])


def test_sin_monto_no_es_lo_mismo_que_sin_tarifa():
    accion = {
        "punto": "A",
        "tipo": "x",
        "que_hacer": "Revisar.",
        "ahorro_soles_anio": None,
        "ahorro_soles_evento": None,
    }
    assert _tarjeta_de_ahorro({"sin_tarifa": False, "acciones": [accion]})["cifra"] == "Sin monto"
    assert _tarjeta_de_ahorro({"sin_tarifa": True, "acciones": [accion]})["cifra"] == "Sin tarifa"


def test_un_nombre_con_espacios_dobles_no_pierde_su_estimado_ni_su_monto():
    """Las acciones y la proyección devuelven el nombre en una línea; los medidores, tal como vienen en los datos."""
    proyeccion = {
        "mes_proyectado": "2026-10",
        "medidores": [{"punto": "Tablero A (Piso 1)", "kwh_proyectado": 10.0}],
    }
    assert _proyeccion(proyeccion, ["Tablero A  (Piso 1)"])["medidores"][0]["nombre"] == "Tablero A  (Piso 1)"
    hallazgo = {
        "punto": "Tablero A  (Piso 1)",
        "inicio": "2026-05-12 00:00",
        "fin": "2026-05-20 00:00",
        "severidad": "alta",
        "explicacion": "x",
    }
    accion = {"punto": "Tablero A (Piso 1)", "inicio": "2026-05-12 00:00", "ahorro_soles_evento": {"con_igv": 100.0}}
    assert "S/ 100" in _tarjeta_de_anomalia([hallazgo], {"acciones": [accion]})["alcance"]


def test_con_respuestas_grabadas_no_hay_portada(contexto, tmp_path):
    """Una grabación solo responde lo grabado: las preguntas de la portada darían error."""
    reproductor = ClienteReproductor(Casete(tmp_path / "grabacion.json", "m", {}, sinteticos=True))
    httpd = construir_aplicacion(contexto, reproductor, None, nombre_modelo="m", puerto=0)
    try:
        assert httpd.panorama() == NO_DISPONIBLE
    finally:
        httpd.server_close()


@pytest.fixture(scope="module")
def con_plano():
    """El local de demostración: sintético, con plano unifilar y tarifa."""
    from agente_energia.web.__main__ import contexto_demo

    contexto = contexto_demo()
    registro = crear_registro(contexto)
    return registro, construir_panorama(registro, resumen_del_local(contexto), contexto.jerarquia)


def test_cada_medidor_trae_su_reparto_en_punta_y_su_demanda_maxima(con_plano):
    registro, portada = con_plano
    for medidor in portada["medidores"]:
        meses = registro.ejecutar("energia_mensual", {"punto": medidor["nombre"]}).contenido["meses"]
        assert medidor["kwh_en_punta"] == [m["kwh_en_punta"] for m in meses]
        assert medidor["kwh_fuera_de_punta"] == [m["kwh_fuera_de_punta"] for m in meses]
        assert medidor["pct_en_punta"] == [m["pct_en_punta"] for m in meses]
        assert medidor["dias_con_datos"] == [m["dias_con_datos"] for m in meses]
        demanda = registro.ejecutar("demanda_maxima", {"punto": medidor["nombre"]}).contenido
        assert medidor["demanda_maxima"]["kw"] == demanda["demanda_maxima_kw"]
        assert medidor["demanda_maxima"]["cuando"] == demanda["intervalo_termina"]


def test_los_medidores_que_estan_en_el_plano_traen_sus_datos_de_diseno(con_plano):
    registro, portada = con_plano
    topologia = registro.ejecutar("topologia_del_local", {}).contenido
    filas = {t["punto_de_medicion"]: t for t in topologia["tableros"] if t["punto_de_medicion"]}
    assert filas, "el plano de demostración debe tener tableros con medidor"
    por_nombre = {m["nombre"]: m for m in portada["medidores"]}
    for punto, fila in filas.items():
        plano = por_nombre[punto]["plano"]
        for clave in ("tablero", "cuelga_de", "potencia_instalada_kw", "proteccion_a", "factor_de_demanda_pct"):
            assert plano[clave] == fila[clave], (punto, clave)
    assert all(m["plano"] is None for m in portada["medidores"] if m["nombre"] not in filas)
    assert portada["plano"]["bancos_condensadores"] == topologia["bancos_condensadores"]
    assert portada["plano"]["relaciones_tc_primario_a"] == topologia["relaciones_tc_primario_a"]
    assert portada["plano"]["origen"] == topologia["origen"]


def test_sin_plano_no_hay_datos_de_diseno(portada):
    assert portada["plano"] is None
    assert all(m["plano"] is None for m in portada["medidores"])
