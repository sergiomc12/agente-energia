"""El ejemplo que genera `scripts/generar_ejemplo_unifilar.py` se puede probar de punta a punta con --unifilar."""

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("ezdxf")

from agente_energia.agente.catalogo import crear_registro  # noqa: E402
from agente_energia.sintetico.plano import plano_del_local_sintetico  # noqa: E402
from agente_energia.unifilar.topologia import construir_topologia  # noqa: E402
from agente_energia.web import __main__ as arranque  # noqa: E402

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "generar_ejemplo_unifilar.py"


@pytest.fixture(scope="module")
def script():
    spec = importlib.util.spec_from_file_location("generar_ejemplo_unifilar", SCRIPT)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


@pytest.fixture(scope="module")
def ejemplo(script, tmp_path_factory):
    return script.generar_ejemplo(tmp_path_factory.mktemp("ejemplo"))


def test_el_plano_sintetico_se_lee_completo_sin_avisos():
    t = construir_topologia(plano_del_local_sintetico())
    assert t.estado == "ok" and t.avisos == ()
    assert [(x.nombre, x.potencia_instalada_kw) for x in t.tableros] == [
        ("S1 Chiller", 275.0),
        ("S1 Alumbrado 1", 130.0),
        ("S1 Alumbrado 2", 86.0),
    ]
    assert t.inventario.potencias_kva == (630.0,) and t.inventario.relaciones_tc == (1250.0, 2000.0)


def test_el_ejemplo_arranca_con_la_jerarquia_derivada_del_plano(ejemplo):
    csv, plano = ejemplo
    ctx = arranque._contexto(arranque._argumentos(["--csv", str(csv), "--unifilar", str(plano)]))
    assert ctx.jerarquia == {"S1 General": ("S1 Chiller", "S1 Alumbrado 1", "S1 Alumbrado 2")}
    assert "topologia_del_local" in crear_registro(ctx).nombres


def test_el_script_dice_como_arrancar_y_termina_bien(script, tmp_path, capsys):
    assert script.main([str(tmp_path / "otro")]) == 0
    salida = capsys.readouterr().out
    assert "--unifilar" in salida and "datos sintéticos" in salida


def test_el_script_sin_argumentos_explica_el_uso(script, capsys):
    assert script.main([]) == 2
    assert "Uso" in capsys.readouterr().err
