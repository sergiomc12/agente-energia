"""Flujo completo: agente, verificador de cifras, revisor independiente y rondas de corrección."""

import json

from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.flujo import analizar
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
from agente_energia.agente.registro import Herramienta, Registro
from agente_energia.agente.revisor import CRITERIOS


def texto(t: str, tokens=(10, 5)) -> RespuestaLLM:
    return RespuestaLLM(t, (), tokens[0], tokens[1], 0.5)


def llamar(id_: str, nombre: str, argumentos: dict) -> RespuestaLLM:
    return RespuestaLLM("", (LlamadaHerramienta(id_, nombre, argumentos),), 10, 5, 0.5)


def evaluacion(puntaje=2, observaciones=("Bien.",)) -> RespuestaLLM:
    datos = {c: puntaje for c in CRITERIOS} | {"observaciones": list(observaciones)}
    return RespuestaLLM(json.dumps(datos), (), 100, 20, 0.3)


def registro() -> Registro:
    esquema = {"type": "object", "properties": {"mes": {"type": "string"}}, "required": ["mes"]}
    return Registro([Herramienta("ahorro", "Ahorro del mes.", esquema, lambda mes: {"soles_mes": 1090.0, "mes": mes})])


BUENO = "Ahorra S/ 1090 al mes."
INVENTADO = "Ahorra S/ 9999 al mes."


def escritor(*finales: str) -> ClienteGuionado:
    primera = [llamar("c1", "ahorro", {"mes": "2026-04"})]
    return ClienteGuionado(primera + [texto(t) for t in finales])


def test_camino_feliz_aprobado_sin_correcciones():
    r = analizar(escritor(BUENO), registro(), "¿Cuánto ahorro?", revisor=ClienteGuionado([evaluacion(2)]))
    assert r.aprobado and r.texto == BUENO
    assert r.correcciones == 0
    assert r.veredicto is not None and r.veredicto.aprobado
    assert r.verificacion.aprobado and r.verificacion.hay_cifras
    assert len(r.traza) == 1


def test_cifra_inventada_dispara_una_correccion_y_se_aprueba_al_corregir():
    cliente = escritor(INVENTADO, BUENO)
    r = analizar(cliente, registro(), "¿Cuánto ahorro?", revisor=ClienteGuionado([evaluacion(2)]))
    assert r.aprobado and r.texto == BUENO and r.correcciones == 1
    mensaje_de_correccion = cliente.pedidos[2][0][-1]
    assert mensaje_de_correccion["role"] == "user" and "S/ 9999" in mensaje_de_correccion["content"]


def test_la_cifra_inventada_no_llega_al_revisor_hasta_que_se_corrige():
    revisor = ClienteGuionado([evaluacion(2)])
    analizar(escritor(INVENTADO, BUENO), registro(), "q", revisor=revisor)
    assert len(revisor.pedidos) == 1  # solo se revisa el texto ya corregido
    assert BUENO in revisor.pedidos[0][0][1]["content"]


def test_si_la_cifra_persiste_tras_las_correcciones_no_se_aprueba_y_se_advierte():
    r = analizar(
        escritor(INVENTADO, INVENTADO), registro(), "q", revisor=ClienteGuionado([evaluacion(2)]), max_correcciones=1
    )
    assert not r.aprobado and r.correcciones == 1
    assert not r.verificacion.aprobado
    assert any("S/ 9999" in a for a in r.advertencias)


def test_el_revisor_rechaza_y_sus_observaciones_guian_la_correccion():
    cliente = escritor("Texto flojo S/ 1090.", BUENO)
    revisor = ClienteGuionado([evaluacion(0, ("Falta decir qué hacer.",)), evaluacion(2)])
    r = analizar(cliente, registro(), "q", revisor=revisor)
    assert r.aprobado and r.correcciones == 1
    assert "Falta decir qué hacer." in cliente.pedidos[2][0][-1]["content"]


def test_si_el_revisor_sigue_rechazando_se_devuelve_el_informe_sin_aprobar():
    cliente = escritor("Flojo S/ 1090.", "Sigue flojo S/ 1090.")
    revisor = ClienteGuionado([evaluacion(0), evaluacion(0)])
    r = analizar(cliente, registro(), "q", revisor=revisor, max_correcciones=1)
    assert not r.aprobado and r.texto == "Sigue flojo S/ 1090."
    assert r.veredicto is not None and not r.veredicto.aprobado


def test_sin_correcciones_permitidas_no_se_reintenta():
    r = analizar(escritor(INVENTADO), registro(), "q", revisor=ClienteGuionado([evaluacion(2)]), max_correcciones=0)
    assert r.correcciones == 0 and not r.aprobado


def test_sin_revisor_se_decide_solo_con_el_verificador_y_se_avisa():
    r = analizar(escritor(BUENO), registro(), "q", revisor=None)
    assert r.aprobado and r.veredicto is None
    assert any("revisor" in a.lower() for a in r.advertencias)


def test_un_revisor_no_disponible_no_aprueba_y_se_advierte():
    r = analizar(escritor(BUENO), registro(), "q", revisor=ClienteGuionado([]))
    assert not r.aprobado
    assert r.veredicto is not None and not r.veredicto.valido
    assert any("revisor" in a.lower() for a in r.advertencias)


def test_la_traza_se_concatena_y_se_renumera_entre_rondas():
    cliente = ClienteGuionado(
        [
            llamar("c1", "ahorro", {"mes": "2026-04"}),
            texto(INVENTADO),
            llamar("c2", "ahorro", {"mes": "2026-05"}),
            texto("Ahorra S/ 1090 en mayo."),
        ]
    )
    r = analizar(cliente, registro(), "q", revisor=ClienteGuionado([evaluacion(2)]))
    assert [p.indice for p in r.traza] == [1, 2]
    assert [p.argumentos["mes"] for p in r.traza] == ["2026-04", "2026-05"]


def test_los_tokens_suman_agente_correcciones_y_revisor():
    r = analizar(escritor(INVENTADO, BUENO), registro(), "q", revisor=ClienteGuionado([evaluacion(2)]))
    assert r.tokens_entrada == 10 + 10 + 10 + 100  # tres rondas del agente + el revisor
    assert r.tokens_salida == 5 + 5 + 5 + 20


def test_las_cifras_de_la_pregunta_cuentan_como_respaldo():
    r = analizar(
        escritor("Con tu tope de S/ 500 sí alcanza: ahorra S/ 1090."),
        registro(),
        "Mi tope es S/ 500.",
        revisor=ClienteGuionado([evaluacion(2)]),
    )
    assert r.verificacion.aprobado


def test_un_informe_sin_cifras_avisa_que_no_hay_nada_que_verificar():
    r = analizar(escritor("No se pudo determinar nada."), registro(), "q", revisor=ClienteGuionado([evaluacion(2)]))
    assert any("cifras" in a.lower() for a in r.advertencias)


def test_se_informa_si_el_agente_agoto_sus_presupuestos():
    cliente = ClienteGuionado([llamar("c1", "ahorro", {"mes": "2026-04"}), texto("Parcial.")])
    r = analizar(cliente, registro(), "q", revisor=None, max_rondas=1)
    assert r.terminado_por == "presupuesto_rondas"
    assert any("presupuesto" in a.lower() for a in r.advertencias)


def test_los_resultados_exponen_el_costo_y_el_tiempo():
    r = analizar(escritor(BUENO), registro(), "q", revisor=ClienteGuionado([evaluacion(2)]))
    assert r.segundos >= 0 and r.segundos_modelo > 0


def _registro_con_hallazgo() -> Registro:
    hallazgo = {"tipo": "lectura_imposible", "punto": "S1 Alumbrado 1", "severidad": "alta", "explicacion": "x"}
    esquema = {"type": "object", "properties": {}}
    return Registro([Herramienta("calidad", "Calidad.", esquema, lambda: {"lecturas_imposibles": [hallazgo]})])


def test_un_hallazgo_grave_omitido_dispara_una_correccion_que_lo_nombra():
    cliente = ClienteGuionado(
        [llamar("c1", "calidad", {}), texto("Todo bien."), texto("Corregir S1 Alumbrado 1: lectura imposible.")]
    )
    r = analizar(cliente, _registro_con_hallazgo(), "q", revisor=ClienteGuionado([evaluacion(2)]))
    assert r.aprobado and r.correcciones == 1
    assert "S1 Alumbrado 1" in cliente.pedidos[2][0][-1]["content"]


def test_si_persiste_la_omision_se_advierte_y_no_se_aprueba():
    cliente = ClienteGuionado([llamar("c1", "calidad", {}), texto("Todo bien."), texto("Sigo sin decirlo.")])
    r = analizar(cliente, _registro_con_hallazgo(), "q", revisor=ClienteGuionado([evaluacion(2)]), max_correcciones=1)
    assert not r.aprobado
    assert any("S1 Alumbrado 1" in a for a in r.advertencias)


def test_el_observador_ve_las_fases_y_los_pasos_en_orden():
    eventos = []
    cliente = escritor(INVENTADO, BUENO)
    analizar(
        cliente,
        registro(),
        "q",
        revisor=ClienteGuionado([evaluacion(2)]),
        observador=lambda tipo, dato: eventos.append((tipo, getattr(dato, "herramienta", dato))),
    )
    assert eventos == [
        ("fase", "consultando"),
        ("paso", "ahorro"),
        ("fase", "verificando"),
        ("fase", "corrigiendo"),
        ("fase", "verificando"),
        ("fase", "revisando"),
        ("fase", "listo"),
    ]
