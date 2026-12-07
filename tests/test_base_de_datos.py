"""La base de datos del local: el CSV es solo una forma de ingresar lecturas; el agente lee de la base."""

import json

import pandas as pd
import pytest

pytest.importorskip("duckdb")

from agente_energia.agente.catalogo import crear_registro  # noqa: E402
from agente_energia.base_local import abrir_contexto, ingerir, main, resumen_de_la_base  # noqa: E402
from agente_energia.datos.base import _conexion, guardar  # noqa: E402
from agente_energia.datos.carga import ReporteCarga, cargar_csv  # noqa: E402
from agente_energia.errores import ErrorDatos  # noqa: E402
from agente_energia.sintetico.generador import ConfigSintetica, generar  # noqa: E402
from agente_energia.sintetico.plano import escribir_plano_dxf, plano_del_local_sintetico  # noqa: E402

CONFIG = {
    "nombre": "Local en base",
    "tarifa": {"precio_kwh_punta": 0.5, "precio_kwh_fuera_punta": 0.3, "precio_kw_hp_mes": 30, "precio_kvarh": 0.05},
}


@pytest.fixture(scope="module")
def archivos(tmp_path_factory):
    carpeta = tmp_path_factory.mktemp("bd")
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=40, semilla=3))
    csv = carpeta / "local.csv"
    crudo.to_csv(csv, index=False)
    primera, segunda = carpeta / "abril.csv", carpeta / "resto.csv"
    corte = crudo["Fecha"] <= "2026-04-30"
    crudo[crudo["Fecha"] <= "2026-04-30"].to_csv(primera, index=False)
    crudo[~corte | (crudo["Fecha"] == "2026-04-30")].to_csv(segunda, index=False)  # se solapan en un día
    config = carpeta / "config.json"
    config.write_text(json.dumps(CONFIG), encoding="utf-8")
    plano = escribir_plano_dxf(carpeta / "plano.dxf", plano_del_local_sintetico())
    return {"carpeta": carpeta, "csv": csv, "abril": primera, "resto": segunda, "config": config, "plano": plano}


def test_lo_que_sale_de_la_base_es_lo_mismo_que_el_csv(archivos, tmp_path):
    base = tmp_path / "a.duckdb"
    ingerir(base, archivos["csv"])
    contexto = abrir_contexto(base)
    esperado, reporte = cargar_csv(archivos["csv"])
    obtenido = contexto.df[list(esperado.columns)]
    pd.testing.assert_frame_equal(obtenido, esperado, check_dtype=False)
    assert contexto.reporte.desde == reporte.desde and contexto.reporte.hasta == reporte.hasta
    assert contexto.reporte.puntos == reporte.puntos
    assert contexto.reporte.unidades.keys() == reporte.unidades.keys()
    assert contexto.reporte.advertencias == reporte.advertencias


def test_la_configuracion_y_el_plano_quedan_en_la_base(archivos, tmp_path):
    base = tmp_path / "b.duckdb"
    ingerir(base, archivos["csv"], configuracion=archivos["config"], plano=archivos["plano"])
    contexto = abrir_contexto(base)
    assert contexto.nombre == "Local en base" and contexto.tarifa.precio_kwh_punta == 0.5
    assert contexto.topologia is not None
    assert "S1 General" in contexto.jerarquia, "la jerarquía sale del plano guardado en la base"
    nombres = crear_registro(contexto).nombres
    assert {"topologia_del_local", "comparar_meses", "priorizar_acciones"} <= set(nombres)


def test_ingresar_por_partes_no_duplica_lecturas(archivos, tmp_path):
    entera, partes = tmp_path / "entera.duckdb", tmp_path / "partes.duckdb"
    ingerir(entera, archivos["csv"])
    ingerir(partes, archivos["abril"])
    ingerir(partes, archivos["resto"])
    ingerir(partes, archivos["resto"])  # repetir una carga no cambia nada
    a, b = abrir_contexto(entera), abrir_contexto(partes)
    assert len(b.df) == len(a.df) and not b.df.duplicated(["punto", "ts"]).any()
    assert b.reporte.desde == a.reporte.desde and b.reporte.hasta == a.reporte.hasta
    assert resumen_de_la_base(partes)["cargas"] == 3


def test_una_base_que_no_existe_da_error_accionable(tmp_path):
    with pytest.raises(ErrorDatos, match="FIX"):
        abrir_contexto(tmp_path / "no.duckdb")
    assert not (tmp_path / "no.duckdb").exists(), "abrir para leer no crea una base vacía"


def test_un_archivo_que_no_es_una_base_da_error_accionable(tmp_path):
    falso = tmp_path / "x.duckdb"
    falso.write_text("esto no es una base", encoding="utf-8")
    with pytest.raises(ErrorDatos, match="FIX"):
        abrir_contexto(falso)


def test_la_linea_de_ordenes_ingresa_y_describe(archivos, tmp_path, capsys):
    base = str(tmp_path / "c.duckdb")
    argumentos = ["ingerir", "--bd", base, "--csv", str(archivos["csv"]), "--config", str(archivos["config"])]
    assert main(argumentos) == 0
    assert main(["estado", "--bd", base]) == 0
    salida = capsys.readouterr().out
    assert "S1 Chiller" in salida and "Local en base" in salida
    assert main(["estado", "--bd", str(tmp_path / "otra.duckdb")]) == 2


def test_una_base_ajena_no_puede_leer_archivos_ni_direcciones_de_fuera(archivos, tmp_path):
    base = tmp_path / "d.duckdb"
    ingerir(base, archivos["csv"])
    consulta = f"SELECT * FROM read_csv_auto('{archivos['csv'].as_posix()}')"
    with _conexion(base, solo_lectura=True) as conexion, pytest.raises(Exception, match="disabled"):
        conexion.execute(consulta).fetchone()


def test_una_columna_entera_en_la_primera_carga_no_redondea_los_decimales_siguientes(tmp_path):
    base = tmp_path / "e.duckdb"
    contexto_csv = pd.DataFrame(
        {
            "ts": pd.to_datetime(["2026-04-01 00:00"]),
            "punto": ["M"],
            "tablero": ["T"],
            "dispositivo": ["d"],
            "kwh_adelante": [1.0],
            "v_rs": [380],
        }
    )
    reporte = ReporteCarga(1, 1, 0, 0, 0, contexto_csv["ts"][0], contexto_csv["ts"][0], ("M",), 1.0)
    guardar(base, contexto_csv, reporte, "uno")
    guardar(base, contexto_csv.assign(ts=pd.to_datetime(["2026-04-01 00:01"]), v_rs=[380.6]), reporte, "dos")
    with _conexion(base, solo_lectura=True) as conexion:
        assert conexion.execute("SELECT max(v_rs) FROM lecturas").fetchone()[0] == pytest.approx(380.6)
