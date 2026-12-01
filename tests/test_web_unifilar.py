"""El plano llega al agente desde la consola (--unifilar) y desde la configuración (clave «unifilar»)."""

import json

import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.web import __main__ as arranque
from agente_energia.web.aplicacion import cargar_configuracion
from tests.unifilar_ejemplos import tabla_sintetica

ezdxf = pytest.importorskip("ezdxf")


@pytest.fixture(scope="module")
def csv_del_local(tmp_path_factory):
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=21, inicio="2026-05-04", semilla=3))
    ruta = tmp_path_factory.mktemp("local") / "local.csv"
    crudo.to_csv(ruta, index=False, encoding="utf-8")
    return ruta


@pytest.fixture(scope="module")
def plano_dxf(tmp_path_factory):
    textos = tabla_sintetica(
        ["S1 Chiller", "S1 Alumbrado 1", "S1 Alumbrado 2"], ["275", "86", "86"], general="S1 General"
    )
    doc = ezdxf.new("R2010")
    for t in textos:
        doc.modelspace().add_text(t.valor, dxfattribs={"insert": (t.x, t.y), "height": t.altura, "layer": t.capa})
    ruta = tmp_path_factory.mktemp("plano") / "plano.dxf"
    doc.saveas(ruta)
    return ruta


def _contexto(argv):
    return arranque._contexto(arranque._argumentos(argv))


def test_unifilar_por_consola_enriquece_el_contexto(csv_del_local, plano_dxf):
    ctx = _contexto(["--csv", str(csv_del_local), "--unifilar", str(plano_dxf)])
    assert ctx.topologia is not None and ctx.topologia.origen == "plano.dxf"
    assert ctx.jerarquia == {"S1 General": ("S1 Chiller", "S1 Alumbrado 1", "S1 Alumbrado 2")}


def test_unifilar_por_configuracion_con_ruta_relativa_al_json(csv_del_local, plano_dxf, tmp_path):
    config = tmp_path / "local.json"
    config.write_text(json.dumps({"unifilar": plano_dxf.name}), encoding="utf-8")
    (tmp_path / plano_dxf.name).write_bytes(plano_dxf.read_bytes())
    assert cargar_configuracion(config)["unifilar"] == str(tmp_path / plano_dxf.name)
    ctx = _contexto(["--csv", str(csv_del_local), "--config", str(config)])
    assert ctx.topologia is not None


def test_la_consola_manda_sobre_la_configuracion(csv_del_local, plano_dxf, tmp_path):
    config = tmp_path / "local.json"
    config.write_text(json.dumps({"unifilar": "no_existe.dxf"}), encoding="utf-8")
    ctx = _contexto(["--csv", str(csv_del_local), "--config", str(config), "--unifilar", str(plano_dxf)])
    assert ctx.topologia is not None


def test_la_jerarquia_de_la_configuracion_manda_sobre_la_del_plano(csv_del_local, plano_dxf, tmp_path):
    config = tmp_path / "local.json"
    config.write_text(json.dumps({"jerarquia": {"S1 General": ["S1 Chiller"]}}), encoding="utf-8")
    ctx = _contexto(["--csv", str(csv_del_local), "--config", str(config), "--unifilar", str(plano_dxf)])
    assert ctx.jerarquia == {"S1 General": ("S1 Chiller",)}


def test_un_plano_inexistente_termina_con_codigo_2_y_mensaje_accionable(csv_del_local, capsys):
    assert arranque.main(["--csv", str(csv_del_local), "--unifilar", "no_existe.dxf"]) == 2
    assert "FIX" in capsys.readouterr().err


def test_un_dwg_termina_con_codigo_2_diciendo_como_convertirlo(csv_del_local, tmp_path, capsys):
    dwg = tmp_path / "plano.dwg"
    dwg.write_bytes(b"AC1027")
    assert arranque.main(["--csv", str(csv_del_local), "--unifilar", str(dwg)]) == 2
    assert "dwg2dxf" in capsys.readouterr().err


def test_unifilar_no_se_combina_con_la_demo():
    with pytest.raises(SystemExit):
        arranque.main(["--demo", "--unifilar", "plano.dxf"])


def test_la_demo_publica_no_acepta_un_plano(tmp_path):
    grabacion = tmp_path / "g.json"
    grabacion.write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit):
        arranque.main(
            ["--demo", "--repetir", str(grabacion), "--dominio-publico", "x.example.com", "--unifilar", "p.dxf"]
        )


@pytest.mark.parametrize("valor", [5, "", ["a.dxf"], None])
def test_una_clave_unifilar_que_no_es_una_ruta_se_rechaza(tmp_path, valor):
    config = tmp_path / "local.json"
    config.write_text(json.dumps({"unifilar": valor}), encoding="utf-8")
    with pytest.raises(ErrorDatos, match=r"(?s)ERROR.*unifilar.*FIX"):
        cargar_configuracion(config)


@pytest.mark.parametrize("ruta_de_red", ["\\\\servidor\\recurso\\plano.dxf", "//servidor/recurso/plano.dxf"])
def test_una_ruta_de_red_en_la_configuracion_se_rechaza(tmp_path, ruta_de_red):
    config = tmp_path / "local.json"
    config.write_text(json.dumps({"unifilar": ruta_de_red}), encoding="utf-8")
    with pytest.raises(ErrorDatos, match=r"(?s)ERROR.*ruta de red.*FIX"):
        cargar_configuracion(config)
