"""F06: esquema genérico del recibo, unidades y lectura de PDF (con textos y PDF inventados)."""

import sys
import warnings

import pytest
from pydantic import ValidationError

from agente_energia.errores import ErrorDatos
from agente_energia.recibos import (
    Concepto,
    Factura,
    Medida,
    Periodo,
    Recibo,
    leer_texto_pdf,
    serie_energia_kwh,
)
from agente_energia.recibos import pdf as modulo_pdf
from agente_energia.recibos.unidades import clasificar_unidad, denominador_de_precio, es_centimos
from tests.recibos_ejemplos import JSON_A, JSON_B, construir_pdf, copia


def recibo_minimo(**cambios):
    datos = {"facturas": [{"moneda": "USD", "conceptos": [{"descripcion": "Energía", "importe": 10.0}]}]}
    datos.update(cambios)
    return Recibo.model_validate(datos)


def assert_error_accionable(exc: ErrorDatos):
    mensaje = str(exc)
    assert "ERROR:" in mensaje and "WHY:" in mensaje and "FIX:" in mensaje


# --------------------------------------------------------------------------------------- esquema


def test_un_recibo_completo_se_valida_y_conserva_las_tuplas():
    recibo = Recibo.model_validate(JSON_A)
    assert len(recibo.facturas) == 2
    assert isinstance(recibo.facturas, tuple) and isinstance(recibo.facturas[0].conceptos, tuple)
    assert recibo.periodo == Periodo(mes=3, anio=2025)
    assert recibo.facturas[0].conceptos[0].unidad == "MWh"


def test_lo_que_no_figura_queda_en_none_y_no_se_inventa():
    recibo = recibo_minimo()
    assert recibo.periodo is None
    assert recibo.energia_activa_total is None and recibo.demanda_maxima is None
    assert recibo.precio_exceso_reactiva is None
    assert recibo.facturas[0].subtotal is None and recibo.facturas[0].igv is None
    assert recibo.facturas[0].conceptos[0].cantidad is None


def test_el_recibo_es_inmutable():
    recibo = Recibo.model_validate(JSON_B)
    with pytest.raises(ValidationError):
        recibo.periodo = Periodo(mes=1, anio=2020)
    with pytest.raises(ValidationError):
        recibo.facturas[0].conceptos[0].importe = 1.0


@pytest.mark.parametrize(
    ("impresa", "esperada"),
    [("US$", "USD"), ("usd", "USD"), ("S/", "PEN"), ("S/.", "PEN"), ("soles", "PEN"), ("€", "EUR"), ("cop", "COP")],
)
def test_la_moneda_se_normaliza_a_codigo(impresa, esperada):
    assert Factura(moneda=impresa, conceptos=()).moneda == esperada


def test_una_moneda_vacia_se_rechaza():
    with pytest.raises(ValidationError):
        Factura(moneda="  ", conceptos=())


@pytest.mark.parametrize("mes", [0, 13, -1])
def test_un_mes_fuera_de_rango_se_rechaza(mes):
    with pytest.raises(ValidationError):
        Periodo(mes=mes, anio=2025)


def test_un_anio_absurdo_se_rechaza():
    with pytest.raises(ValidationError):
        Periodo(mes=3, anio=25)


@pytest.mark.parametrize("valor", [float("nan"), float("inf")])
def test_las_cifras_no_finitas_se_rechazan(valor):
    with pytest.raises(ValidationError):
        Concepto(descripcion="x", importe=valor)


def test_un_importe_con_separador_de_miles_se_rechaza_para_que_el_modelo_lo_corrija():
    with pytest.raises(ValidationError):
        Concepto.model_validate({"descripcion": "x", "importe": "1,234.56"})


def test_un_recibo_sin_facturas_se_rechaza():
    with pytest.raises(ValidationError):
        Recibo.model_validate({"facturas": []})


@pytest.mark.parametrize("unidad", ["", "   "])
def test_una_medida_necesita_unidad(unidad):
    with pytest.raises(ValidationError):
        Medida(valor=1.0, unidad=unidad)


def test_un_recibo_construido_sin_validar_y_con_unidad_desconocida_da_un_error_accionable():
    sin_validar = Recibo.model_construct(facturas=(), energia_activa_total=Medida(valor=1.0, unidad="GJ"), periodo=None)
    with pytest.raises(ErrorDatos) as exc:
        sin_validar.energia_mensual_kwh()
    assert_error_accionable(exc.value)


def test_los_campos_desconocidos_se_ignoran():
    datos = copia(JSON_B)
    datos["cliente"] = "No pedido"
    assert not hasattr(Recibo.model_validate(datos), "cliente")


def test_una_energia_en_unidad_de_potencia_se_rechaza():
    datos = copia(JSON_B)
    datos["energia_activa_total"] = {"valor": 10000.0, "unidad": "kW"}
    with pytest.raises(ValidationError, match="energia_activa_total"):
        Recibo.model_validate(datos)


def test_una_unidad_desconocida_en_una_magnitud_de_energia_se_rechaza():
    datos = copia(JSON_B)
    datos["energia_punta"] = {"valor": 10.0, "unidad": "GJ"}
    with pytest.raises(ValidationError, match="energia_punta"):
        Recibo.model_validate(datos)


def test_el_precio_de_la_reactiva_acepta_unidades_de_precio():
    recibo = Recibo.model_validate(JSON_A)
    assert recibo.precio_exceso_reactiva == Medida(valor=3.0, unidad="ctm. S/./kVarh")


# ------------------------------------------------------------------- energía mensual normalizada


def test_la_energia_en_mwh_se_normaliza_a_kwh_y_deja_constancia():
    energia = Recibo.model_validate(JSON_A).energia_mensual_kwh()
    assert energia is not None
    assert energia.kwh == pytest.approx(100_000.0)
    assert energia.periodo == "2025-03"
    assert energia.valor_original == 100.0 and energia.unidad_original == "MWh"
    assert energia.factor_conversion == 1000.0
    assert "MWh" in energia.nota and "1000" in energia.nota


def test_la_energia_en_kwh_no_se_convierte_pero_lo_dice():
    energia = Recibo.model_validate(JSON_B).energia_mensual_kwh()
    assert energia.kwh == pytest.approx(10_000.0) and energia.factor_conversion == 1.0
    assert energia.periodo == "2025-09"
    assert "sin conversión" in energia.nota


def test_sin_energia_no_hay_energia_mensual():
    assert recibo_minimo(periodo={"mes": 1, "anio": 2025}).energia_mensual_kwh() is None


def test_sin_periodo_la_energia_mensual_no_inventa_uno():
    energia = recibo_minimo(energia_activa_total={"valor": 5.0, "unidad": "MWh"}).energia_mensual_kwh()
    assert energia.periodo is None and energia.kwh == pytest.approx(5000.0)


def test_la_serie_para_conciliar_usa_periodos_mensuales_y_kwh():
    serie = serie_energia_kwh([Recibo.model_validate(JSON_B), Recibo.model_validate(JSON_A)])
    assert [str(p) for p in serie.index] == ["2025-03", "2025-09"]
    assert list(serie.to_numpy()) == pytest.approx([100_000.0, 10_000.0])


def test_la_serie_omite_los_recibos_sin_energia():
    serie = serie_energia_kwh([Recibo.model_validate(JSON_A), recibo_minimo(periodo={"mes": 5, "anio": 2025})])
    assert [str(p) for p in serie.index] == ["2025-03"]


def test_la_serie_rechaza_un_periodo_repetido():
    with pytest.raises(ErrorDatos) as exc:
        serie_energia_kwh([Recibo.model_validate(JSON_A), Recibo.model_validate(JSON_A)])
    assert_error_accionable(exc.value)


def test_la_serie_rechaza_un_recibo_con_energia_pero_sin_periodo():
    sin_periodo = recibo_minimo(energia_activa_total={"valor": 5.0, "unidad": "kWh"})
    with pytest.raises(ErrorDatos) as exc:
        serie_energia_kwh([sin_periodo])
    assert_error_accionable(exc.value)


# --------------------------------------------------------------------------------------- unidades


@pytest.mark.parametrize(
    ("unidad", "esperada"),
    [
        ("kWh", ("energia", 1.0)),
        ("MWh", ("energia", 1000.0)),
        (" mwh ", ("energia", 1000.0)),
        ("Wh", ("energia", 0.001)),
        ("kW", ("potencia", 1.0)),
        ("MW", ("potencia", 1000.0)),
        ("kW-mes", ("potencia", 1.0)),
        ("kVArh", ("reactiva", 1.0)),
        ("MVArh", ("reactiva", 1000.0)),
        ("kVAr h", ("reactiva", 1.0)),
    ],
)
def test_clasifica_unidades_conocidas(unidad, esperada):
    assert clasificar_unidad(unidad) == esperada


@pytest.mark.parametrize("unidad", [None, "", "GJ", "-", "US$"])
def test_una_unidad_desconocida_no_se_clasifica(unidad):
    assert clasificar_unidad(unidad) is None


@pytest.mark.parametrize(
    ("unidad_precio", "denominador"),
    [
        ("US$/MWh", "MWh"),
        ("ctm. S/./kWh", "kWh"),
        ("S//MWh", "MWh"),
        ("S/./kW", "kW"),
        (None, None),
        ("sin barra", None),
    ],
)
def test_denominador_de_la_unidad_de_precio(unidad_precio, denominador):
    assert denominador_de_precio(unidad_precio) == denominador


@pytest.mark.parametrize(
    ("unidad_precio", "esperado"),
    [("ctm. S/./kWh", True), ("Ctms S/./kWh", True), ("cént. US$/kWh", True), ("S/./kWh", False), (None, False)],
)
def test_detecta_precios_en_centimos(unidad_precio, esperado):
    assert es_centimos(unidad_precio) is esperado


# ------------------------------------------------------------------------------------ lectura PDF


def test_lee_el_texto_de_un_pdf_sin_importar_la_extension(tmp_path):
    ruta = tmp_path / "recibo.dat"
    ruta.write_bytes(construir_pdf(["Total a pagar S/ 4.882,31\nEnergía activa"]))
    texto = leer_texto_pdf(ruta)
    assert "4.882,31" in texto and "Energía activa" in texto


def test_acepta_la_ruta_como_cadena_y_une_las_paginas(tmp_path):
    ruta = tmp_path / "dos.pdf"
    ruta.write_bytes(construir_pdf(["Pagina uno del recibo", "Pagina dos del recibo"]))
    texto = leer_texto_pdf(str(ruta))
    assert texto.index("Pagina uno") < texto.index("Pagina dos")


def test_un_pdf_sin_texto_pide_ocr_y_no_inventa(tmp_path):
    ruta = tmp_path / "escaneado.pdf"
    ruta.write_bytes(construir_pdf([""]))
    with pytest.raises(ErrorDatos) as exc:
        leer_texto_pdf(ruta)
    assert_error_accionable(exc.value)
    assert "OCR" in str(exc.value) and "visión" in str(exc.value)


def test_un_pdf_con_una_pagina_sin_texto_avisa(tmp_path):
    ruta = tmp_path / "mixto.pdf"
    ruta.write_bytes(construir_pdf(["Pagina con texto suficiente", ""]))
    with pytest.warns(UserWarning, match="página 2"):
        texto = leer_texto_pdf(ruta)
    assert "Pagina con texto" in texto


def test_un_pdf_con_todas_las_paginas_con_texto_no_avisa(tmp_path):
    ruta = tmp_path / "bien.pdf"
    ruta.write_bytes(construir_pdf(["Pagina con texto suficiente"]))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        leer_texto_pdf(ruta)


def test_un_archivo_vacio_da_un_error_accionable(tmp_path):
    ruta = tmp_path / "vacio.pdf"
    ruta.write_bytes(b"")
    with pytest.raises(ErrorDatos) as exc:
        leer_texto_pdf(ruta)
    assert_error_accionable(exc.value)
    assert "vacío" in str(exc.value)


def test_un_archivo_que_no_es_pdf_se_rechaza_aunque_se_llame_pdf(tmp_path):
    ruta = tmp_path / "foto.pdf"
    ruta.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
    with pytest.raises(ErrorDatos) as exc:
        leer_texto_pdf(ruta)
    assert_error_accionable(exc.value)
    assert "%PDF" in str(exc.value)


def test_un_pdf_con_cabecera_pero_corrupto_se_rechaza(tmp_path):
    ruta = tmp_path / "roto.pdf"
    ruta.write_bytes(b"%PDF-1.4\nesto no es un pdf de verdad\n")
    with pytest.raises(ErrorDatos) as exc:
        leer_texto_pdf(ruta)
    assert_error_accionable(exc.value)


def test_una_ruta_inexistente_da_un_error_accionable(tmp_path):
    with pytest.raises(ErrorDatos) as exc:
        leer_texto_pdf(tmp_path / "no_existe.pdf")
    assert_error_accionable(exc.value)


def test_un_directorio_no_es_un_pdf(tmp_path):
    with pytest.raises(ErrorDatos) as exc:
        leer_texto_pdf(tmp_path)
    assert_error_accionable(exc.value)


def test_un_archivo_demasiado_grande_se_rechaza(tmp_path, monkeypatch):
    ruta = tmp_path / "grande.pdf"
    ruta.write_bytes(construir_pdf(["Pagina con texto suficiente"]))
    monkeypatch.setattr(modulo_pdf, "MAX_BYTES", 100)
    with pytest.raises(ErrorDatos) as exc:
        leer_texto_pdf(ruta)
    assert_error_accionable(exc.value)


def test_sin_pypdfium2_el_error_dice_como_instalarlo(tmp_path, monkeypatch):
    ruta = tmp_path / "bien.pdf"
    ruta.write_bytes(construir_pdf(["Pagina con texto suficiente"]))
    monkeypatch.setitem(sys.modules, "pypdfium2", None)
    with pytest.raises(ErrorDatos) as exc:
        leer_texto_pdf(ruta)
    assert_error_accionable(exc.value)
    assert "agente-energia[recibos]" in str(exc.value)


def test_un_pdf_con_demasiadas_paginas_se_rechaza(tmp_path, monkeypatch):
    ruta = tmp_path / "largo.pdf"
    ruta.write_bytes(construir_pdf(["Pagina con texto suficiente"] * 3))
    monkeypatch.setattr(modulo_pdf, "MAX_PAGINAS", 2)
    with pytest.raises(ErrorDatos) as exc:
        leer_texto_pdf(ruta)
    assert_error_accionable(exc.value)
    assert "3 páginas" in str(exc.value)
