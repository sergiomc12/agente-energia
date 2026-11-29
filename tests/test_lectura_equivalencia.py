"""`cargar_csv` con archivos de otros locales da el MISMO resultado que con el CSV original (misma energía y puntos)."""

import pytest

from agente_energia.datos.carga import cargar_csv, normalizar
from agente_energia.datos.esquema import ErrorEsquema
from tests.csv_ajeno import (
    assert_mismo_resultado,
    con_encabezados,
    crudo_sintetico,
    encabezados_en_ingles,
    homogeneo,
    marca_de_tiempo,
    reescalar,
)


@pytest.fixture(scope="module")
def base():
    crudo = crudo_sintetico()
    salida, reporte = normalizar(crudo)
    return crudo, salida, reporte


def escribir(df, tmp_path, *, sep=",", decimal=".", encoding="utf-8", nombre="datos.csv"):
    ruta = tmp_path / nombre
    df.to_csv(ruta, index=False, sep=sep, decimal=decimal, encoding=encoding)
    return ruta


def test_el_csv_original_se_carga_igual_que_antes_y_sin_avisos_de_formato(base, tmp_path):
    crudo, esperado, _ = base
    salida, reporte = cargar_csv(escribir(crudo, tmp_path))
    assert_mismo_resultado(salida, esperado)
    assert reporte.formato_archivo == {"codificacion": "utf-8-sig", "separador": ",", "decimal": "."}
    assert not any("se leyó con" in aviso for aviso in reporte.advertencias)


@pytest.mark.parametrize(
    ("separador", "decimal", "codificacion"),
    [
        (";", ",", "cp1252"),
        (";", ",", "utf-8"),
        ("\t", ".", "utf-8-sig"),
        ("|", ".", "latin-1"),
        (";", ".", "utf-8"),
        ("\t", ",", "utf-16"),
    ],
)
def test_otros_separadores_decimales_y_codificaciones_dan_el_mismo_resultado(
    base, tmp_path, separador, decimal, codificacion
):
    crudo, esperado, _ = base
    ruta = escribir(crudo, tmp_path, sep=separador, decimal=decimal, encoding=codificacion)
    salida, reporte = cargar_csv(ruta)
    assert_mismo_resultado(salida, esperado)
    assert reporte.formato_archivo["separador"] == separador and reporte.formato_archivo["decimal"] == decimal
    assert any("se leyó con" in aviso for aviso in reporte.advertencias)
    assert reporte.columnas_ignoradas == ()  # los encabezados con tilde se leyeron bien


def test_un_local_distinto_en_todo_a_la_vez_da_el_mismo_resultado(base, tmp_path):
    crudo, esperado, _ = base
    en_w = reescalar(homogeneo(crudo), p=1000, q=1000, energia=1000, energia_reactiva=1000)
    otro = con_encabezados(
        marca_de_tiempo(en_w, "%d/%m/%Y %H:%M:%S", nombre="Fecha y hora"),
        encabezados_en_ingles(p="W", q="var", e="Wh", er="varh"),
    )
    otro = otro[list(reversed(otro.columns))].assign(Temperatura=21.5)
    ruta = escribir(otro, tmp_path, sep=";", decimal=",", encoding="cp1252")
    salida, reporte = cargar_csv(ruta, dayfirst=True)
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert reporte.columnas_ignoradas == ("Temperatura",)
    assert reporte.mapeo["marca_tiempo"] == "Fecha y hora" and reporte.mapeo["p_raw"] == "Active Power [W]"
    assert reporte.unidades_declaradas["p_raw"] == "W" and reporte.formato_tiempo == "dd/mm/aaaa HH:MM:SS"
    assert reporte.formato_archivo == {"codificacion": "cp1252", "separador": ";", "decimal": ","}
    assert reporte.filas_leidas == len(crudo)


def test_los_parametros_de_formato_y_mapeo_llegan_hasta_el_cargador(base, tmp_path):
    crudo, esperado, _ = base
    ingles = con_encabezados(homogeneo(crudo), encabezados_en_ingles()).assign(**{"Potencia activa total (W)": 1.0})
    ruta = escribir(ingles, tmp_path, sep=";", decimal=",", encoding="latin-1")
    with pytest.raises(ErrorEsquema) as error:
        cargar_csv(ruta)
    assert "mapeo" in str(error.value)
    salida, reporte = cargar_csv(
        ruta, mapeo={"p_raw": "Active Power [kW]"}, separador=";", decimal=",", codificacion="latin-1"
    )
    assert_mismo_resultado(salida, esperado, rtol=1e-6)
    assert "Potencia activa total (W)" in reporte.columnas_ignoradas


def test_archivo_de_un_solo_medidor_sin_columna_de_punto_con_punto_unico(base, tmp_path):
    crudo, _, _ = base
    uno = homogeneo(crudo)[homogeneo(crudo)["Punto de Medicion"] == "S1 General"]
    solo = con_encabezados(uno, encabezados_en_ingles()).drop(columns=["Meter ID", "Panel", "Device type"])
    ruta = escribir(solo, tmp_path)
    with pytest.raises(ErrorEsquema) as error:
        cargar_csv(ruta)
    assert "punto_unico" in str(error.value)
    salida, reporte = cargar_csv(ruta, punto_unico="Medidor general")
    assert reporte.puntos == ("Medidor general",) and len(salida) > 4000


def test_un_archivo_vacio_da_error_accionable(tmp_path):
    ruta = tmp_path / "vacio.csv"
    ruta.write_bytes(b"")
    with pytest.raises(ErrorEsquema) as error:
        cargar_csv(ruta)
    assert "vacío" in str(error.value) and "FIX" in str(error.value)


def test_un_archivo_binario_da_error_accionable(tmp_path):
    ruta = tmp_path / "binario.csv"
    ruta.write_bytes(bytes(range(256)) * 50)
    with pytest.raises(ErrorEsquema) as error:
        cargar_csv(ruta)
    assert "binario" in str(error.value)


def test_un_archivo_de_una_sola_columna_da_error_accionable(tmp_path):
    ruta = tmp_path / "una.csv"
    ruta.write_text("medidor\nA\nB\nC\n", encoding="utf-8")
    with pytest.raises(ErrorEsquema) as error:
        cargar_csv(ruta)
    assert "una sola columna" in str(error.value) and "FIX" in str(error.value)


def test_un_archivo_en_formato_ancho_da_error_que_lo_dice(base, tmp_path):
    crudo, _, _ = base
    pivote = crudo.assign(ts=crudo["Fecha"] + " " + crudo["Hora"]).pivot_table(
        index="ts", columns="Punto de Medicion", values="Potencia activa total", aggfunc="first"
    )
    ruta = escribir(pivote.reset_index(), tmp_path)
    with pytest.raises(ErrorEsquema) as error:
        cargar_csv(ruta)
    mensaje = str(error.value)
    assert "formato ancho" in mensaje and "S1 Chiller" in mensaje and "una fila por lectura" in mensaje


def test_fechas_ambiguas_sin_evidencia_en_un_archivo_piden_dayfirst(tmp_path):
    ruta = tmp_path / "un_dia.csv"
    lineas = ["Timestamp,Meter ID,Total kW,kWh imported"]
    lineas += [f"03/04/2026 {m // 60:02d}:{m % 60:02d},A,100,{1000 + m}" for m in range(120)]
    ruta.write_text("\n".join(lineas) + "\n", encoding="utf-8")
    with pytest.raises(ErrorEsquema) as error:
        cargar_csv(ruta)
    assert "dayfirst" in str(error.value)
    salida, reporte = cargar_csv(ruta, dayfirst=False)
    assert salida["ts"].min().month == 3 and reporte.formato_tiempo == "mm/dd/aaaa HH:MM"


def test_un_archivo_que_no_existe_conserva_el_mensaje_de_siempre(tmp_path):
    with pytest.raises(FileNotFoundError) as error:
        cargar_csv(tmp_path / "no_existe.csv")
    assert "AGENTE_DATOS_DIR" in str(error.value)
