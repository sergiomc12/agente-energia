"""Lectura del archivo: separador, decimal con coma y codificación, sin romper el caso del local de ejemplo."""

import pandas as pd
import pytest

import agente_energia.datos.lectura as lectura
from agente_energia.datos.esquema import ErrorEsquema
from agente_energia.datos.lectura import leer_csv

FILAS = [
    ("2026-04-01 00:00", "Chiller 1", 12.5, 1234.56),
    ("2026-04-01 00:01", "Chiller 1", 13.25, 1235.81),
    ("2026-04-01 00:02", "Alumbrado, norte", 14.0, 1237.0),
]


def escribir(tmp_path, texto, codificacion="utf-8", nombre="datos.csv"):
    ruta = tmp_path / nombre
    ruta.write_bytes(texto.encode(codificacion))
    return ruta


def csv_con(separador, formato_numero, filas=FILAS, encabezado=("Fecha", "Punto", "Potencia", "Energía")):
    lineas = [separador.join(encabezado)]
    for fecha, punto, potencia, energia in filas:
        celdas = [
            fecha,
            f'"{punto}"' if separador in punto else punto,
            formato_numero(potencia),
            formato_numero(energia),
        ]
        lineas.append(separador.join(celdas))
    return "\n".join(lineas) + "\n"


def assert_accionable(error):
    mensaje = str(error.value)
    assert "ERROR" in mensaje and "WHY" in mensaje and "FIX" in mensaje


def test_el_caso_estandar_se_lee_igual_que_antes(tmp_path):
    ruta = escribir(tmp_path, csv_con(",", str))
    df, formato = leer_csv(ruta)
    esperado = pd.read_csv(ruta, encoding="utf-8-sig", low_memory=False)
    pd.testing.assert_frame_equal(df, esperado)
    assert formato.es_estandar and formato.separador == "," and formato.decimal == "."


@pytest.mark.parametrize("separador", [";", "\t", "|"])
def test_detecta_el_separador(tmp_path, separador):
    df, formato = leer_csv(escribir(tmp_path, csv_con(separador, str)))
    assert formato.separador == separador
    assert list(df.columns) == ["Fecha", "Punto", "Potencia", "Energía"]
    assert df["Potencia"].tolist() == [12.5, 13.25, 14.0]
    assert df["Punto"].tolist()[2] == "Alumbrado, norte"


def test_decimal_con_coma_y_punto_y_coma(tmp_path):
    texto = csv_con(";", lambda x: str(x).replace(".", ","))
    df, formato = leer_csv(escribir(tmp_path, texto))
    assert formato.decimal == "," and formato.separador == ";" and not formato.es_estandar
    assert df["Potencia"].tolist() == [12.5, 13.25, 14.0] and df["Energía"].iloc[0] == pytest.approx(1234.56)


def test_decimal_con_coma_y_separador_coma_cuando_los_numeros_van_entre_comillas(tmp_path):
    texto = csv_con(",", lambda x: f'"{str(x).replace(".", ",")}"')
    df, formato = leer_csv(escribir(tmp_path, texto))
    assert formato.separador == "," and formato.decimal == ","
    assert df["Potencia"].tolist() == [12.5, 13.25, 14.0]


def test_miles_con_punto_y_decimal_con_coma(tmp_path):
    filas = [("2026-04-01 00:00", "A", 1234.56, 1234567.5), ("2026-04-01 00:01", "A", 2345.5, 1234569.0)]

    def formato_es(x):
        return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

    df, formato = leer_csv(escribir(tmp_path, csv_con(";", formato_es, filas)))
    assert formato.decimal == "," and formato.miles == "."
    assert df["Potencia"].tolist() == [1234.56, 2345.5] and df["Energía"].tolist() == [1234567.5, 1234569.0]


def test_miles_con_punto_no_convierte_en_numero_una_fecha_con_puntos(tmp_path):
    filas = [("01.04.2026", "A", 1234.56, 10.5), ("02.04.2026", "A", 2345.5, 11.5)]

    def formato_es(x):
        return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

    df, _ = leer_csv(escribir(tmp_path, csv_con(";", formato_es, filas)))
    assert df["Fecha"].tolist() == ["01.04.2026", "02.04.2026"]  # sigue siendo texto
    assert df["Potencia"].tolist() == [1234.56, 2345.5]


def test_miles_con_coma_y_decimal_con_punto(tmp_path):
    filas = [("2026-04-01 00:00", "A", 1234.56, 1234567.5), ("2026-04-01 00:01", "A", 2345.5, 1234569.0)]
    texto = csv_con(";", lambda x: f"{x:,.2f}", filas)
    df, formato = leer_csv(escribir(tmp_path, texto))
    assert formato.decimal == "." and formato.miles == ","
    assert df["Energía"].tolist() == [1234567.5, 1234569.0]


def test_numeros_enteros_no_cambian_el_decimal_por_defecto(tmp_path):
    filas = [("2026-04-01 00:00", "A", 10, 1000), ("2026-04-01 00:01", "A", 11, 1001)]
    _, formato = leer_csv(escribir(tmp_path, csv_con(";", str, filas)))
    assert formato.decimal == "."


def test_utf8_con_bom_no_deja_el_caracter_en_el_encabezado(tmp_path):
    df, formato = leer_csv(escribir(tmp_path, csv_con(",", str), "utf-8-sig"))
    assert df.columns[0] == "Fecha" and formato.es_estandar


@pytest.mark.parametrize("codificacion", ["cp1252", "latin-1"])
def test_detecta_latin1_y_cp1252(tmp_path, codificacion):
    df, formato = leer_csv(escribir(tmp_path, csv_con(",", str), codificacion))
    assert df.columns[3] == "Energía" and formato.codificacion in ("cp1252", "latin-1")
    assert not formato.es_estandar


def test_detecta_utf16_con_bom(tmp_path):
    df, formato = leer_csv(escribir(tmp_path, csv_con("\t", str), "utf-16"))
    assert df.columns[3] == "Energía" and formato.separador == "\t" and formato.codificacion == "utf-16"


def test_un_byte_latin1_despues_de_la_muestra_se_resuelve_cayendo_a_cp1252(tmp_path, monkeypatch):
    monkeypatch.setattr(lectura, "TAMANO_MUESTRA", 64)
    texto = csv_con(",", str) + "2026-04-01 00:03,Año nuevo,1.0,2.0\n"
    df, formato = leer_csv(escribir(tmp_path, texto, "cp1252"))
    assert df["Punto"].iloc[-1] == "Año nuevo" and formato.codificacion == "cp1252"


def test_una_muestra_cortada_a_mitad_de_un_caracter_utf8_no_se_toma_por_latin1(tmp_path, monkeypatch):
    texto = "Fecha,Punto,Potencia,Energía\n2026-04-01 00:00,Niño ñandú,1.0,2.0\n2026-04-01 00:01,Niño ñandú,1.0,2.0\n"
    corte = texto.encode().index("ñ".encode()) + 1  # la muestra termina justo dentro de la primera «ñ»
    monkeypatch.setattr(lectura, "TAMANO_MUESTRA", corte)
    with pytest.raises(UnicodeDecodeError):
        texto.encode()[:corte].decode("utf-8")  # comprueba que el corte de verdad parte el carácter
    df, formato = leer_csv(escribir(tmp_path, texto))
    assert df["Punto"].iloc[0] == "Niño ñandú" and formato.codificacion == "utf-8-sig"


def test_los_parametros_fuerzan_lo_detectado(tmp_path):
    ruta = escribir(tmp_path, csv_con(";", lambda x: str(x).replace(".", ",")))
    df, formato = leer_csv(ruta, separador=";", decimal=",", codificacion="utf-8")
    assert formato.separador == ";" and df["Potencia"].tolist() == [12.5, 13.25, 14.0]
    df, formato = leer_csv(escribir(tmp_path, csv_con(";", str), "cp1252"), codificacion="latin-1")
    assert formato.codificacion == "latin-1"


def test_parametros_invalidos_dan_error_accionable(tmp_path):
    ruta = escribir(tmp_path, csv_con(",", str))
    for opciones in ({"separador": "ab"}, {"decimal": ";"}, {"codificacion": "no-existe"}):
        with pytest.raises(ErrorEsquema) as error:
            leer_csv(ruta, **opciones)
        assert_accionable(error)


def test_un_archivo_vacio_da_error_accionable(tmp_path):
    with pytest.raises(ErrorEsquema) as error:
        leer_csv(escribir(tmp_path, ""))
    assert_accionable(error)
    assert "vacío" in str(error.value)


def test_un_archivo_con_solo_espacios_o_bom_esta_vacio(tmp_path):
    with pytest.raises(ErrorEsquema) as error:
        leer_csv(escribir(tmp_path, "\n  \n", "utf-8-sig"))
    assert "vacío" in str(error.value)


def test_un_archivo_binario_da_error_accionable(tmp_path):
    ruta = tmp_path / "datos.csv"
    ruta.write_bytes(bytes(range(256)) * 20)
    with pytest.raises(ErrorEsquema) as error:
        leer_csv(ruta)
    assert_accionable(error)
    assert "binario" in str(error.value)


def test_un_excel_renombrado_da_error_que_dice_que_es_excel(tmp_path):
    ruta = tmp_path / "datos.csv"
    ruta.write_bytes(b"PK\x03\x04" + bytes(100))
    with pytest.raises(ErrorEsquema) as error:
        leer_csv(ruta)
    assert "Excel" in str(error.value)


def test_una_sola_columna_da_error_accionable(tmp_path):
    with pytest.raises(ErrorEsquema) as error:
        leer_csv(escribir(tmp_path, "medidor\nA\nB\nC\n"))
    assert_accionable(error)
    assert "una sola columna" in str(error.value)


def test_solo_el_encabezado_se_lee_como_tabla_sin_filas(tmp_path):
    df, _ = leer_csv(escribir(tmp_path, "Fecha,Punto,Potencia\n"))
    assert len(df) == 0 and list(df.columns) == ["Fecha", "Punto", "Potencia"]


def test_filas_con_distinto_numero_de_columnas_dan_error_accionable(tmp_path):
    texto = "Fecha,Punto,Potencia\n2026-04-01,A,1\n2026-04-01,A,1,9,9\n2026-04-02,A,1\n"
    with pytest.raises(ErrorEsquema) as error:
        leer_csv(escribir(tmp_path, texto, nombre="malo.csv"), separador=",")
    assert_accionable(error)


def test_un_archivo_que_no_existe_da_error_accionable(tmp_path):
    with pytest.raises(FileNotFoundError) as error:
        leer_csv(tmp_path / "no_existe.csv")
    assert "FIX" in str(error.value)


def test_una_ruta_que_es_una_carpeta_da_error_accionable(tmp_path):
    with pytest.raises(FileNotFoundError):
        leer_csv(tmp_path)


def test_describir_el_formato_nombra_lo_que_no_es_estandar(tmp_path):
    _, formato = leer_csv(escribir(tmp_path, csv_con(";", lambda x: str(x).replace(".", ",")), "cp1252"))
    descripcion = formato.describir()
    assert "';'" in descripcion and "decimal ','" in descripcion and "cp1252" in descripcion
