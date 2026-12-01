"""Lectura de un DXF real en disco (dibujado con ezdxf): textos, MTEXT, atributos y errores accionables."""

import pytest

ezdxf = pytest.importorskip("ezdxf")

from agente_energia.errores import ErrorDatos  # noqa: E402
from agente_energia.unifilar import dxf as modulo_dxf  # noqa: E402
from agente_energia.unifilar import leer_unifilar  # noqa: E402
from agente_energia.unifilar.dxf import leer_textos_dxf  # noqa: E402
from tests.unifilar_ejemplos import tabla_sintetica  # noqa: E402


def _escribir(ruta, textos, extra=None):
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    for t in textos:
        msp.add_text(t.valor, dxfattribs={"insert": (t.x, t.y), "height": t.altura, "layer": "CUADRO"})
    if extra:
        extra(doc, msp)
    doc.saveas(ruta)
    return ruta


def test_un_dxf_con_un_cuadro_se_lee_de_punta_a_punta(tmp_path):
    ruta = _escribir(tmp_path / "plano.dxf", tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], general="TG-A"))
    t = leer_unifilar(ruta)
    assert t.estado == "ok" and t.origen == "plano.dxf"
    assert [(x.nombre, x.general, x.potencia_instalada_kw) for x in t.tableros] == [
        ("TD-Q1", "TG-A", 86.0),
        ("TD-Q2", "TG-A", 70.0),
    ]


def test_los_textos_traen_posicion_capa_y_altura(tmp_path):
    ruta = _escribir(tmp_path / "p.dxf", tabla_sintetica(["TD-Q1"], ["86"]))
    original = next(t for t in tabla_sintetica(["TD-Q1"], ["86"]) if t.valor == "TD-Q1")
    textos = leer_textos_dxf(ruta)
    uno = next(t for t in textos if t.valor == "TD-Q1")
    assert (uno.x, uno.y) == pytest.approx((original.x, original.y))
    assert uno.capa == "CUADRO" and uno.altura == pytest.approx(1.3) and uno.espacio == "modelo"


def test_un_mtext_se_lee_como_una_linea_sin_codigos_de_formato(tmp_path):
    def extra(doc, msp):
        msp.add_mtext("{\\fArial|b1;TABLERO}\\PTD-Q9", dxfattribs={"insert": (0, 0), "char_height": 2.0})

    ruta = _escribir(tmp_path / "m.dxf", [], extra)
    assert [t.valor for t in leer_textos_dxf(ruta)] == ["TABLERO TD-Q9"]


def test_los_atributos_de_un_bloque_tambien_se_leen(tmp_path):
    def extra(doc, msp):
        bloque = doc.blocks.new("TABLERO_B")
        bloque.add_attdef("NOMBRE", (0, 0), dxfattribs={"height": 1.0})
        msp.add_blockref("TABLERO_B", (10, 10)).add_auto_attribs({"NOMBRE": "TD-ATRIB"})

    ruta = _escribir(tmp_path / "a.dxf", [], extra)
    assert "TD-ATRIB" in [t.valor for t in leer_textos_dxf(ruta)]


def test_un_archivo_que_no_existe_da_un_error_accionable(tmp_path):
    with pytest.raises(ErrorDatos, match=r"(?s)ERROR.*WHY.*FIX"):
        leer_unifilar(tmp_path / "no_existe.dxf")


def test_un_dwg_se_rechaza_diciendo_como_convertirlo(tmp_path):
    ruta = tmp_path / "plano.dwg"
    ruta.write_bytes(b"AC1027")
    with pytest.raises(ErrorDatos, match=r"(?s)DWG.*dwg2dxf"):
        leer_unifilar(ruta)


def test_un_archivo_que_no_es_un_dxf_se_rechaza_sin_romper(tmp_path):
    ruta = tmp_path / "falso.dxf"
    ruta.write_bytes(b"\x00\x01esto no es un dibujo\xff" * 50)
    with pytest.raises(ErrorDatos, match=r"(?s)ERROR.*FIX"):
        leer_unifilar(ruta)


def test_un_archivo_enorme_se_rechaza_antes_de_leerlo(tmp_path, monkeypatch):
    ruta = _escribir(tmp_path / "p.dxf", tabla_sintetica(["TD-Q1"], ["86"]))
    monkeypatch.setattr(modulo_dxf, "MAX_BYTES_DXF", 100)
    with pytest.raises(ErrorDatos, match=r"(?s)demasiado grande.*FIX"):
        leer_textos_dxf(ruta)


def test_un_dibujo_con_demasiados_textos_se_rechaza(tmp_path, monkeypatch):
    ruta = _escribir(tmp_path / "p.dxf", tabla_sintetica(["TD-Q1"], ["86"]))
    monkeypatch.setattr(modulo_dxf, "MAX_TEXTOS", 5)
    with pytest.raises(ErrorDatos, match=r"(?s)demasiados textos.*FIX"):
        leer_textos_dxf(ruta)


def test_leer_un_formato_sin_soporte_dice_que_formatos_si_sirven(tmp_path):
    ruta = tmp_path / "plano.xyz"
    ruta.write_bytes(b"x")
    with pytest.raises(ErrorDatos, match=r"(?s)\.xyz.*\.dxf"):
        leer_unifilar(ruta)


# --- bloques, láminas de papel, textos enormes y límites (revisiones de calidad y de seguridad) -------------------


def test_una_tabla_guardada_como_bloque_se_lee_con_su_posicion_real(tmp_path):
    def extra(doc, msp):
        bloque = doc.blocks.new("TABLA")
        for t in tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], general="TG-A"):
            bloque.add_text(t.valor, dxfattribs={"insert": (t.x, t.y), "height": t.altura, "layer": "CUADRO"})
        msp.add_blockref("TABLA", (5000, 7000))

    ruta = _escribir(tmp_path / "bloque.dxf", [], extra)
    textos = leer_textos_dxf(ruta)
    assert min(t.x for t in textos) >= 5000 and min(t.y for t in textos) < 7200
    t = leer_unifilar(ruta)
    assert [(x.nombre, x.general, x.potencia_instalada_kw) for x in t.tableros] == [
        ("TD-Q1", "TG-A", 86.0),
        ("TD-Q2", "TG-A", 70.0),
    ]


def test_una_tabla_en_una_lamina_de_papel_se_lee_y_no_se_mezcla_con_la_del_modelo(tmp_path):
    def extra(doc, msp):
        lamina = doc.layouts.new("LAMINA-1")
        for t in tabla_sintetica(["TD-B1", "TD-B2"], ["50", "40"], general="TG-B"):  # mismas coordenadas que el modelo
            lamina.add_text(t.valor, dxfattribs={"insert": (t.x, t.y), "height": t.altura, "layer": "CUADRO"})

    ruta = _escribir(tmp_path / "papel.dxf", tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], general="TG-A"), extra)
    t = leer_unifilar(ruta)
    assert {c.general: [x.nombre for x in c.columnas] for c in t.cuadros} == {
        "TG-A": ["TD-Q1", "TD-Q2"],
        "TG-B": ["TD-B1", "TD-B2"],
    }


def test_un_texto_enorme_se_omite_sin_leerlo_y_se_declara(tmp_path):
    def extra(doc, msp):
        msp.add_mtext("{\C1;AB}" * 20_000, dxfattribs={"insert": (0, 0), "char_height": 2.0})
        msp.add_text("X" * 5000, dxfattribs={"insert": (0, 5), "height": 1.0})

    ruta = _escribir(tmp_path / "enorme.dxf", tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"]), extra)
    import time

    inicio = time.perf_counter()
    lectura = modulo_dxf.leer_dxf(ruta)
    assert time.perf_counter() - inicio < 10.0
    assert lectura.omitidos_por_largo == 2
    assert all(len(t.valor) <= modulo_dxf.MAX_LARGO_TEXTO for t in lectura.textos)
    assert any("omitieron" in a for a in leer_unifilar(ruta).avisos)


def test_los_limites_de_lectura_son_los_que_dice_el_codigo():
    assert modulo_dxf.MAX_BYTES_DXF == 60 * 1024 * 1024
    assert modulo_dxf.MAX_TEXTOS == 100_000
