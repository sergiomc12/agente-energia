"""Arranque desde la base de datos, modo conversación y precalentado de los cálculos lentos."""

import pytest

from agente_energia.agente.catalogo import crear_registro
from agente_energia.agente.precalentado import precalentar
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.web import __main__ as arranque


class _ServidorFalso:
    server_address = ("127.0.0.1", 4321)

    def serve_forever(self):
        raise KeyboardInterrupt

    def server_close(self):
        pass


@pytest.fixture
def recibido(monkeypatch):
    datos: dict = {}

    def falso(contexto, cliente, revisor, nombre_modelo, puerto, **kwargs):
        datos.update(contexto=contexto, **kwargs)
        return _ServidorFalso()

    monkeypatch.setattr(arranque, "construir_aplicacion", falso)
    monkeypatch.setattr(arranque, "precalentar", lambda contexto: datos.update(precalentado=contexto))
    return datos


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    pytest.importorskip("duckdb")
    from agente_energia.base_local import ingerir

    carpeta = tmp_path_factory.mktemp("arranque")
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=40, semilla=3))
    csv = carpeta / "local.csv"
    crudo.to_csv(csv, index=False)
    ruta = carpeta / "local.duckdb"
    ingerir(ruta, csv)
    return ruta


def test_arranca_desde_la_base_de_datos(base, recibido):
    assert arranque.main(["--bd", str(base), "--nombre", "Desde la base"]) == 0
    assert recibido["contexto"].nombre == "Desde la base" and recibido["contexto"].puntos
    assert recibido["conversacion"] is True


def test_una_base_que_no_existe_termina_con_codigo_2(tmp_path, capsys):
    assert arranque.main(["--bd", str(tmp_path / "no.duckdb")]) == 2
    assert "FIX" in capsys.readouterr().err


@pytest.mark.parametrize("extra", [["--config", "c.json"], ["--unifilar", "p.dxf"]])
def test_la_base_ya_trae_su_configuracion_y_su_plano(extra):
    with pytest.raises(SystemExit):
        arranque.main(["--bd", "x.duckdb", *extra])


def test_por_defecto_se_conversa_y_con_informe_no(recibido):
    assert arranque.main(["--demo"]) == 0
    assert recibido["conversacion"] is True
    assert arranque.main(["--demo", "--informe"]) == 0
    assert recibido["conversacion"] is False


def test_al_grabar_no_se_conversa(recibido, tmp_path):
    assert arranque.main(["--demo", "--grabar", str(tmp_path / "g.json")]) == 0
    assert recibido["conversacion"] is False, "las grabaciones son del informe: una conversación no se puede repetir"


def test_la_demostracion_trae_su_plano_unifilar():
    contexto = arranque.contexto_demo()
    assert contexto.topologia is not None
    assert "topologia_del_local" in crear_registro(contexto).nombres


def test_precalentar_deja_hechos_los_calculos_lentos():
    contexto = arranque.contexto_demo()
    precalentar(contexto)
    assert {"energia_diaria", "calidad_de_datos"} <= set(contexto.cache)


def test_precalentar_no_falla_con_recibos():
    precalentar(arranque.contexto_demo_recibos())
