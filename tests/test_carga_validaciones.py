"""Validaciones de entrada: un dato malo debe dar un error claro, no un número plausible pero falso."""

import pytest

from agente_energia.datos.carga import carpeta_datos, normalizar
from agente_energia.datos.esquema import ErrorEsquema
from tests.conftest import DISP_600A, DISP_4000A, fila


def filas_validas(n=200, **extra):
    return [
        fila(
            "2026-04-01", f"{i // 60:02d}:{i % 60:02d}", "A", DISP_4000A, p=0.1, q=1.0, kwh=100.0 + i, **extra
        )
        for i in range(n)
    ]


def test_fecha_vacia_da_error_con_el_numero_de_filas(crudo):
    filas = filas_validas(5)
    filas[2]["Fecha"] = None
    with pytest.raises(ErrorEsquema) as error:
        normalizar(crudo(filas))
    mensaje = str(error.value)
    assert "1 fila" in mensaje and "FIX" in mensaje


def test_formato_de_fecha_distinto_de_aaaa_mm_dd_da_error(crudo):
    filas = filas_validas(3)
    filas[0]["Fecha"] = "01/04/2026"
    with pytest.raises(ErrorEsquema):
        normalizar(crudo(filas))


def test_decimales_con_coma_dan_un_error_accionable(crudo):
    filas = filas_validas(10)
    for f in filas:
        f["Potencia activa total"] = "0,1"
    with pytest.raises(ErrorEsquema) as error:
        normalizar(crudo(filas))
    assert "coma" in str(error.value) and "Potencia activa total" in str(error.value)


def test_pocos_valores_ilegibles_se_cuentan_en_el_reporte(crudo):
    filas = filas_validas(200)
    filas[7]["Potencia activa total"] = "N/A"
    _, reporte = normalizar(crudo(filas))
    assert reporte.valores_ilegibles == 1


def test_un_archivo_sin_filas_da_error(crudo):
    with pytest.raises(ErrorEsquema) as error:
        normalizar(crudo([]))
    assert "sin filas" in str(error.value)


def test_punto_vacio_da_error(crudo):
    filas = filas_validas(3)
    filas[1]["Punto de Medicion"] = None
    with pytest.raises(ErrorEsquema) as error:
        normalizar(crudo(filas))
    assert "Punto de Medicion" in str(error.value)


def test_dispositivo_vacio_da_error(crudo):
    filas = filas_validas(3)
    filas[1]["Dispositivo"] = None
    with pytest.raises(ErrorEsquema) as error:
        normalizar(crudo(filas))
    assert "Dispositivo" in str(error.value)


def test_un_punto_con_dos_dispositivos_distintos_da_error(crudo):
    filas = [
        fila("2026-04-01", "00:00", "Gral", DISP_4000A, p=0.1, q=1.0, kwh=100.0),
        fila("2026-04-01", "00:00", "Gral", DISP_600A, p=50.0, q=1.0, kwh=50.0),
    ]
    with pytest.raises(ErrorEsquema) as error:
        normalizar(crudo(filas))
    assert "Gral" in str(error.value) and "FIX" in str(error.value)


def test_carpeta_datos_lee_la_variable_de_entorno(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTE_DATOS_DIR", str(tmp_path))
    assert carpeta_datos() == tmp_path


def test_carpeta_datos_sin_variable_da_un_error_accionable(monkeypatch):
    monkeypatch.delenv("AGENTE_DATOS_DIR", raising=False)
    with pytest.raises(FileNotFoundError) as error:
        carpeta_datos()
    assert "AGENTE_DATOS_DIR" in str(error.value) and "FIX" in str(error.value)


def test_carpeta_datos_con_ruta_inexistente_da_un_error_accionable(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTE_DATOS_DIR", str(tmp_path / "no_existe"))
    with pytest.raises(FileNotFoundError) as error:
        carpeta_datos()
    assert "FIX" in str(error.value)
