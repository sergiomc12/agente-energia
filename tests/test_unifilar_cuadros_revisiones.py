"""Cuadros de alimentadores: los casos que demostraron las revisiones independientes de calidad y de seguridad (30-nov).

Cada prueba es un caso concreto que antes devolvía una cifra equivocada sin avisar, o colgaba la lectura."""

import time

import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.sintetico.plano import ETIQUETAS as FILAS_DE_LA_TABLA
from agente_energia.unifilar.cuadros import detectar_cuadros
from agente_energia.unifilar.texto import TextoPlano
from tests.unifilar_ejemplos import tabla_sintetica

_INDICE = {clave: i for i, (_, clave) in enumerate(FILAS_DE_LA_TABLA) if clave}
_NUMERICAS = ("potencia", "proteccion", "corriente", "largo", "caida")


def _nombres(cuadro):
    return [c.nombre for c in cuadro.columnas]


def _y_de(clave, y0=200.0, paso_fila=3.1):
    return y0 - _INDICE[clave] * paso_fila


# --- filas, títulos y columnas -----------------------------------------------------------------------------------


def test_las_filas_numericas_sin_etiqueta_entre_las_etiquetadas_no_se_leen_como_la_fila_vecina():
    paso = 9.3  # entre dos etiquetas caben dos filas numéricas sin etiqueta (cables, canalización)
    textos = tabla_sintetica(["TD-Q1", "TD-Q2", "TD-Q3"], ["86", "70", "50"], paso_fila=paso)
    x_columnas = [100.0 + 38.0 + j * 14.0 for j in range(3)]
    relleno = [
        TextoPlano(str(10 + k), x, _y_de(clave, paso_fila=paso) - desplazamiento, "CUADRO", 1.3)
        for clave in _INDICE
        for x in x_columnas
        for k, desplazamiento in enumerate((3.1, 6.2))
    ]
    (cuadro,) = detectar_cuadros([*textos, *relleno])
    assert [c.potencia_kw for c in cuadro.columnas] == [86.0, 70.0, 50.0]
    assert [c.proteccion_a for c in cuadro.columnas] == [250.0, 250.0, 250.0]
    assert _nombres(cuadro) == ["TD-Q1", "TD-Q2", "TD-Q3"]


def test_un_titulo_del_tablero_alineado_con_las_etiquetas_no_se_toma_por_una_etiqueta():
    base = tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], general=None)
    for dy in (4.0, 8.0, 15.0):  # encima de la tabla
        titulo = TextoPlano("%%UTABLERO ELÉCTRICO TG-A (TIENDA)", 100.0, 200.0 + dy, "SE", 1.3)
        (cuadro,) = detectar_cuadros([*base, titulo])
        assert cuadro.general == "TG-A" and _nombres(cuadro) == ["TD-Q1", "TD-Q2"], f"título {dy} encima"
    debajo = TextoPlano("%%UTABLERO ELÉCTRICO TG-A (TIENDA)", 100.0, _y_de("caida") - 11.0, "SE", 1.3)
    sin_rotulo = [t for t in base if t.valor != "TABLERO"]
    (cuadro,) = detectar_cuadros([*sin_rotulo, debajo])
    assert cuadro.general == "TG-A" and _nombres(cuadro) == ["TD-Q1", "TD-Q2"]


def test_un_titulo_de_la_lamina_de_arriba_no_le_gana_al_de_esta_tabla():
    tabla = tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], general="TG-A")
    vecino = TextoPlano("%%UTABLERO ELÉCTRICO TTB-T1 (TIENDA)", 140.0, 200.0 + 6.0, "SE", 1.3)
    (cuadro,) = detectar_cuadros([*tabla, vecino])
    assert cuadro.general == "TG-A"


def test_columnas_pegadas_en_un_dibujo_de_letra_grande_no_se_funden():
    textos = tabla_sintetica(
        ["TD-1", "TD-2", "TD-3", "TD-4"], ["10", "20", "30", "40"], altura=2.5, paso_columna=14.0, paso_fila=5.0
    )
    (cuadro,) = detectar_cuadros(textos)
    assert _nombres(cuadro) == ["TD-1", "TD-2", "TD-3", "TD-4"]
    assert [c.potencia_kw for c in cuadro.columnas] == [10.0, 20.0, 30.0, 40.0]


def _sin_cifras_en(textos, indice_de_columna):
    """Quita todas las cifras de una columna (queda solo el nombre), como una columna de reserva."""
    x = 100.0 + 38.0 + indice_de_columna * 14.0
    filas = {_y_de(c) for c in _NUMERICAS}
    return [t for t in textos if not (abs(t.x - x) < 2.0 and any(abs(t.y - y) < 1.0 for y in filas))]


def test_una_columna_del_medio_sin_ninguna_cifra_conserva_su_nombre_y_no_ensucia_a_las_vecinas():
    textos = _sin_cifras_en(tabla_sintetica(["TD-Q1", "RESERVA", "TD-Q3"], ["86", "-", "50"]), 1)
    (cuadro,) = detectar_cuadros(textos)
    assert _nombres(cuadro) == ["TD-Q1", "RESERVA", "TD-Q3"]
    assert [c.potencia_kw for c in cuadro.columnas] == [86.0, None, 50.0]


def test_la_reserva_del_medio_de_cinco_columnas_no_se_pierde():
    textos = _sin_cifras_en(tabla_sintetica(["A-1", "A-2", "RESERVA", "A-4", "A-5"], ["1", "2", "-", "4", "5"]), 2)
    (cuadro,) = detectar_cuadros(textos)
    assert _nombres(cuadro) == ["A-1", "A-2", "RESERVA", "A-4", "A-5"]


def test_dos_tablas_apiladas_cerca_no_se_funden():
    for y_segunda in (250.0, 260.0, 270.0):
        arriba = tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], general="TG-A", x0=100.0, y0=300.0)
        abajo = tabla_sintetica(["TD-B1", "TD-B2"], ["50", "40"], general="TG-B", x0=100.0, y0=y_segunda - 40.0)
        cuadros = detectar_cuadros([*arriba, *abajo])
        assert {c.general: _nombres(c) for c in cuadros} == {"TG-A": ["TD-Q1", "TD-Q2"], "TG-B": ["TD-B1", "TD-B2"]}


# --- unidades, etiquetas y cifras imposibles ---------------------------------------------------------------------


def _con_unidad(unidad, potencias):
    etiqueta = "POT. TOTAL" + (f" {unidad}" if unidad is not None else "")
    return [
        TextoPlano(etiqueta if t.valor.startswith("POT. TOTAL") else t.valor, t.x, t.y, t.capa, t.altura)
        for t in tabla_sintetica(["TD-Q1", "TD-Q2"], list(potencias))
    ]


@pytest.mark.parametrize("unidad", ["(W)", "[W]", "(Watts)"])
def test_la_potencia_en_watts_se_convierte_a_kw_con_cualquier_forma_de_escribir_la_unidad(unidad):
    (cuadro,) = detectar_cuadros(_con_unidad(unidad, ("86000", "70000")))
    assert [c.potencia_kw for c in cuadro.columnas] == pytest.approx([86.0, 70.0])


def test_la_potencia_en_mw_se_convierte_a_kw():
    (cuadro,) = detectar_cuadros(_con_unidad("(MW)", ("0.275", "0.1")))
    assert [c.potencia_kw for c in cuadro.columnas] == pytest.approx([275.0, 100.0])


@pytest.mark.parametrize("unidad", ["(kVA)", "(HP)"])
def test_una_unidad_que_no_es_potencia_activa_no_se_usa_y_se_avisa(unidad):
    (cuadro,) = detectar_cuadros(_con_unidad(unidad, ("86", "70")))
    assert [c.potencia_kw for c in cuadro.columnas] == [None, None]
    assert any("no es potencia activa" in a for a in cuadro.avisos)


def test_sin_unidad_se_supone_kw_y_se_avisa():
    (cuadro,) = detectar_cuadros(_con_unidad(None, ("86", "70")))
    assert [c.potencia_kw for c in cuadro.columnas] == [86.0, 70.0]
    assert any("no declara su unidad" in a for a in cuadro.avisos)


def test_la_corriente_de_cortocircuito_no_se_toma_por_la_corriente_de_la_carga():
    base = tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"])
    corto = TextoPlano("CORRIENTE DE CORTOCIRCUITO (kA)", 100.0, _y_de("indice") + 3.1, "CUADRO", 1.3)
    (cuadro,) = detectar_cuadros([*base, corto])
    assert [c.corriente_a for c in cuadro.columnas] == [75.5, 75.5]


@pytest.mark.parametrize(
    "etiqueta", ["POT. INST. (kW)", "POT. CONECTADA (kW)", "POT. NOMINAL (kW)", "CARGA MAXIMA (kW)"]
)
def test_otras_formas_de_rotular_la_potencia_del_cuadro(etiqueta):
    textos = [
        TextoPlano(etiqueta if t.valor.startswith("POT. TOTAL") else t.valor, t.x, t.y, t.capa, t.altura)
        for t in tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"])
    ]
    (cuadro,) = detectar_cuadros(textos)
    assert [c.potencia_kw for c in cuadro.columnas] == [86.0, 70.0]


@pytest.mark.parametrize("cifra", ["-50", "99999999999", "0.0001"])
def test_una_potencia_imposible_no_se_usa_y_se_avisa(cifra):
    (cuadro,) = detectar_cuadros(tabla_sintetica(["TD-Q1", "TD-Q2"], [cifra, "70"]))
    assert [c.potencia_kw for c in cuadro.columnas] == [None, 70.0]
    assert any("fuera de lo posible" in a for a in cuadro.avisos)


def test_un_numero_de_cientos_de_digitos_ni_se_lee_como_cifra():
    (cuadro,) = detectar_cuadros(tabla_sintetica(["TD-Q1", "TD-Q2"], ["9" * 400, "70"]))
    assert [c.potencia_kw for c in cuadro.columnas] == [None, 70.0]


# --- topes contra planos hechos para colgar el análisis ----------------------------------------------------------


def test_una_tabla_ancha_se_descarta_en_tiempo_razonable():
    n = 800
    textos = tabla_sintetica([f"T-{i}" for i in range(n)], ["10"] * n, paso_columna=6.0)
    inicio = time.perf_counter()
    cuadros = detectar_cuadros(textos)
    assert time.perf_counter() - inicio < 10.0
    assert cuadros and all(not c.columnas and "más de" in c.avisos[0] for c in cuadros)


def test_miles_de_cuadros_candidatos_se_rechazan_rapido():
    textos = []
    for i in range(2000):
        textos += tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], general=None, x0=100.0, y0=1000.0 * i)
    inicio = time.perf_counter()
    with pytest.raises(ErrorDatos, match=r"(?s)demasiad.*FIX"):
        detectar_cuadros(textos)
    assert time.perf_counter() - inicio < 10.0


def test_un_texto_de_titulo_hostil_no_cuelga_la_lectura():
    tabla = tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], general=None)
    hostil = TextoPlano("TABLERO " * 12_000 + ")", 140.0, _y_de("caida") - 11.0, "SE", 1.3)
    inicio = time.perf_counter()
    detectar_cuadros([*tabla, hostil])
    assert time.perf_counter() - inicio < 6.0
