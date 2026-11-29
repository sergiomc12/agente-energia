"""Casos límite de la lectura del archivo: codificaciones raras, opciones forzadas que no cuadran y miles."""

import pytest

from agente_energia.datos.carga import cargar_csv
from agente_energia.datos.esquema import ErrorEsquema
from agente_energia.datos.lectura import leer_csv


def assert_accionable(error):
    mensaje = str(error.value)
    assert "ERROR" in mensaje and "WHY" in mensaje and "FIX" in mensaje


def test_un_byte_que_cp1252_no_define_cae_a_latin1(tmp_path):
    ruta = tmp_path / "raro.csv"
    ruta.write_bytes(b"Fecha,Punto,Potencia\n2026-04-01 00:00,Sensor \x81,1.5\n")  # 0x81 no existe en cp1252
    df, formato = leer_csv(ruta)
    assert formato.codificacion == "latin-1" and df["Punto"].iloc[0] == "Sensor \x81"


def test_una_codificacion_forzada_que_no_cuadra_da_error_accionable(tmp_path):
    ruta = tmp_path / "datos.csv"
    ruta.write_text("Fecha,Punto\n2026-04-01,Añá\n", encoding="utf-8")
    with pytest.raises(ErrorEsquema) as error:
        leer_csv(ruta, codificacion="ascii")
    assert_accionable(error)
    assert "codificacion" in str(error.value)


def test_un_separador_forzado_que_deja_una_sola_columna_da_error_accionable(tmp_path):
    ruta = tmp_path / "datos.csv"
    ruta.write_text("Fecha,Punto,Potencia\n2026-04-01,A,1\n", encoding="utf-8")
    with pytest.raises(ErrorEsquema) as error:
        leer_csv(ruta, separador=";")
    assert_accionable(error)
    assert "una sola columna" in str(error.value)


def test_un_archivo_utf16_con_solo_el_bom_esta_vacio(tmp_path):
    ruta = tmp_path / "vacio16.csv"
    ruta.write_bytes(b"\xff\xfe")
    with pytest.raises(ErrorEsquema) as error:
        leer_csv(ruta)
    assert "vacío" in str(error.value)


def test_utf16_sin_bom_se_rechaza_con_un_error_que_dice_como_forzarlo(tmp_path):
    ruta = tmp_path / "sin_bom.csv"
    ruta.write_bytes("Fecha,Punto,Potencia\n2026-04-01,A,1.5\n".encode("utf-16-le"))
    with pytest.raises(ErrorEsquema) as error:
        leer_csv(ruta)
    assert "utf-16-le" in str(error.value)


def test_utf16_sin_bom_se_lee_si_se_fuerza_la_codificacion(tmp_path):
    ruta = tmp_path / "sin_bom.csv"
    ruta.write_bytes("Fecha,Punto,Potencia\n2026-04-01,A,1.5\n".encode("utf-16-le"))
    df, formato = leer_csv(ruta, codificacion="utf-16-le")
    assert df["Potencia"].tolist() == [1.5] and formato.codificacion == "utf-16-le"


def test_miles_con_una_columna_totalmente_vacia_no_rompe(tmp_path):
    ruta = tmp_path / "datos.csv"
    ruta.write_text("Fecha;Punto;Potencia;Vacia\n2026-04-01 00:00;A;1.234,5;\n2026-04-01 00:01;A;2.345,5;\n", "utf-8")
    df, formato = leer_csv(ruta)
    assert formato.miles == "." and df["Potencia"].tolist() == [1234.5, 2345.5]
    assert df["Vacia"].isna().all()
    assert "miles '.'" in formato.describir()


def test_el_reporte_de_carga_menciona_los_miles(tmp_path):
    lineas = ["Timestamp;Meter ID;Total kW;kWh imported"]
    lineas += [f"2026-04-01 {m // 60:02d}:{m % 60:02d};A;1.234,5;{1000 + m},5" for m in range(120)]
    ruta = tmp_path / "miles.csv"
    ruta.write_text("\n".join(lineas) + "\n", encoding="utf-8")
    salida, reporte = cargar_csv(ruta)
    assert reporte.formato_archivo["decimal"] == "," and reporte.formato_archivo["miles"] == "."
    assert salida["kw"].iloc[0] == pytest.approx(1234.5)
    assert any("miles" in aviso for aviso in reporte.advertencias)
