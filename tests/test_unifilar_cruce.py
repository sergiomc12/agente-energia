"""Cruce de los nombres del plano con los puntos de medición: tolerante a erratas, sin adivinar."""

import pytest

from agente_energia.unifilar.cruce import cruzar_nombres

PUNTOS = [
    "Tablero TD-Q1 (Alumbrado Primer Piso)",
    "Tablero TD-Q10 (Alumbrado Piso 10)",
    "Chiller 1",
    "Chiller 2",
    "Llave General TGQ-X1",
    "TF-BOMBA",
]


def test_coincidencia_exacta_ignorando_mayusculas_y_signos():
    c = cruzar_nombres(["tf-bomba"], PUNTOS)
    assert c.pares == {"tf-bomba": "TF-BOMBA"}
    assert c.metodo["tf-bomba"] == "exacto"


def test_el_nombre_del_plano_dentro_del_nombre_largo_del_punto():
    c = cruzar_nombres(["TD-Q1"], PUNTOS)
    assert c.pares == {"TD-Q1": "Tablero TD-Q1 (Alumbrado Primer Piso)"}
    assert c.metodo["TD-Q1"] == "contenido"


def test_td_q1_no_se_toma_por_td_q10():
    c = cruzar_nombres(["TD-Q10"], PUNTOS)
    assert c.pares == {"TD-Q10": "Tablero TD-Q10 (Alumbrado Piso 10)"}


def test_nombre_pegado_en_el_plano_y_separado_en_la_medicion():
    c = cruzar_nombres(["CHILLER1", "CHILLER2"], PUNTOS)
    assert c.pares == {"CHILLER1": "Chiller 1", "CHILLER2": "Chiller 2"}


def test_una_errata_de_confusion_de_caracteres_se_acepta_y_se_marca_aproximada():
    c = cruzar_nombres(["TGQ-XI"], PUNTOS)  # «I» por «1», errata real de planos
    assert c.pares == {"TGQ-XI": "Llave General TGQ-X1"}
    assert c.metodo["TGQ-XI"] == "aproximado"


def test_un_caracter_distinto_que_no_es_una_confusion_conocida_no_se_empareja():
    c = cruzar_nombres(["CHILLER3"], PUNTOS)
    assert c.pares == {}
    assert c.sin_pareja_plano == ("CHILLER3",)


def test_dos_nombres_del_plano_al_mismo_punto_se_descartan_como_ambiguos():
    c = cruzar_nombres(["TF-BOMBA", "tf bomba"], PUNTOS)
    assert c.pares == {}
    assert sorted(c.ambiguos) == ["TF-BOMBA", "tf bomba"]


def test_lo_que_no_se_emparejo_se_informa_de_los_dos_lados():
    c = cruzar_nombres(["TD-Q1", "TD-ZZ"], PUNTOS)
    assert c.sin_pareja_plano == ("TD-ZZ",)
    assert "Chiller 1" in c.sin_pareja_puntos
    assert "Tablero TD-Q1 (Alumbrado Primer Piso)" not in c.sin_pareja_puntos


def test_nombres_vacios_o_repetidos_no_rompen_nada():
    c = cruzar_nombres(["", "TD-Q1", "TD-Q1"], PUNTOS)
    assert c.pares == {"TD-Q1": "Tablero TD-Q1 (Alumbrado Primer Piso)"}


@pytest.mark.parametrize("nombre", ["A1", "T", "1"])
def test_un_nombre_demasiado_corto_no_se_empareja_por_contenido(nombre):
    assert cruzar_nombres([nombre], ["Tablero A1 norte", "Punto T 1"]).pares == {}
