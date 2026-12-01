"""Detección de cuadros de alimentadores sin coordenadas fijas: por etiquetas de fila y columnas alineadas."""

import pytest

from agente_energia.unifilar.cuadros import detectar_cuadros
from agente_energia.unifilar.texto import TextoPlano
from tests.unifilar_ejemplos import tabla_sintetica


def _nombres(cuadro):
    return [c.nombre for c in cuadro.columnas]


def test_detecta_una_tabla_con_sus_columnas_y_valores():
    textos = tabla_sintetica(["TD-Q1", "TD-Q2", "TD-Q3"], ["86", "86", "29.56"], general="TG-A")
    (cuadro,) = detectar_cuadros(textos)
    assert cuadro.general == "TG-A"
    assert _nombres(cuadro) == ["TD-Q1", "TD-Q2", "TD-Q3"]
    assert [c.potencia_kw for c in cuadro.columnas] == [86.0, 86.0, 29.56]
    assert all(c.proteccion_a == 250.0 and c.corriente_a == 75.5 for c in cuadro.columnas)
    assert all(c.largo_m == 45.0 and c.caida_tension_pct == 0.66 for c in cuadro.columnas)


def test_los_nombres_escalonados_en_dos_alturas_van_a_su_columna():
    nombres = [f"TD-{i}" for i in range(1, 8)]
    textos = tabla_sintetica(nombres, ["10"] * 7)
    (cuadro,) = detectar_cuadros(textos)
    assert _nombres(cuadro) == nombres


def test_una_celda_sin_numero_queda_en_none_y_el_nombre_se_conserva():
    textos = tabla_sintetica(["TD-Q1", "RESERVA"], ["86", "-"])
    (cuadro,) = detectar_cuadros(textos)
    assert _nombres(cuadro) == ["TD-Q1", "RESERVA"]
    assert cuadro.columnas[1].potencia_kw is None


def test_no_depende_de_la_unidad_de_dibujo():
    for escala in (0.01, 1.0, 100.0):
        textos = tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], escala=escala)
        (cuadro,) = detectar_cuadros(textos)
        assert _nombres(cuadro) == ["TD-Q1", "TD-Q2"], f"falla con escala {escala}"
        assert cuadro.general == "TG-A", f"falla con escala {escala}"


def test_no_depende_de_donde_esta_dibujada_la_tabla():
    for x0, y0 in ((-5000.0, -300.0), (0.0, 0.0), (12000.0, 8000.0)):
        textos = tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], x0=x0, y0=y0)
        (cuadro,) = detectar_cuadros(textos)
        assert [c.potencia_kw for c in cuadro.columnas] == [86.0, 70.0]


def test_el_ruido_a_la_izquierda_de_las_columnas_no_se_toma_por_una_columna():
    textos = tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"])
    textos.append(TextoPlano("mm", 130.0, 190.0, "CUADRO", 1.3))  # superíndice «mm²» pegado a la etiqueta
    textos.append(TextoPlano("2", 133.0, 190.0, "CUADRO", 1.3))
    (cuadro,) = detectar_cuadros(textos)
    assert len(cuadro.columnas) == 2


def test_dos_tablas_en_distinto_lugar_dan_dos_cuadros_con_su_tablero_general():
    uno = tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], general="TG-A", x0=100.0, y0=200.0)
    dos = tabla_sintetica(["CHILLER1", "CHILLER2"], ["275", "275"], general="TG-B", x0=500.0, y0=200.0)
    cuadros = detectar_cuadros([*uno, *dos])
    assert sorted(c.general for c in cuadros) == ["TG-A", "TG-B"]
    por_general = {c.general: _nombres(c) for c in cuadros}
    assert por_general == {"TG-A": ["TD-Q1", "TD-Q2"], "TG-B": ["CHILLER1", "CHILLER2"]}


def test_dos_tablas_apiladas_con_las_mismas_etiquetas_no_se_mezclan():
    arriba = tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], general="TG-A", x0=100.0, y0=300.0)
    abajo = tabla_sintetica(["TD-B1", "TD-B2"], ["50", "40"], general="TG-B", x0=100.0, y0=100.0)
    cuadros = detectar_cuadros([*arriba, *abajo])
    assert {c.general: _nombres(c) for c in cuadros} == {"TG-A": ["TD-Q1", "TD-Q2"], "TG-B": ["TD-B1", "TD-B2"]}


def test_una_tabla_sin_titulo_queda_sin_tablero_general_y_avisa():
    (cuadro,) = detectar_cuadros(tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"], general=None))
    assert cuadro.general is None
    assert any("tablero" in a.lower() for a in cuadro.avisos)


def test_la_fila_de_potencia_de_un_uso_no_se_confunde_con_la_potencia_total():
    textos = tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"])
    textos = [t for t in textos if not t.valor.startswith("POT. TOTAL")]  # solo queda «POT. (Alumbrado kW)»
    (cuadro,) = detectar_cuadros(textos)
    assert [c.potencia_kw for c in cuadro.columnas] == [None, None]


def test_la_potencia_en_watts_se_convierte_a_kw():
    textos = [
        TextoPlano("POT. TOTAL (W)" if t.valor.startswith("POT. TOTAL") else t.valor, t.x, t.y, t.capa, t.altura)
        for t in tabla_sintetica(["TD-Q1", "TD-Q2"], ["86000", "70000"])
    ]
    (cuadro,) = detectar_cuadros(textos)
    assert [c.potencia_kw for c in cuadro.columnas] == pytest.approx([86.0, 70.0])


def test_sin_etiquetas_de_cuadro_no_hay_cuadros():
    ruido = [TextoPlano("TD-Q1", 10, 10), TextoPlano("86", 30, 10), TextoPlano("HOLA", 50, 90)]
    assert detectar_cuadros(ruido) == ()
    assert detectar_cuadros([]) == ()


def test_una_cabecera_sin_etiqueta_tablero_se_infiere_por_la_fila_de_nombres():
    textos = tabla_sintetica(["TDE-B1", "TDE-B2", "TD-ZZ"], ["17.1", "20.2", "104.75"], etiqueta_nombre=False)
    (cuadro,) = detectar_cuadros(textos)
    assert _nombres(cuadro) == ["TDE-B1", "TDE-B2", "TD-ZZ"]
    assert cuadro.general == "TG-A"


def test_una_leyenda_de_frases_largas_no_es_un_cuadro():
    leyenda = [
        TextoPlano("TABLERO DE DISTRIBUCION ADOSADO O AUTOSOPORTADO", 50.0, -10.0, "LEY", 2.25),
        TextoPlano("TABLERO DE DISTRIBUCION EMPOTRADO, SALVO INDICACION", 50.0, -21.0, "LEY", 2.25),
        TextoPlano("INTERRUPTOR AUTOMATICO TERMOMAGNETICO (NO FUSE)", 50.0, -32.0, "LEY", 2.25),
        TextoPlano("INTERRUPTOR DIFERENCIAL, SENSIBILIDAD DE 30mA.", 50.0, -43.0, "LEY", 2.25),
    ]
    assert detectar_cuadros(leyenda) == ()


def test_cada_tabla_se_mide_con_la_altura_de_su_propio_texto():
    chica = tabla_sintetica(["TD-Q1", "TD-Q2", "TD-Q3"], ["86", "70", "50"], x0=100.0, y0=200.0, altura=1.4)
    grande = tabla_sintetica(
        ["TF-1", "TF-2"],
        ["275", "275"],
        general="TG-B",
        x0=5000.0,
        y0=900.0,
        altura=6.0,
        paso_columna=60.0,
        paso_fila=14.0,
    )
    cuadros = detectar_cuadros([*chica, *grande])
    por_general = {c.general: _nombres(c) for c in cuadros}
    assert por_general == {"TG-A": ["TD-Q1", "TD-Q2", "TD-Q3"], "TG-B": ["TF-1", "TF-2"]}


def test_textos_lejanos_a_la_derecha_a_la_misma_altura_no_se_toman_por_columnas():
    textos = tabla_sintetica(["TD-Q1", "TD-Q2", "TD-Q3", "TD-Q4"], ["86", "70", "50", "30"])
    fila_nombres, fila_potencia = 200.0 - 3.1, 200.0 - 3.1 * 3
    ajeno = [
        TextoPlano("(MONTAJE AUTOSOPORTADO - NEMA 12)", 400.0, fila_nombres, "OTRA", 1.3),
        TextoPlano("TD-Z9", 430.0, fila_nombres, "OTRA", 1.3),
        TextoPlano("999", 430.0, fila_potencia, "OTRA", 1.3),
    ]
    (cuadro,) = detectar_cuadros([*textos, *ajeno])
    assert _nombres(cuadro) == ["TD-Q1", "TD-Q2", "TD-Q3", "TD-Q4"]


def test_las_columnas_de_reserva_sin_cifras_pegadas_al_borde_se_conservan():
    textos = tabla_sintetica(["TD-Q1", "TD-Q2", "TD-Q3"], ["86", "70", "50"])
    fila_nombres = 200.0 - 3.1
    x_ultima = 100.0 + 38.0 + 2 * 14.0
    reservas = [
        TextoPlano("RESERVA", x_ultima + 14.0 - 3.0, fila_nombres, "CUADRO", 1.3),
        TextoPlano("RESERVA", x_ultima + 28.0 - 3.0, fila_nombres - 1.0, "CUADRO", 1.3),
    ]
    (cuadro,) = detectar_cuadros([*textos, *reservas])
    assert _nombres(cuadro) == ["TD-Q1", "TD-Q2", "TD-Q3", "RESERVA", "RESERVA"]


def test_filas_con_etiqueta_separadas_por_filas_sin_etiqueta_siguen_siendo_una_tabla():
    base = tabla_sintetica(["TD-Q1", "TD-Q2", "TD-Q3"], ["86", "70", "50"], general="TG-A")
    caida_y = 200.0 - 3.1 * 7  # la última fila etiquetada («Vp»): se baja 17 unidades, como si hubiera filas de cables
    movidos = [
        TextoPlano(t.valor, t.x, t.y - 17.0, t.capa, t.altura) if abs(t.y - caida_y) < 0.5 or t.capa == "SE" else t
        for t in base  # el título (capa «SE») baja con la tabla
    ]
    (cuadro,) = detectar_cuadros(movidos)
    assert [c.caida_tension_pct for c in cuadro.columnas] == [0.66, 0.66, 0.66]
    assert cuadro.general == "TG-A"


def test_una_tabla_con_una_sola_columna_con_cifras_no_se_acepta():
    assert detectar_cuadros(tabla_sintetica(["TD-Q1"], ["86"])) == ()


def test_el_resultado_no_modifica_la_entrada():
    textos = tabla_sintetica(["TD-Q1", "TD-Q2"], ["86", "70"])
    copia = list(textos)
    detectar_cuadros(textos)
    assert textos == copia
