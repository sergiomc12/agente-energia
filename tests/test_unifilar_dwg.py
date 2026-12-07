"""Un plano DWG se lee convirtiéndolo antes a DXF con una herramienta externa que se inyecta (LibreDWG, por ejemplo)."""

import shutil

import pytest

ezdxf = pytest.importorskip("ezdxf")

from agente_energia.errores import ErrorDatos  # noqa: E402
from agente_energia.unifilar import leer_unifilar  # noqa: E402
from agente_energia.unifilar.dwg import VARIABLE_DEL_CONVERTIDOR, convertidor_dwg_del_entorno  # noqa: E402
from tests.unifilar_ejemplos import tabla_sintetica  # noqa: E402


def _dxf(ruta):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    for t in tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], general="TG-A"):
        msp.add_text(t.valor, dxfattribs={"insert": (t.x, t.y), "height": t.altura})
    doc.saveas(ruta)
    return ruta


def test_un_dwg_con_convertidor_se_lee_como_su_dxf_y_conserva_su_nombre(tmp_path):
    modelo = _dxf(tmp_path / "modelo.dxf")
    dwg = tmp_path / "plano.dwg"
    dwg.write_bytes(b"AC1027" + b"\x00" * 64)
    llamadas = []

    def convertir(origen, destino):
        llamadas.append(origen)
        shutil.copy(modelo, destino)

    t = leer_unifilar(dwg, convertir_dwg=convertir)
    assert llamadas == [dwg]
    assert t.origen == "plano.dwg"
    assert [x.nombre for x in t.tableros] == ["TD-Q1", "TD-Q2"]


def test_si_el_convertidor_no_deja_el_dxf_el_error_lo_dice(tmp_path):
    dwg = tmp_path / "plano.dwg"
    dwg.write_bytes(b"AC1027")
    with pytest.raises(ErrorDatos, match=r"(?s)ERROR.*DXF.*FIX"):
        leer_unifilar(dwg, convertir_dwg=lambda origen, destino: None)


def test_sin_convertidor_un_dwg_sigue_diciendo_como_convertirlo(tmp_path):
    dwg = tmp_path / "plano.dwg"
    dwg.write_bytes(b"AC1027")
    with pytest.raises(ErrorDatos, match=r"(?s)DWG.*dwg2dxf"):
        leer_unifilar(dwg)


def test_el_convertidor_del_entorno_solo_existe_si_el_ejecutable_existe(tmp_path, monkeypatch):
    monkeypatch.setenv(VARIABLE_DEL_CONVERTIDOR, str(tmp_path / "no_existe.exe"))
    assert convertidor_dwg_del_entorno() is None
    falso = tmp_path / "dwg2dxf.exe"
    falso.write_bytes(b"")
    monkeypatch.setenv(VARIABLE_DEL_CONVERTIDOR, str(falso))
    assert callable(convertidor_dwg_del_entorno())
