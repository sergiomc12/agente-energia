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
