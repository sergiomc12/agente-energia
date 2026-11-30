"""Arranque por línea de comandos: argumentos, errores accionables y cierre limpio."""

import pytest

from agente_energia.web import __main__ as arranque


class _ServidorFalso:
    server_address = ("127.0.0.1", 4321)

    def __init__(self):
        self.cerrado = False

    def serve_forever(self):
        raise KeyboardInterrupt

    def server_close(self):
        self.cerrado = True


def test_hace_falta_elegir_el_origen_de_los_datos(capsys):
    with pytest.raises(SystemExit):
        arranque.main([])
    assert "--demo" in capsys.readouterr().err


def test_demo_y_csv_son_excluyentes():
    with pytest.raises(SystemExit):
        arranque.main(["--demo", "--csv", "x.csv"])


def test_un_csv_inexistente_termina_con_codigo_2_y_mensaje_accionable(capsys):
    assert arranque.main(["--csv", "no_existe.csv"]) == 2
    assert "FIX" in capsys.readouterr().err


def test_una_configuracion_invalida_termina_con_codigo_2(tmp_path, capsys):
    mala = tmp_path / "mala.json"
    mala.write_text("no es json", encoding="utf-8")
    assert arranque.main(["--csv", "no_existe.csv", "--config", str(mala)]) == 2
    assert "FIX" in capsys.readouterr().err


def test_demo_arranca_y_se_cierra_con_ctrl_c(monkeypatch, capsys):
    servidor = _ServidorFalso()
    recibido = {}

    def falso(contexto, cliente, revisor, nombre_modelo, puerto, **kwargs):
        recibido.update(contexto=contexto, revisor=revisor, modelo=nombre_modelo, puerto=puerto)
        return servidor

    monkeypatch.setattr(arranque, "construir_aplicacion", falso)
    assert arranque.main(["--demo", "--puerto", "4321"]) == 0
    assert servidor.cerrado
    assert recibido["contexto"].nombre.startswith("Local de demostración") and recibido["revisor"] is not None
    assert recibido["puerto"] == 4321
    assert recibido["contexto"].tarifa is not None  # la demo muestra soles con una tarifa de ejemplo
    assert "http://127.0.0.1:4321" in capsys.readouterr().out


def test_sin_revisor_y_con_nombre(monkeypatch):
    recibido = {}

    def falso(contexto, cliente, revisor, nombre_modelo, puerto, **kwargs):
        recibido.update(contexto=contexto, revisor=revisor)
        return _ServidorFalso()

    monkeypatch.setattr(arranque, "construir_aplicacion", falso)
    assert arranque.main(["--demo", "--sin-revisor", "--nombre", "Mi local"]) == 0
    assert recibido["revisor"] is None and recibido["contexto"].nombre == "Mi local"


# --- grabar y repetir las respuestas del modelo (demostración sin GPU) -------------------------------------------


def _grabacion(tmp_path):
    from agente_energia.agente.casete import Casete, ClienteGrabador
    from agente_energia.agente.cliente import ClienteGuionado
    from agente_energia.agente.mensajes import RespuestaLLM

    ruta = tmp_path / "demo.json"
    ClienteGrabador(ClienteGuionado([RespuestaLLM("hola", (), 1, 1, 0.1)]), Casete.abrir(ruta)).completar(
        [{"role": "user", "content": "q"}]
    )
    return ruta


def _capturar_aplicacion(monkeypatch):
    recibido = {}

    def falso(contexto, cliente, revisor, nombre_modelo, puerto, **kwargs):
        recibido.update(cliente=cliente, revisor=revisor, modelo=nombre_modelo)
        return _ServidorFalso()

    monkeypatch.setattr(arranque, "construir_aplicacion", falso)
    return recibido


def test_repetir_arranca_sin_ningun_modelo_y_lo_dice_en_pantalla(tmp_path, monkeypatch):
    from agente_energia.agente.casete import ClienteReproductor

    monkeypatch.delenv("AGENTE_LLM_URL", raising=False)
    recibido = _capturar_aplicacion(monkeypatch)
    assert arranque.main(["--demo", "--repetir", str(_grabacion(tmp_path))]) == 0
    assert isinstance(recibido["cliente"], ClienteReproductor) and recibido["revisor"] is recibido["cliente"]
    assert "grabadas" in recibido["modelo"]


def test_repetir_con_sin_revisor_no_pasa_revisor(tmp_path, monkeypatch):
    recibido = _capturar_aplicacion(monkeypatch)
    arranque.main(["--demo", "--repetir", str(_grabacion(tmp_path)), "--sin-revisor"])
    assert recibido["revisor"] is None


def test_repetir_una_grabacion_inexistente_termina_con_codigo_2(tmp_path, capsys):
    assert arranque.main(["--demo", "--repetir", str(tmp_path / "no_existe.json")]) == 2
    assert "FIX" in capsys.readouterr().err


def test_grabar_y_repetir_son_excluyentes(tmp_path):
    with pytest.raises(SystemExit):
        arranque.main(["--demo", "--grabar", str(tmp_path / "a.json"), "--repetir", str(tmp_path / "b.json")])


def test_grabar_envuelve_al_modelo_y_al_revisor_en_la_misma_grabacion(tmp_path, monkeypatch):
    from agente_energia.agente.casete import ClienteGrabador

    monkeypatch.setenv("AGENTE_LLM_URL", "http://127.0.0.1:1/v1")
    recibido = _capturar_aplicacion(monkeypatch)
    assert arranque.main(["--demo", "--grabar", str(tmp_path / "g.json")]) == 0
    assert isinstance(recibido["cliente"], ClienteGrabador) and isinstance(recibido["revisor"], ClienteGrabador)
    assert recibido["cliente"]._casete is recibido["revisor"]._casete  # una sola grabación para los dos


def test_el_retardo_de_la_demo_solo_tiene_sentido_al_repetir(tmp_path):
    with pytest.raises(SystemExit):
        arranque.main(["--demo", "--retardo-demo", "2"])


def test_el_retardo_de_la_demo_llega_al_reproductor(tmp_path, monkeypatch):
    recibido = _capturar_aplicacion(monkeypatch)
    arranque.main(["--demo", "--repetir", str(_grabacion(tmp_path)), "--retardo-demo", "2"])
    assert recibido["cliente"]._retardo_s == 2


@pytest.mark.parametrize("malo", ["nan", "inf", "-1", "31", "mucho"])
def test_un_retardo_que_no_es_razonable_se_rechaza_al_arrancar(tmp_path, capsys, malo):
    with pytest.raises(SystemExit):
        arranque.main(["--demo", "--repetir", str(_grabacion(tmp_path)), "--retardo-demo", malo])
    assert "retardo-demo" in capsys.readouterr().err


@pytest.mark.parametrize(("origen", "esperada"), [("--demo", True), ("--csv", False)])
def test_la_grabacion_queda_marcada_como_sintetica_solo_si_se_grabo_con_la_demo(
    tmp_path, monkeypatch, origen, esperada
):
    monkeypatch.setenv("AGENTE_LLM_URL", "http://127.0.0.1:1/v1")
    argumentos = [origen] if origen == "--demo" else [origen, "local.csv"]
    args = arranque._argumentos([*argumentos, "--grabar", str(tmp_path / "g.json")])
    cliente, _ = arranque._clientes(args)
    assert cliente._casete.sinteticos is esperada
