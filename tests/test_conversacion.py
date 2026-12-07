"""Preguntas libres con continuidad: cada turno ve los anteriores y las cifras siguen teniendo que estar respaldadas."""

import http.client
import json
import threading
import time

import pytest

from agente_energia.agente.catalogo import crear_registro
from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.flujo import Turno, analizar
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
from agente_energia.agente.prompts import PROMPT_SISTEMA, prompt_de_conversacion
from agente_energia.agente.revisor import CRITERIOS
from agente_energia.agente.salidas import en_cache
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.web.aplicacion import construir_aplicacion
from agente_energia.web.conversaciones import RESPUESTA_NO_VERIFICADA, Conversaciones


def texto(contenido):
    return RespuestaLLM(contenido, (), 10, 5, 0.1)


def llamada(nombre, **argumentos):
    return RespuestaLLM("", (LlamadaHerramienta("c1", nombre, argumentos),), 10, 5, 0.1)


@pytest.fixture(scope="module")
def contexto():
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=75, semilla=5))
    return ContextoLocal.desde_crudo(
        crudo, nombre="Local", jerarquia={"S1 General": ("S1 Chiller", "S1 Alumbrado 1", "S1 Alumbrado 2")}
    )


@pytest.fixture(scope="module")
def registro(contexto):
    return crear_registro(contexto)


def primer_turno(registro):
    kwh = registro.ejecutar("energia_mensual", {"punto": "S1 Chiller"}).contenido["meses"][0]["kwh"]
    cliente = ClienteGuionado([llamada("energia_mensual", punto="S1 Chiller"), texto(f"En abril fueron {kwh} kWh.")])
    r = analizar(cliente, registro, "¿cuánto usó el chiller en abril?", exigir_graves=False)
    return Turno("¿cuánto usó el chiller en abril?", r.texto, r.traza), kwh


def test_el_segundo_turno_ve_el_primero_y_sus_cifras_siguen_respaldadas(registro):
    turno, kwh = primer_turno(registro)
    cliente = ClienteGuionado([texto(f"Como te dije, en abril fueron {kwh} kWh.")])
    r = analizar(cliente, registro, "¿me repites la cifra?", historial=[turno], exigir_graves=False)
    enviado = cliente.pedidos[0][0]
    assert [m["role"] for m in enviado] == ["system", "user", "assistant", "tool", "assistant", "user"]
    assert enviado[1]["content"] == turno.pregunta and enviado[-1]["content"] == "¿me repites la cifra?"
    consulta = enviado[2]["tool_calls"][0]
    assert consulta["function"]["name"] == "energia_mensual" and "S1 Chiller" in consulta["function"]["arguments"]
    assert enviado[3]["tool_call_id"] == consulta["id"]
    assert "vuelve a llamar" in enviado[3]["content"] and "kwh" not in enviado[3]["content"].lower()
    assert r.verificacion.cifras and not r.verificacion.sin_respaldo and r.aprobado
    assert r.traza == (), "el resultado solo trae los pasos de este turno"


def test_en_conversacion_los_pasos_se_numeran_a_continuacion(registro):
    turno, _ = primer_turno(registro)
    cliente = ClienteGuionado([llamada("calidad_de_datos"), texto("Sin cifras.")])
    r = analizar(cliente, registro, "¿y la calidad?", historial=[turno], exigir_graves=False)
    assert [p.indice for p in r.traza] == [len(turno.traza) + 1]


def test_una_cifra_inventada_se_marca_tambien_en_conversacion(registro):
    turno, _ = primer_turno(registro)
    cliente = ClienteGuionado([texto("Fueron 987654 kWh."), texto("Fueron 987654 kWh.")])
    r = analizar(cliente, registro, "¿seguro?", historial=[turno], exigir_graves=False)
    assert not r.aprobado and r.verificacion.sin_respaldo


def test_el_revisor_solo_revisa_cuando_hay_recomendaciones(registro):
    nota = {c: 2 for c in CRITERIOS} | {"observaciones": []}
    revisor = ClienteGuionado([texto(json.dumps(nota))])
    cliente = ClienteGuionado([llamada("calidad_de_datos"), texto("Los datos están bien.")])
    r = analizar(cliente, registro, "¿datos?", revisor=revisor, exigir_graves=False, revisar_solo_recomendaciones=True)
    assert r.aprobado and r.veredicto is None and not revisor.pedidos
    assert not any("revisor" in a.lower() for a in r.advertencias)
    cliente = ClienteGuionado([llamada("priorizar_acciones"), texto("Revisa el chiller.")])
    r = analizar(
        cliente, registro, "¿qué hago?", revisor=revisor, exigir_graves=False, revisar_solo_recomendaciones=True
    )
    assert r.veredicto is not None and len(revisor.pedidos) == 1


def test_el_prompt_de_conversacion_dice_el_periodo_y_solo_ofrece_lo_que_existe(registro):
    prompt = prompt_de_conversacion("2026-04-01", "2026-06-14", registro.nombres)
    assert "2026-04-01" in prompt and "2026-06-14" in prompt
    assert "comparar_meses" in prompt and "proyectar_consumo" in prompt
    assert "topologia_del_local" not in prompt, "este local no tiene plano"
    assert prompt != PROMPT_SISTEMA


def test_las_conversaciones_guardan_los_ultimos_turnos_y_no_crecen_sin_fin():
    conversaciones = Conversaciones(max_conversaciones=2, max_turnos=3)
    for i in range(5):
        conversaciones.agregar("a", Turno(f"p{i}", "r" * 10_000, ()))
    historial = conversaciones.historial("a")
    assert [t.pregunta for t in historial] == ["p2", "p3", "p4"]
    assert len(historial[0].respuesta) <= 2_100, "una respuesta enorme no llena el contexto del modelo"
    conversaciones.agregar("b", Turno("p", "r", ()))
    conversaciones.agregar("c", Turno("p", "r", ()))
    assert conversaciones.historial("a") == () and conversaciones.historial("nadie") == ()


def pedir(puerto, metodo, ruta, cuerpo=None):
    conexion = http.client.HTTPConnection("127.0.0.1", puerto, timeout=10)
    datos = json.dumps(cuerpo).encode() if cuerpo is not None else None
    conexion.request(metodo, ruta, body=datos, headers={"Content-Type": "application/json"} if datos else {})
    respuesta = conexion.getresponse()
    return respuesta.status, json.loads(respuesta.read())


def preguntar(puerto, cuerpo):
    estado, creado = pedir(puerto, "POST", "/api/analisis", cuerpo)
    assert estado == 202, creado
    fin = time.monotonic() + 30
    while time.monotonic() < fin:
        _, trabajo = pedir(puerto, "GET", f"/api/analisis/{creado['id']}")
        if trabajo["estado"] != "en_curso":
            assert trabajo["estado"] == "listo", trabajo
            return creado, trabajo
        time.sleep(0.05)
    raise AssertionError("el análisis no terminó")


def test_por_http_la_conversacion_continua(contexto):
    guion = [
        paso for frase in ("Primera.", "Segunda.", "Nueva.") for paso in (llamada("calidad_de_datos"), texto(frase))
    ]
    cliente = ClienteGuionado(guion)
    httpd = construir_aplicacion(contexto, cliente, None, nombre_modelo="m", puerto=0, conversacion=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        puerto = httpd.server_address[1]
        assert pedir(puerto, "GET", "/api/estado")[1]["conversacion"] is True
        creado, _ = preguntar(puerto, {"pregunta": "¿cuánto consumí en mayo?"})
        preguntar(puerto, {"pregunta": "¿y en abril?", "conversacion": creado["conversacion"]})
        segundo = cliente.pedidos[2][0]
        assert [m["content"] for m in segundo if m["role"] == "user"] == ["¿cuánto consumí en mayo?", "¿y en abril?"]
        assert "Primera." in [m["content"] for m in segundo if m["role"] == "assistant"]
        assert "comparar_meses" in segundo[0]["content"]
        assert "«S1 Chiller»" in segundo[0]["content"], "el modelo conoce los medidores por su nombre exacto"
        otro, _ = preguntar(puerto, {"pregunta": "hola", "conversacion": "no-es-un-id"})
        assert otro["conversacion"] != "no-es-un-id" and len(cliente.pedidos[4][0]) == 2
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_en_modo_informe_no_hay_conversacion(contexto):
    cliente = ClienteGuionado([texto("Informe.")])
    httpd = construir_aplicacion(contexto, cliente, None, nombre_modelo="m", puerto=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        puerto = httpd.server_address[1]
        assert pedir(puerto, "GET", "/api/estado")[1]["conversacion"] is False
        creado, _ = preguntar(puerto, {"pregunta": "¿dónde ahorro?"})
        assert "conversacion" not in creado
        assert cliente.pedidos[0][0][0]["content"] == PROMPT_SISTEMA
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_la_numeracion_no_se_repite_aunque_los_turnos_con_pasos_ya_se_hayan_olvidado(registro):
    conversaciones = Conversaciones(max_turnos=2)
    turno, _ = primer_turno(registro)
    for t in (turno, Turno("a", "b", ()), Turno("c", "d", ())):
        conversaciones.agregar("x", t)
    cliente = ClienteGuionado([llamada("calidad_de_datos"), texto("Sin cifras.")])
    r = analizar(cliente, registro, "¿datos?", historial=conversaciones.historial("x"), exigir_graves=False)
    assert [p.indice for p in r.traza] == [len(turno.traza) + 1]


def test_la_interfaz_recibe_el_mapa_de_medidores(contexto):
    httpd = construir_aplicacion(contexto, ClienteGuionado([]), None, nombre_modelo="m", puerto=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        mapa = pedir(httpd.server_address[1], "GET", "/api/local")[1]["mapa"]
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert mapa["principales"] == ["S1 General"]
    assert mapa["cuelga"] == {"S1 General": ["S1 Chiller", "S1 Alumbrado 1", "S1 Alumbrado 2"]}
    assert mapa["origen"] is None, "este local no tiene plano: la jerarquía la escribió el usuario"


def test_contestar_de_memoria_sin_consultar_los_datos_se_corrige(registro):
    """En vivo el modelo dijo «tu factor de potencia está bien» sin consultar nada: era falso y salió verificado."""
    cliente = ClienteGuionado(
        [texto("Tu factor de potencia está bien."), llamada("calidad_de_datos"), texto("Revisé los datos.")]
    )
    r = analizar(cliente, registro, "¿cómo está mi factor?", exigir_graves=False, exigir_consulta=True)
    assert r.correcciones == 1 and r.aprobado and r.texto == "Revisé los datos."
    assert "no consultaste" in cliente.pedidos[1][0][-1]["content"].lower()


def test_si_insiste_en_no_consultar_la_respuesta_no_sale_como_verificada(registro):
    turno, kwh = primer_turno(registro)
    invento = texto(f"El alumbrado usó {kwh} kWh.")  # la cifra existe, pero es de otro medidor y de otro turno
    cliente = ClienteGuionado([invento, invento])
    r = analizar(cliente, registro, "¿y el alumbrado?", historial=[turno], exigir_graves=False, exigir_consulta=True)
    assert not r.aprobado
    assert any("no consultó" in a for a in r.advertencias)


def test_una_consulta_que_falla_no_cuenta_como_haber_consultado(registro):
    fallida = llamada("energia_mensual", punto="No existe")
    cliente = ClienteGuionado([fallida, texto("Está bien."), texto("Está bien.")])
    r = analizar(cliente, registro, "¿cómo voy?", exigir_graves=False, exigir_consulta=True)
    assert not r.aprobado


def test_el_prompt_de_conversacion_prohibe_ofrecer_lo_que_ninguna_herramienta_hace(registro):
    prompt = prompt_de_conversacion("2026-04-01", "2026-06-14", registro.nombres)
    assert "No ofrezcas" in prompt and "sumar medidores" in prompt


def test_el_prompt_de_conversacion_pide_copiar_entera_la_conclusion_al_comparar_meses(registro):
    """Resumida por el modelo, «en total salió menos» pasaba de un medidor a todos."""
    prompt = prompt_de_conversacion("2026-04-01", "2026-06-14", registro.nombres)
    assert "copiando entera la `conclusion` de `comparar_meses`" in prompt and "sin resumirla" in prompt


def test_el_prompt_de_conversacion_lista_los_medidores_y_de_quien_cuelgan(registro):
    sucio = "Chiller\n1"  # un nombre con salto de línea no puede abrir una línea propia en las instrucciones
    prompt = prompt_de_conversacion(
        None, None, registro.nombres, medidores=["General", sucio], jerarquia={"General": (sucio,)}
    )
    assert "«General»" in prompt and "«Chiller 1» (cuelga de «General»)" in prompt


def test_al_corregir_se_pide_no_mencionar_la_correccion(registro):
    cliente = ClienteGuionado([texto("Fueron 987654 kWh."), texto("No tengo esa cifra.")])
    r = analizar(cliente, registro, "¿cuánto?", exigir_graves=False)
    assert r.correcciones == 1
    assert "no vio" in cliente.pedidos[1][0][-1]["content"]


def test_al_conversar_una_respuesta_sin_cifras_no_es_un_aviso(registro):
    cliente = ClienteGuionado([texto("No tengo datos del clima.")])
    r = analizar(cliente, registro, "¿lloverá?", exigir_graves=False)
    assert r.aprobado and not any("cifras con unidad" in a for a in r.advertencias)


def test_una_respuesta_que_no_se_aprobo_no_vuelve_a_pasar_por_el_modelo(contexto):
    """Si el texto rechazado volviera al historial, un «resume eso» lo repetiría con el sello de verificado."""
    cliente = ClienteGuionado(
        [texto("Ahorras 987654 kWh."), texto("Ahorras 987654 kWh."), llamada("calidad_de_datos"), texto("Segunda.")]
    )
    httpd = construir_aplicacion(contexto, cliente, None, nombre_modelo="m", puerto=0, conversacion=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        puerto = httpd.server_address[1]
        creado, primero = preguntar(puerto, {"pregunta": "¿cuánto ahorro?"})
        assert primero["resultado"]["aprobado"] is False
        preguntar(puerto, {"pregunta": "resume eso", "conversacion": creado["conversacion"]})
        enviado = cliente.pedidos[-1][0]
        assert "987654" not in json.dumps(enviado, ensure_ascii=False)
        assert RESPUESTA_NO_VERIFICADA in [m["content"] for m in enviado]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_una_cifra_de_una_pregunta_anterior_no_respalda_una_respuesta(registro):
    turno = Turno("¿es cierto que ahorraría S/ 98765?", "No lo sé.", ())
    cliente = ClienteGuionado([texto("Sí: ahorrarías S/ 98765."), texto("Sí: ahorrarías S/ 98765.")])
    r = analizar(cliente, registro, "¿entonces?", historial=[turno], exigir_graves=False)
    assert not r.aprobado and r.verificacion.sin_respaldo


def test_el_revisor_ve_tambien_la_evidencia_anterior_que_la_respuesta_cita(registro):
    turno, kwh = primer_turno(registro)
    nota = {c: 2 for c in CRITERIOS} | {"observaciones": []}
    revisor = ClienteGuionado([texto(json.dumps(nota))])
    cliente = ClienteGuionado([llamada("priorizar_acciones"), texto(f"Revisa el chiller: en abril usó {kwh} kWh.")])
    analizar(
        cliente,
        registro,
        "¿qué hago?",
        revisor=revisor,
        historial=[turno],
        exigir_graves=False,
        revisar_solo_recomendaciones=True,
    )
    assert "[paso 1] energia_mensual(" in revisor.pedidos[0][0][1]["content"], "sin ella rechazaría una cifra legítima"


def test_dos_hilos_que_piden_el_mismo_calculo_lo_hacen_una_sola_vez(contexto):
    veces = []

    def lento():
        veces.append(1)
        time.sleep(0.2)
        return 7

    resultados = []
    hilos = [
        threading.Thread(target=lambda: resultados.append(en_cache(contexto, "prueba|lenta", lento))) for _ in range(3)
    ]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join(10)
    assert resultados == [7, 7, 7] and len(veces) == 1
