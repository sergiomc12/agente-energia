"""Casete: grabar las respuestas de un modelo y reproducirlas sin modelo, con las herramientas corriendo de verdad."""

import json
import threading

import pytest

from agente_energia.agente.casete import Casete, ClienteGrabador, ClienteReproductor, clave_del_pedido
from agente_energia.agente.cliente import ClienteGuionado, ErrorModelo
from agente_energia.agente.flujo import analizar
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
from agente_energia.agente.registro import Herramienta, Registro
from agente_energia.agente.revisor import CRITERIOS

BUENO = "Ahorra S/ 1090 al mes."


def texto(t: str) -> RespuestaLLM:
    return RespuestaLLM(t, (), 10, 5, 0.5)


def llamar(id_: str, nombre: str, argumentos: dict) -> RespuestaLLM:
    return RespuestaLLM("", (LlamadaHerramienta(id_, nombre, argumentos),), 12, 6, 0.4)


def evaluacion() -> RespuestaLLM:
    datos = {c: 2 for c in CRITERIOS} | {"observaciones": ["Bien."]}
    return RespuestaLLM(json.dumps(datos), (), 100, 20, 0.3)


def registro() -> Registro:
    esquema = {"type": "object", "properties": {"mes": {"type": "string"}}, "required": ["mes"]}
    return Registro([Herramienta("ahorro", "Ahorro del mes.", esquema, lambda mes: {"soles_mes": 1090.0, "mes": mes})])


def _pedido(pregunta: str, resultado_herramienta: str = "{}", turnos_asistente: int = 0) -> list[dict]:
    mensajes = [{"role": "system", "content": "eres un analista"}, {"role": "user", "content": pregunta}]
    for i in range(turnos_asistente):
        mensajes += [
            {"role": "assistant", "content": None, "tool_calls": [{"id": f"c{i}"}]},
            {"role": "tool", "tool_call_id": f"c{i}", "content": resultado_herramienta},
        ]
    return mensajes


# --- la clave de un pedido ------------------------------------------------------------------------------------


def test_la_clave_no_depende_de_lo_que_devolvieron_las_herramientas():
    a = clave_del_pedido(_pedido("¿Cuánto ahorro?", '{"soles": 1090.0}', turnos_asistente=1))
    b = clave_del_pedido(_pedido("¿Cuánto ahorro?", '{"soles": 1089.9999999}', turnos_asistente=1))
    assert a == b


def test_la_clave_distingue_la_pregunta_el_turno_y_quien_pregunta():
    base = clave_del_pedido(_pedido("¿Cuánto ahorro?"))
    assert base != clave_del_pedido(_pedido("¿Qué anomalías hay?"))
    assert base != clave_del_pedido(_pedido("¿Cuánto ahorro?", turnos_asistente=1))
    otro_sistema = _pedido("¿Cuánto ahorro?")
    otro_sistema[0] = {"role": "system", "content": "eres un revisor"}
    assert base != clave_del_pedido(otro_sistema)


def test_la_clave_ignora_el_delimitador_aleatorio_de_los_datos_del_revisor():
    def pedido_del_revisor(marca: str) -> list[dict]:
        cuerpo = f"Pregunta: ¿Cuánto ahorro?\n<<<DATOS {marca}>>>\nInforme: {BUENO}\n<<<FIN DATOS {marca}>>>"
        return [{"role": "system", "content": "eres un revisor"}, {"role": "user", "content": cuerpo}]

    assert clave_del_pedido(pedido_del_revisor("65c76af4")) == clave_del_pedido(pedido_del_revisor("372846de"))
    otro_informe = pedido_del_revisor("65c76af4")
    otro_informe[1] = {"role": "user", "content": otro_informe[1]["content"].replace(BUENO, "Ahorra S/ 5 al mes.")}
    assert clave_del_pedido(otro_informe) != clave_del_pedido(pedido_del_revisor("372846de"))


def test_un_contenido_que_no_es_texto_no_colisiona_con_uno_vacio():
    partes = [{"type": "text", "text": "hola"}]
    con_partes = clave_del_pedido([{"role": "user", "content": partes}])
    assert con_partes != clave_del_pedido([{"role": "user", "content": ""}])
    assert con_partes == clave_del_pedido([{"role": "user", "content": [{"type": "text", "text": "hola"}]}])


# --- grabar y reproducir --------------------------------------------------------------------------------------


def _grabar_un_analisis(ruta):
    casete = Casete.abrir(ruta)
    escritor = ClienteGrabador(ClienteGuionado([llamar("c1", "ahorro", {"mes": "2026-04"}), texto(BUENO)]), casete)
    revisor = ClienteGrabador(ClienteGuionado([evaluacion()]), casete)
    return analizar(escritor, registro(), "¿Cuánto ahorro?", revisor=revisor)


def test_lo_grabado_se_reproduce_en_el_flujo_completo_sin_modelo(tmp_path):
    ruta = tmp_path / "demo.json"
    original = _grabar_un_analisis(ruta)

    casete = Casete.cargar(ruta)
    reproductor = ClienteReproductor(casete)
    repetido = analizar(reproductor, registro(), "¿Cuánto ahorro?", revisor=reproductor)

    assert repetido.texto == original.texto == BUENO
    assert repetido.aprobado and original.aprobado
    assert repetido.tokens_entrada == original.tokens_entrada and repetido.tokens_salida == original.tokens_salida
    assert len(repetido.traza) == 1  # la herramienta corrió de verdad al reproducir


def test_al_reproducir_el_verificador_sigue_corriendo_en_vivo(tmp_path):
    ruta = tmp_path / "demo.json"
    _grabar_un_analisis(ruta)

    def otra_herramienta() -> Registro:  # la herramienta ahora devuelve OTRA cifra: la grabada ya no está respaldada
        esquema = {"type": "object", "properties": {"mes": {"type": "string"}}, "required": ["mes"]}
        return Registro([Herramienta("ahorro", "x", esquema, lambda mes: {"soles_mes": 500.0, "mes": mes})])

    reproductor = ClienteReproductor(Casete.cargar(ruta))
    r = analizar(reproductor, otra_herramienta(), "¿Cuánto ahorro?", revisor=reproductor, max_correcciones=0)
    assert not r.verificacion.aprobado and not r.aprobado


def test_una_pregunta_no_grabada_da_un_error_accionable(tmp_path):
    ruta = tmp_path / "demo.json"
    _grabar_un_analisis(ruta)
    reproductor = ClienteReproductor(Casete.cargar(ruta))
    with pytest.raises(ErrorModelo) as error:
        analizar(reproductor, registro(), "¿Una pregunta nueva?", revisor=reproductor)
    mensaje = str(error.value)
    assert "ERROR" in mensaje and "WHY" in mensaje and "FIX" in mensaje


def test_el_reproductor_se_presenta_como_local_para_que_no_avise_de_envio_de_datos(tmp_path):
    ruta = tmp_path / "demo.json"
    _grabar_un_analisis(ruta)
    reproductor = ClienteReproductor(Casete.cargar(ruta))
    assert reproductor.es_local is True
    assert reproductor.modelo == "grabación"  # el guionado no declara modelo: queda un nombre honesto
    assert "grabación" in reproductor.url_visible


def test_el_casete_guarda_el_nombre_del_modelo_que_respondio(tmp_path):
    class ModeloConNombre(ClienteGuionado):
        modelo = "Qwen/Qwen3.5-9B"

    casete = Casete.abrir(tmp_path / "demo.json")
    ClienteGrabador(ModeloConNombre([texto("hola")]), casete).completar(_pedido("hola"))
    assert Casete.cargar(tmp_path / "demo.json").modelo == "Qwen/Qwen3.5-9B"
    assert ClienteReproductor(Casete.cargar(tmp_path / "demo.json")).modelo == "Qwen/Qwen3.5-9B"


# --- archivo --------------------------------------------------------------------------------------------------


def test_grabar_de_nuevo_conserva_lo_grabado_antes(tmp_path):
    ruta = tmp_path / "demo.json"
    ClienteGrabador(ClienteGuionado([texto("uno")]), Casete.abrir(ruta)).completar(_pedido("primera"))
    ClienteGrabador(ClienteGuionado([texto("dos")]), Casete.abrir(ruta)).completar(_pedido("segunda"))
    reproductor = ClienteReproductor(Casete.cargar(ruta))
    assert reproductor.completar(_pedido("primera")).texto == "uno"
    assert reproductor.completar(_pedido("segunda")).texto == "dos"


def test_el_archivo_es_json_legible_con_version(tmp_path):
    ruta = tmp_path / "demo.json"
    _grabar_un_analisis(ruta)
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    assert datos["version"] == 1 and len(datos["respuestas"]) == 3  # herramienta, informe y revisor


@pytest.mark.parametrize(
    "contenido",
    ["no es json", "[]", '{"version": 99, "respuestas": {}}', '{"version": 1, "respuestas": {"k": {"texto": 5}}}'],
)
def test_un_archivo_roto_da_un_error_accionable(tmp_path, contenido):
    ruta = tmp_path / "roto.json"
    ruta.write_text(contenido, encoding="utf-8")
    with pytest.raises(ErrorModelo) as error:
        Casete.cargar(ruta)
    assert "FIX" in str(error.value)


def test_cargar_un_archivo_que_no_existe_da_un_error_accionable(tmp_path):
    with pytest.raises(ErrorModelo) as error:
        Casete.cargar(tmp_path / "no_existe.json")
    assert "FIX" in str(error.value)


def test_abrir_un_archivo_roto_no_lo_sobrescribe_en_silencio(tmp_path):
    ruta = tmp_path / "roto.json"
    ruta.write_text("no es json", encoding="utf-8")
    with pytest.raises(ErrorModelo):
        Casete.abrir(ruta)
    assert ruta.read_text(encoding="utf-8") == "no es json"


def test_grabar_desde_varios_hilos_no_pierde_respuestas(tmp_path):
    ruta = tmp_path / "demo.json"
    casete = Casete.abrir(ruta)
    hilos = [
        threading.Thread(
            target=lambda i=i: ClienteGrabador(ClienteGuionado([texto(f"r{i}")]), casete).completar(_pedido(f"p{i}"))
        )
        for i in range(12)
    ]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    reproductor = ClienteReproductor(Casete.cargar(ruta))
    assert [reproductor.completar(_pedido(f"p{i}")).texto for i in range(12)] == [f"r{i}" for i in range(12)]


# --- ritmo ----------------------------------------------------------------------------------------------------


def test_el_retardo_simulado_se_aplica_en_cada_respuesta(tmp_path):
    ruta = tmp_path / "demo.json"
    ClienteGrabador(ClienteGuionado([texto("uno")]), Casete.abrir(ruta)).completar(_pedido("p"))
    esperas = []
    reproductor = ClienteReproductor(Casete.cargar(ruta), retardo_s=1.5, dormir=esperas.append)
    reproductor.completar(_pedido("p"))
    reproductor.completar(_pedido("p"))
    assert esperas == [1.5, 1.5]


def test_sin_retardo_no_se_duerme(tmp_path):
    ruta = tmp_path / "demo.json"
    ClienteGrabador(ClienteGuionado([texto("uno")]), Casete.abrir(ruta)).completar(_pedido("p"))
    esperas = []
    ClienteReproductor(Casete.cargar(ruta), dormir=esperas.append).completar(_pedido("p"))
    assert esperas == []


@pytest.mark.parametrize("malo", [-1, float("nan"), float("inf"), 31])
def test_un_retardo_que_no_es_razonable_se_rechaza(tmp_path, malo):
    ruta = tmp_path / "demo.json"
    ClienteGrabador(ClienteGuionado([texto("uno")]), Casete.abrir(ruta)).completar(_pedido("p"))
    with pytest.raises(ErrorModelo) as error:
        ClienteReproductor(Casete.cargar(ruta), retardo_s=malo)
    assert "FIX" in str(error.value)
