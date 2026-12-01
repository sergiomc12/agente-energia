"""Cruce por contenido: si dos puntos contienen el nombre, gana el que EMPIEZA con él (caso real de un local)."""

from agente_energia.unifilar.cruce import cruzar_nombres


def test_el_punto_que_empieza_con_el_nombre_gana_al_que_lo_trae_en_medio():
    # un subtablero («SUBTD ...») contiene el nombre del general, pero el general es el que empieza con él
    c = cruzar_nombres(["TG-X2"], ["TG-X2 (TF-ZZ)", "SUBTD TG-X2 (TF-ZZ1)"])
    assert c.pares == {"TG-X2": "TG-X2 (TF-ZZ)"} and c.ambiguos == ()
    assert c.metodo["TG-X2"] == "contenido"


def test_el_orden_de_los_puntos_no_cambia_el_resultado():
    c = cruzar_nombres(["TG-X2"], ["SUBTD TG-X2 (TF-ZZ1)", "TG-X2 (TF-ZZ)"])
    assert c.pares == {"TG-X2": "TG-X2 (TF-ZZ)"}


def test_a_igual_posicion_gana_el_de_menos_palabras_sobrantes():
    c = cruzar_nombres(["TD-Q1"], ["TD-Q1 piso 1", "TD-Q1 piso 1 norte"])
    assert c.pares == {"TD-Q1": "TD-Q1 piso 1"}


def test_un_empate_de_verdad_sigue_siendo_ambiguo():
    c = cruzar_nombres(["TG-X2"], ["Llave A TG-X2", "Llave B TG-X2"])
    assert c.pares == {} and c.ambiguos == ("TG-X2",)
