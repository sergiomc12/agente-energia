import numpy as np
import pandas as pd
import pytest

from agente_energia.datos.carga import cargar_csv, normalizar
from agente_energia.datos.esquema import DispositivoDesconocido
from tests.conftest import DISP_600A, DISP_4000A, fila


def test_normalizar_convierte_unidades_por_familia_de_dispositivo(crudo):
    df = crudo(
        [
            fila("2026-04-01", "00:00", "Chiller 1", DISP_4000A, p=0.2, q=150.0, kwh=1000.0),
            fila("2026-04-01", "00:00", "Tablero A1", DISP_600A, p=50.0, q=-8000.0, kwh=500.0),
        ]
    )
    salida, _ = normalizar(df)
    chiller = salida[salida.punto == "Chiller 1"].iloc[0]
    luz = salida[salida.punto == "Tablero A1"].iloc[0]
    assert chiller.kw == pytest.approx(200.0) and chiller.kvar == pytest.approx(150.0)
    assert luz.kw == pytest.approx(50.0) and luz.kvar == pytest.approx(-8.0)


def test_normalizar_une_duplicados_del_mismo_minuto(crudo):
    df = crudo(
        [
            fila("2026-04-01", "00:05", "Tablero A1", DISP_600A, p=48.0, q=0.0, kwh=100.00),
            fila("2026-04-01", "00:05", "Tablero A1", DISP_600A, p=50.0, q=0.0, kwh=100.07),
        ]
    )
    salida, reporte = normalizar(df)
    assert len(salida) == 1
    assert salida.kw.iloc[0] == pytest.approx(49.0)  # promedio de lo instantaneo
    assert salida.kwh_adelante.iloc[0] == pytest.approx(100.07)  # el mayor de los contadores
    assert reporte.duplicados_eliminados == 1


def test_normalizar_marca_como_faltante_la_fila_con_contador_en_cero(crudo):
    kwh = [100.0, 101.0, 0.0, 103.0, 104.0]
    potencia = [50.0, 50.0, 0.0, 50.0, 50.0]
    df = crudo(
        [
            fila(
                "2026-04-01",
                f"00:0{i}",
                "Tablero A1",
                DISP_600A,
                p=potencia[i],
                q=0.0 if i == 2 else 5.0,
                kwh=kwh[i],
            )
            for i in range(5)
        ]
    )
    salida, reporte = normalizar(df)
    assert len(salida) == 5
    falsa = salida.iloc[2]
    assert np.isnan(falsa.kw) and np.isnan(falsa.kwh_adelante) and np.isnan(falsa.kvar)
    assert reporte.ceros_falsos == 1


def test_normalizar_respeta_ceros_legitimos_con_contador_vigente(crudo):
    df = crudo(
        [fila("2026-04-01", f"00:0{i}", "Chiller 1", DISP_4000A, p=0.0, q=0.0, kwh=100.0) for i in range(3)]
    )
    salida, reporte = normalizar(df)
    assert (salida.kw == 0.0).all()
    assert reporte.ceros_falsos == 0


def test_normalizar_no_marca_ceros_si_el_contador_siempre_fue_cero(crudo):
    df = crudo(
        [fila("2026-04-01", f"00:0{i}", "Medidor nuevo", DISP_4000A, p=0.0, q=0.0, kwh=0.0) for i in range(3)]
    )
    _, reporte = normalizar(df)
    assert reporte.ceros_falsos == 0


def test_normalizar_ordena_y_parsea_la_marca_de_tiempo(crudo):
    df = crudo(
        [
            fila("2026-04-01", "00:02", "A", DISP_4000A, p=0.1, q=1.0, kwh=3.0),
            fila("2026-04-01", "00:00", "A", DISP_4000A, p=0.1, q=1.0, kwh=1.0),
            fila("2026-04-01", "00:01", "A", DISP_4000A, p=0.1, q=1.0, kwh=2.0),
        ]
    )
    salida, _ = normalizar(df)
    assert pd.api.types.is_datetime64_any_dtype(salida.ts)
    assert salida.ts.is_monotonic_increasing
    assert salida.kwh_adelante.tolist() == [1.0, 2.0, 3.0]


def test_normalizar_rechaza_dispositivo_desconocido(crudo):
    df = crudo([fila("2026-04-01", "00:00", "A", "Medidor raro", p=1.0, q=1.0, kwh=1.0)])
    with pytest.raises(DispositivoDesconocido):
        normalizar(df)


def test_normalizar_no_modifica_el_dataframe_de_entrada(crudo):
    df = crudo([fila("2026-04-01", "00:00", "A", DISP_4000A, p=0.1, q=1.0, kwh=1.0)])
    copia = df.copy(deep=True)
    normalizar(df)
    pd.testing.assert_frame_equal(df, copia)


def test_reporte_incluye_rango_y_puntos(crudo):
    df = crudo(
        [
            fila("2026-04-01", "00:00", "A", DISP_4000A, p=0.1, q=1.0, kwh=1.0),
            fila("2026-04-02", "10:30", "B", DISP_600A, p=5.0, q=1.0, kwh=1.0),
        ]
    )
    _, reporte = normalizar(df)
    assert reporte.filas_leidas == 2
    assert reporte.desde == pd.Timestamp("2026-04-01 00:00")
    assert reporte.hasta == pd.Timestamp("2026-04-02 10:30")
    assert reporte.puntos == ("A", "B")


def test_cargar_csv_lee_utf8_con_tildes(tmp_path, crudo):
    ruta = tmp_path / "datos.csv"
    crudo([fila("2026-04-01", "00:00", "A", DISP_4000A, p=0.1, q=1.0, kwh=1.0)]).to_csv(
        ruta, index=False, encoding="utf-8"
    )
    salida, reporte = cargar_csv(ruta)
    assert len(salida) == 1 and reporte.filas_leidas == 1
    assert salida.punto.iloc[0] == "A" and salida.kw.iloc[0] == pytest.approx(100.0)


def test_cargar_csv_con_archivo_inexistente_da_mensaje_accionable(tmp_path):
    with pytest.raises(FileNotFoundError) as error:
        cargar_csv(tmp_path / "no_existe.csv")
    mensaje = str(error.value)
    assert "ERROR" in mensaje and "FIX" in mensaje
