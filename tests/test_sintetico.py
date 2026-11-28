import pandas as pd
import pytest

from agente_energia.datos.carga import normalizar
from agente_energia.herramientas.energia import energia_por_periodo
from agente_energia.sintetico.generador import ConfigSintetica, generar
from tests.conftest import COLUMNAS_CRUDAS

CONFIG = ConfigSintetica(sedes=2, dias=3, semilla=11)


@pytest.fixture(scope="module")
def datos():
    return generar(CONFIG)


def test_la_generacion_es_determinista():
    primero, _, _ = generar(CONFIG)
    segundo, _, _ = generar(CONFIG)
    pd.testing.assert_frame_equal(primero, segundo)


def test_semillas_distintas_dan_datos_distintos():
    a, _, _ = generar(CONFIG)
    b, _, _ = generar(ConfigSintetica(sedes=2, dias=3, semilla=12))
    assert not a.equals(b)


def test_las_columnas_son_las_del_csv_real(datos):
    crudo, _, _ = datos
    assert list(crudo.columns) == COLUMNAS_CRUDAS


def test_el_cargador_recupera_los_defectos_inyectados(datos):
    crudo, _, info = datos
    _, reporte = normalizar(crudo)
    assert info.duplicados > 0 and info.ceros_falsos > 0 and info.minutos_faltantes > 0
    assert reporte.duplicados_eliminados == info.duplicados
    assert reporte.ceros_falsos == info.ceros_falsos


def test_la_verdad_conocida_incluye_los_cuatro_tipos_de_anomalia(datos):
    _, anomalias, _ = datos
    assert {a.tipo for a in anomalias} == {
        "consumo_nocturno",
        "pico_hora_punta",
        "lectura_imposible",
        "contador_plano",
    }
    assert all(a.inicio < a.fin for a in anomalias)


def test_hay_varias_sedes_con_sus_puntos(datos):
    crudo, _, _ = datos
    assert crudo["Tablero"].str.startswith(("S1", "S2")).all()
    assert crudo["Punto de Medicion"].nunique() == 2 * 4


def test_la_energia_del_general_supera_a_la_de_los_submedidores(datos):
    """Hay una carga base sin submedidor: el general debe consumir mas que la suma de sus hijos."""
    crudo, _, _ = datos
    limpio, _ = normalizar(crudo)
    tabla = energia_por_periodo(limpio).sum()
    for sede in ("S1", "S2"):
        hijos = tabla[[f"{sede} Chiller", f"{sede} Alumbrado 1", f"{sede} Alumbrado 2"]].sum()
        assert tabla[f"{sede} General"] > hijos
