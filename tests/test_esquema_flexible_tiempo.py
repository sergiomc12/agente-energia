"""Marca de tiempo de otros locales: formatos ISO y de calendario, segundos, zona y fechas ambiguas."""

import pandas as pd
import pytest

from agente_energia.datos.esquema import ErrorEsquema
from agente_energia.datos.tiempo import parsear_marca_de_tiempo


def texto(*valores):
    return pd.Series(list(valores), dtype="string")


def serie_diaria(formato_dia, dias=7, minutos=3, puntos=("A", "B")):
    """Texto de fechas día a día (un bloque cronológico por punto) y la columna de puntos."""
    valores, claves = [], []
    for punto in puntos:
        for dia in range(1, dias + 1):
            for minuto in range(minutos):
                valores.append(f"{formato_dia.format(dia=dia)} 00:0{minuto}")
                claves.append(punto)
    return texto(*valores), pd.Series(claves)


def test_el_formato_del_local_de_ejemplo_no_da_avisos():
    resultado = parsear_marca_de_tiempo(texto("2026-04-01 00:05", "2026-04-01 00:06"))
    assert resultado.ts.tolist() == [pd.Timestamp("2026-04-01 00:05"), pd.Timestamp("2026-04-01 00:06")]
    assert resultado.avisos == () and not resultado.solo_fecha
    assert resultado.descripcion == "aaaa-mm-dd HH:MM"


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [
        ("2026-04-01T00:05:00", "2026-04-01 00:05"),
        ("2026-04-01T00:05", "2026-04-01 00:05"),
        ("2026-04-01 00:05:00", "2026-04-01 00:05"),
        ("2026-04-01 00:05:00.250", "2026-04-01 00:05"),
        ("2026-04-01T00:05:00,250", "2026-04-01 00:05"),
        ("2026/04/01 00:05", "2026-04-01 00:05"),
        ("13/04/2026 10:30", "2026-04-13 10:30"),
        ("13/04/2026 10:30:15", "2026-04-13 10:30"),
        ("13-04-2026 10:30", "2026-04-13 10:30"),
        ("13.04.2026 10:30", "2026-04-13 10:30"),
        ("04/13/2026 10:30", "2026-04-13 10:30"),
        ("4/13/2026 9:05:00", "2026-04-13 09:05"),
        ("  2026-04-01 00:05  ", "2026-04-01 00:05"),
    ],
)
def test_formatos_aceptados_no_ambiguos(valor, esperado):
    assert parsear_marca_de_tiempo(texto(valor)).ts.iloc[0] == pd.Timestamp(esperado)


def test_con_zona_horaria_se_conserva_la_hora_escrita_y_se_avisa():
    resultado = parsear_marca_de_tiempo(texto("2026-04-01T18:00:00-05:00", "2026-04-01T19:00:00-05:00"))
    assert resultado.ts.iloc[0] == pd.Timestamp("2026-04-01 18:00")  # no se convierte a UTC: la hora punta es local
    assert resultado.ts.dt.tz is None
    assert any("zona" in aviso for aviso in resultado.avisos)


def test_con_z_de_utc_el_aviso_dice_que_las_horas_podrian_estar_corridas():
    resultado = parsear_marca_de_tiempo(texto("2026-04-01T23:00:00Z", "2026-04-01T23:01:00Z"))
    assert resultado.ts.iloc[0] == pd.Timestamp("2026-04-01 23:00")
    assert any("UTC" in aviso for aviso in resultado.avisos)


def test_los_segundos_se_truncan_al_minuto_y_se_avisa_cuantas_marcas_cambiaron():
    resultado = parsear_marca_de_tiempo(texto("2026-04-01 00:00:00", "2026-04-01 00:00:45", "2026-04-01 00:01:59"))
    assert resultado.ts.tolist() == [pd.Timestamp("2026-04-01 00:00")] * 2 + [pd.Timestamp("2026-04-01 00:01")]
    assert any("segundos" in aviso and "2" in aviso for aviso in resultado.avisos)


def test_segundos_en_cero_no_dan_aviso():
    resultado = parsear_marca_de_tiempo(texto("2026-04-01 00:00:00", "2026-04-01 00:01:00"))
    assert resultado.avisos == ()


def test_si_el_dia_pasa_de_12_el_orden_no_es_ambiguo_aunque_otras_filas_lo_parezcan():
    resultado = parsear_marca_de_tiempo(texto("01/04/2026 00:00", "02/04/2026 00:00", "13/04/2026 00:00"))
    assert resultado.ts.tolist()[0] == pd.Timestamp("2026-04-01") and resultado.avisos == ()


def test_fechas_ambiguas_se_deciden_con_la_serie_creciente_dia_primero():
    valores, puntos = serie_diaria("{dia:02d}/04/2026")
    resultado = parsear_marca_de_tiempo(valores, grupos=puntos)
    assert resultado.ts.iloc[0] == pd.Timestamp("2026-04-01 00:00")
    assert resultado.ts.max() == pd.Timestamp("2026-04-07 00:02")
    assert any("ambigua" in aviso and "dd/mm/aaaa" in aviso and "dayfirst" in aviso for aviso in resultado.avisos)


def test_fechas_ambiguas_se_deciden_con_la_serie_creciente_mes_primero():
    valores, puntos = serie_diaria("04/{dia:02d}/2026")
    resultado = parsear_marca_de_tiempo(valores, grupos=puntos)
    assert resultado.ts.iloc[0] == pd.Timestamp("2026-04-01 00:00")
    assert resultado.ts.max() == pd.Timestamp("2026-04-07 00:02")
    assert any("mm/dd/aaaa" in aviso for aviso in resultado.avisos)


def test_fechas_ambiguas_se_deciden_tambien_sin_columna_de_grupos():
    valores, _ = serie_diaria("{dia:02d}/04/2026", puntos=("A",))
    assert parsear_marca_de_tiempo(valores).ts.max() == pd.Timestamp("2026-04-07 00:02")


def test_el_orden_que_deja_la_serie_ordenada_gana_aunque_el_salto_sea_igual():
    # 02/01 y luego 01/02: día primero da 2 ene -> 1 feb (creciente); mes primero da 1 feb -> 2 ene (retrocede)
    valores = texto("02/01/2026 00:00", "01/02/2026 00:00", "02/01/2026 00:01", "01/02/2026 00:01")
    claves = pd.Series(["A", "A", "B", "B"])
    resultado = parsear_marca_de_tiempo(valores, grupos=claves)
    assert resultado.ts.iloc[0] == pd.Timestamp("2026-01-02")


def test_fechas_ambiguas_sin_evidencia_piden_dayfirst_en_vez_de_adivinar():
    valores = texto(*[f"03/04/2026 {h:02d}:00" for h in range(6)])
    with pytest.raises(ErrorEsquema) as error:
        parsear_marca_de_tiempo(valores)
    mensaje = str(error.value)
    assert "ERROR" in mensaje and "WHY" in mensaje and "FIX" in mensaje
    assert "dayfirst" in mensaje and "03/04/2026" in mensaje


def test_dayfirst_fuerza_el_orden_de_las_fechas_ambiguas():
    valores = texto("03/04/2026 10:00", "03/04/2026 10:01")
    dia_primero = parsear_marca_de_tiempo(valores, dayfirst=True)
    mes_primero = parsear_marca_de_tiempo(valores, dayfirst=False)
    assert dia_primero.ts.iloc[0] == pd.Timestamp("2026-04-03 10:00")
    assert mes_primero.ts.iloc[0] == pd.Timestamp("2026-03-04 10:00")
    assert dia_primero.avisos == ()  # el usuario lo indicó: no hay nada que advertir


def test_dayfirst_que_contradice_los_datos_da_error_de_filas_invalidas():
    with pytest.raises(ErrorEsquema) as error:
        parsear_marca_de_tiempo(texto("04/13/2026 10:00", "04/14/2026 10:00"), dayfirst=True)
    assert "inválida" in str(error.value)


def test_dayfirst_no_afecta_a_las_fechas_iso():
    resultado = parsear_marca_de_tiempo(texto("2026-04-03 10:00"), dayfirst=True)
    assert resultado.ts.iloc[0] == pd.Timestamp("2026-04-03 10:00")


def test_filas_invalidas_se_cuentan_y_se_dan_ejemplos():
    with pytest.raises(ErrorEsquema) as error:
        parsear_marca_de_tiempo(texto("2026-04-01 00:00", "mañana", None), nombre="Fecha u Hora")
    mensaje = str(error.value)
    assert "2 filas" in mensaje and "mañana" in mensaje and "FIX" in mensaje and "dd/mm/aaaa" in mensaje


def test_una_fila_invalida_se_dice_en_singular():
    with pytest.raises(ErrorEsquema) as error:
        parsear_marca_de_tiempo(texto("2026-04-01 00:00", None))
    assert "1 fila " in str(error.value)


def test_mezclar_formatos_en_una_columna_es_un_error_no_una_lectura_fila_a_fila():
    with pytest.raises(ErrorEsquema):
        parsear_marca_de_tiempo(texto("01/04/2026 00:00", "2026-04-01 00:01", "2026-04-01 00:02"))


def test_anios_de_dos_digitos_no_se_aceptan():
    with pytest.raises(ErrorEsquema):
        parsear_marca_de_tiempo(texto("13/04/26 00:00", "14/04/26 00:00"))


def test_meses_en_letras_no_se_aceptan_y_el_error_lista_los_formatos_validos():
    with pytest.raises(ErrorEsquema) as error:
        parsear_marca_de_tiempo(texto("Apr 1, 2026 00:00", "Apr 1, 2026 00:01"))
    assert "AAAA-MM-DD" in str(error.value)


def test_una_columna_solo_con_hora_da_error_porque_falta_la_fecha():
    with pytest.raises(ErrorEsquema):
        parsear_marca_de_tiempo(texto("00:05", "00:06"))


def test_solo_fecha_se_acepta_a_medianoche_y_se_marca():
    resultado = parsear_marca_de_tiempo(texto("2026-04-01", "2026-04-02"))
    assert resultado.solo_fecha and resultado.ts.iloc[1] == pd.Timestamp("2026-04-02")


def test_un_datetime_de_pandas_pasa_tal_cual_truncado_al_minuto():
    entrada = pd.Series(pd.to_datetime(["2026-04-01 00:05:30", "2026-04-01 00:06:10"]))
    resultado = parsear_marca_de_tiempo(entrada)
    assert resultado.ts.tolist() == [pd.Timestamp("2026-04-01 00:05"), pd.Timestamp("2026-04-01 00:06")]


def test_un_datetime_de_pandas_con_zona_se_queda_con_la_hora_escrita():
    entrada = pd.Series(pd.to_datetime(["2026-04-01 18:00"]).tz_localize("America/Lima"))
    resultado = parsear_marca_de_tiempo(entrada)
    assert resultado.ts.iloc[0] == pd.Timestamp("2026-04-01 18:00") and resultado.ts.dt.tz is None


def test_no_modifica_la_serie_de_entrada():
    entrada = texto("2026-04-01T00:05:00Z", "2026-04-01T00:06:00Z")
    copia = entrada.copy(deep=True)
    parsear_marca_de_tiempo(entrada)
    pd.testing.assert_series_equal(entrada, copia)


def test_serie_vacia_devuelve_serie_vacia():
    resultado = parsear_marca_de_tiempo(pd.Series([], dtype="string"))
    assert len(resultado.ts) == 0
