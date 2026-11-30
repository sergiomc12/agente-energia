"""Casete: lo que no debe romperse en silencio (claves estables, escritura segura, archivos raros, marca sintética)."""

import json

import pytest

from agente_energia.agente import casete as modulo
from agente_energia.agente.casete import Casete, ClienteGrabador, ClienteReproductor, clave_del_pedido
from agente_energia.agente.cliente import ClienteGuionado, ErrorModelo
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
from agente_energia.agente.revisor import sin_evidencia_viva


def texto(t: str) -> RespuestaLLM:
    return RespuestaLLM(t, (), 10, 5, 0.5)


def _pedido(pregunta: str) -> list[dict]:
    return [{"role": "system", "content": "eres un analista"}, {"role": "user", "content": pregunta}]


def _escribir(ruta, contenido: str | bytes) -> None:
    if isinstance(contenido, bytes):
        ruta.write_bytes(contenido)
    else:
        ruta.write_text(contenido, encoding="utf-8")


# --- la clave del revisor no depende de lo que se calculó en vivo ---------------------------------------------------


def _pedido_del_revisor(evidencia: str, verificador: str, informe: str = "Ahorra S/ 1090 al mes.") -> list[dict]:
    cuerpo = (
        "<<<DATOS ab12cd34>>>\nPREGUNTA DEL USUARIO:\n¿Cuánto ahorro?\n\n"
        f"EVIDENCIA (herramientas llamadas; puede ir recortada):\n{evidencia}\n\n"
        f"INFORME A REVISAR:\n{informe}\n<<<FIN DATOS ab12cd34>>>\n\n"
        f"RESULTADO DEL VERIFICADOR (código determinista, fuera de los datos):\n{verificador}"
    )
    return [{"role": "system", "content": "eres un revisor"}, {"role": "user", "content": cuerpo}]


def test_la_clave_del_revisor_ignora_la_evidencia_y_el_resultado_del_verificador():
    a = clave_del_pedido(_pedido_del_revisor('{"soles": 1090.0}', "Cifras respaldadas: S/ 1090."))
    b = clave_del_pedido(_pedido_del_revisor('{"soles": 1089.9999, "campo_nuevo": 7}', "Cifras respaldadas: ninguna."))
    assert a == b


def test_la_clave_del_revisor_si_depende_del_informe_y_de_la_pregunta():
    base = clave_del_pedido(_pedido_del_revisor("{}", "ok"))
    assert base != clave_del_pedido(_pedido_del_revisor("{}", "ok", informe="Ahorra S/ 5 al mes."))
    otra_pregunta = _pedido_del_revisor("{}", "ok")
    otra_pregunta[1]["content"] = otra_pregunta[1]["content"].replace("¿Cuánto ahorro?", "¿Qué anomalías hay?")
    assert base != clave_del_pedido(otra_pregunta)


def test_un_texto_sin_el_formato_del_revisor_queda_igual():
    assert sin_evidencia_viva("¿Cuánto ahorro?") == "¿Cuánto ahorro?"


def test_la_misma_letra_compuesta_o_descompuesta_encuentra_la_misma_grabacion():
    compuesta, descompuesta = "¿Qué energía?", "¿Qué energía?"
    assert compuesta != descompuesta
    assert clave_del_pedido(_pedido(compuesta)) == clave_del_pedido(_pedido(descompuesta))


# --- escribir: o queda guardado o no queda nada a medias -------------------------------------------------------------


def test_si_falla_la_escritura_el_casete_no_queda_envenenado(tmp_path, monkeypatch):
    ruta = tmp_path / "demo.json"
    casete = Casete.abrir(ruta)

    def negado(origen, destino):
        raise PermissionError("antivirus")

    monkeypatch.setattr(modulo.os, "replace", negado)
    with pytest.raises(ErrorModelo) as error:
        casete.registrar("k1", texto("uno"))
    assert "FIX" in str(error.value) and "PermissionError" in str(error.value)
    assert casete.buscar("k1") is None  # nada a medias en memoria
    monkeypatch.undo()

    casete.registrar("k2", texto("dos"))
    guardado = Casete.cargar(ruta)
    assert guardado.buscar("k2").texto == "dos" and guardado.buscar("k1") is None


def test_un_texto_que_no_se_puede_escribir_da_un_error_accionable_y_no_envenena(tmp_path):
    casete = Casete.abrir(tmp_path / "demo.json")
    with pytest.raises(ErrorModelo) as error:
        casete.registrar("k1", texto("hola \ud83d"))  # un sustituto suelto no se codifica en UTF-8
    assert "FIX" in str(error.value)
    casete.registrar("k2", texto("normal"))
    assert Casete.cargar(tmp_path / "demo.json").buscar("k2").texto == "normal"


def test_el_temporal_no_se_queda_en_la_carpeta(tmp_path):
    ClienteGrabador(ClienteGuionado([texto("uno")]), Casete.abrir(tmp_path / "demo.json")).completar(_pedido("p"))
    assert [f.name for f in tmp_path.iterdir()] == ["demo.json"]


# --- archivos raros ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("vacio", ["", "   \n", b""])
def test_un_archivo_recien_creado_es_una_grabacion_vacia_y_no_una_rota(tmp_path, vacio):
    ruta = tmp_path / "demo.json"
    _escribir(ruta, vacio)
    ClienteGrabador(ClienteGuionado([texto("uno")]), Casete.abrir(ruta)).completar(_pedido("p"))
    assert ClienteReproductor(Casete.cargar(ruta)).completar(_pedido("p")).texto == "uno"


def test_un_archivo_con_marca_de_orden_de_bytes_se_lee(tmp_path):
    ruta = tmp_path / "demo.json"
    ClienteGrabador(ClienteGuionado([texto("uno")]), Casete.abrir(ruta)).completar(_pedido("p"))
    ruta.write_bytes(b"\xef\xbb\xbf" + ruta.read_bytes())  # lo que añaden Notepad y PowerShell 5
    assert ClienteReproductor(Casete.cargar(ruta)).completar(_pedido("p")).texto == "uno"
    Casete.abrir(ruta)  # tampoco se rechaza al grabar


def test_al_grabar_sobre_un_archivo_roto_el_arreglo_no_es_circular(tmp_path):
    ruta = tmp_path / "roto.json"
    _escribir(ruta, "no es json")
    with pytest.raises(ErrorModelo) as error:
        Casete.abrir(ruta)
    arreglo = str(error.value).split("FIX:")[1]
    assert "mover o borrar" in arreglo and "--grabar" not in arreglo


def test_un_archivo_demasiado_grande_se_rechaza(tmp_path, monkeypatch):
    ruta = tmp_path / "demo.json"
    ClienteGrabador(ClienteGuionado([texto("uno")]), Casete.abrir(ruta)).completar(_pedido("p"))
    monkeypatch.setattr(modulo, "MAX_BYTES_ARCHIVO", 50)
    with pytest.raises(ErrorModelo) as error:
        Casete.cargar(ruta)
    assert "pesa más de" in str(error.value)


@pytest.mark.parametrize(
    "contenido",
    [
        "[" * 200_000,  # anidamiento que desborda la recursión del lector JSON
        '{"version": 1, "respuestas": {"k": {"texto": "x", "tokens_entrada": Infinity}}}',
        '{"version": 1, "respuestas": {"k": {"texto": "x", "segundos": NaN}}}',
        '{"version": 1, "respuestas": {"k": {"texto": "x", "truncado": "false"}}}',
        '{"version": 1, "respuestas": {"k": {"texto": "x", "llamadas": [{"id": 1, "nombre": "a"}]}}}',
    ],
)
def test_un_contenido_hostil_da_un_error_accionable_y_no_un_traceback(tmp_path, contenido):
    ruta = tmp_path / "hostil.json"
    _escribir(ruta, contenido)
    with pytest.raises(ErrorModelo) as error:
        Casete.cargar(ruta)
    assert "FIX" in str(error.value)


# --- las respuestas son de quien las pidió, no del casete ---------------------------------------------------------


def test_modificar_lo_que_devolvio_el_casete_no_cambia_lo_grabado(tmp_path):
    ruta = tmp_path / "demo.json"
    llamada = LlamadaHerramienta("c1", "ahorro", {"mes": "2026-04", "anidado": {"a": 1}})
    original = RespuestaLLM("", (llamada,), 1, 1, 0.1)
    ClienteGrabador(ClienteGuionado([original]), Casete.abrir(ruta)).completar(_pedido("p"))
    llamada.argumentos["mes"] = "OTRO"  # el llamador sigue siendo dueño de su objeto

    reproductor = ClienteReproductor(Casete.cargar(ruta))
    primera = reproductor.completar(_pedido("p"))
    primera.llamadas[0].argumentos["anidado"]["a"] = 99
    segunda = reproductor.completar(_pedido("p"))
    assert segunda.llamadas[0].argumentos == {"mes": "2026-04", "anidado": {"a": 1}}


# --- la marca de datos sintéticos ----------------------------------------------------------------------------------


def _grabar(ruta, sinteticos: bool) -> None:
    ClienteGrabador(ClienteGuionado([texto("uno")]), Casete.abrir(ruta, sinteticos=sinteticos)).completar(_pedido("p"))


def test_una_grabacion_hecha_con_los_datos_de_demostracion_queda_marcada(tmp_path):
    ruta = tmp_path / "demo.json"
    _grabar(ruta, sinteticos=True)
    assert json.loads(ruta.read_text(encoding="utf-8"))["sinteticos"] is True
    assert Casete.cargar(ruta).sinteticos and ClienteReproductor(Casete.cargar(ruta)).sinteticos


def test_una_grabacion_con_datos_reales_no_queda_marcada(tmp_path):
    ruta = tmp_path / "real.json"
    _grabar(ruta, sinteticos=False)
    assert Casete.cargar(ruta).sinteticos is False


def test_basta_una_sesion_con_datos_reales_para_perder_la_marca(tmp_path):
    ruta = tmp_path / "mixta.json"
    _grabar(ruta, sinteticos=True)
    ClienteGrabador(ClienteGuionado([texto("dos")]), Casete.abrir(ruta, sinteticos=False)).completar(_pedido("q"))
    assert Casete.cargar(ruta).sinteticos is False
    _grabar(ruta, sinteticos=True)  # volver a grabar con la demo no la "limpia": no se sabe qué hay dentro
    assert Casete.cargar(ruta).sinteticos is False


def test_una_grabacion_sin_la_marca_cuenta_como_no_sintetica(tmp_path):
    ruta = tmp_path / "vieja.json"
    _escribir(ruta, '{"version": 1, "modelo": "m", "respuestas": {}}')
    assert Casete.cargar(ruta).sinteticos is False


def test_el_mensaje_de_una_pregunta_no_grabada_admite_que_la_grabacion_este_desactualizada(tmp_path):
    ruta = tmp_path / "demo.json"
    _grabar(ruta, sinteticos=True)
    with pytest.raises(ErrorModelo) as error:
        ClienteReproductor(Casete.cargar(ruta)).completar(_pedido("otra cosa"))
    assert "desactualizada" in str(error.value)
