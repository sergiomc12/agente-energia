"""Cruce de nombres y jerarquía: los casos que demostró la revisión independiente de calidad (30-nov)."""

import time
from types import MappingProxyType

import pytest

from agente_energia.unifilar.cruce import cruzar_nombres
from agente_energia.unifilar.inventario import Inventario
from agente_energia.unifilar.topologia import Tablero, Topologia, derivar_jerarquia, punto_de_tablero


def _topologia(*tableros: Tablero) -> Topologia:
    return Topologia("p.dxf", "ok", (), tuple(tableros), Inventario(), ())


# --- el nivel «contenido» no empareja palabras genéricas ni prefijos de código ------------------------------------


def test_una_palabra_generica_no_se_empareja_con_un_punto_que_la_contiene():
    c = cruzar_nombres(["ALUMBRADO"], ["Tablero TD-Q1 (Alumbrado Primer Piso)"])
    assert c.pares == {} and c.sin_pareja_plano == ("ALUMBRADO",)


def test_un_prefijo_de_codigo_no_se_empareja_con_el_codigo_completo():
    c = cruzar_nombres(["TGQ"], ["Llave General TGQ-X1"])
    assert c.pares == {}


def test_un_codigo_no_se_empareja_con_otro_que_lo_extiende():
    c = cruzar_nombres(["TD-Q1"], ["TD-Q1-ALUM"])
    assert c.pares == {}


def test_un_codigo_con_guion_si_se_empareja_dentro_de_un_nombre_largo():
    c = cruzar_nombres(["TG-A"], ["Llave general TG-A"])
    assert c.pares == {"TG-A": "Llave general TG-A"}


# --- una reclamación débil no descarta a una exacta ---------------------------------------------------------------


def test_el_exacto_gana_al_de_contenido_que_reclama_el_mismo_punto():
    c = cruzar_nombres(["Llave TG-A", "TG-A"], ["Llave TG-A"])
    assert c.pares == {"Llave TG-A": "Llave TG-A"}
    assert c.metodo["Llave TG-A"] == "exacto"
    assert c.sin_pareja_plano == ("TG-A",)


def test_dos_exactos_al_mismo_punto_siguen_siendo_ambiguos():
    c = cruzar_nombres(["TF-BOMBA", "tf bomba"], ["TF-BOMBA"])
    assert c.pares == {} and sorted(c.ambiguos) == ["TF-BOMBA", "tf bomba"]


def test_el_cruce_no_se_puede_modificar():
    c = cruzar_nombres(["TF-BOMBA"], ["TF-BOMBA"])
    assert isinstance(c.pares, MappingProxyType) and isinstance(c.metodo, MappingProxyType)
    with pytest.raises(TypeError):
        c.pares["otro"] = "x"  # type: ignore[index]


def test_cientos_de_nombres_contra_cientos_de_puntos_se_cruzan_rapido():
    nombres = [f"TD-{i}" for i in range(600)]
    puntos = [f"Tablero TD-{i} (piso {i % 9})" for i in range(1000)]
    inicio = time.perf_counter()
    c = cruzar_nombres(nombres, puntos)
    assert time.perf_counter() - inicio < 10.0
    assert len(c.pares) == 600


# --- el equipo solo sirve de respaldo si encaja exacto ----------------------------------------------------------


def test_un_equipo_generico_no_se_usa_para_emparejar_aunque_encaje_por_contenido():
    t = _topologia(Tablero("TD-Q1", "TG-A", 86.0, None, None, "ALUMBRADO"))
    c = cruzar_nombres(t.nombres_a_cruzar, ["Llave TG-A", "Tablero TD-Q9 (Alumbrado Piso 9)"])
    assert punto_de_tablero(t.tableros[0], c) == (None, None)
    assert derivar_jerarquia(t, c).jerarquia == {}


def test_un_equipo_exacto_si_resuelve_a_dos_columnas_con_el_mismo_nombre():
    t = _topologia(
        Tablero("TDF-ENF", "TG-B", 275.0, None, None, "CHILLER1"),
        Tablero("TDF-ENF", "TG-B", 275.0, None, None, "CHILLER2"),
    )
    c = cruzar_nombres(t.nombres_a_cruzar, ["Llave TG-B", "Chiller 1", "Chiller 2"])
    assert [punto_de_tablero(x, c)[0] for x in t.tableros] == ["Chiller 1", "Chiller 2"]


# --- la jerarquía derivada se valida --------------------------------------------------------------------------


def test_un_hijo_con_dos_padres_no_se_usa_y_se_avisa():
    t = _topologia(
        Tablero("TD-1", "TG-A", 10.0, None, None, None),
        Tablero("TD-2", "TG-A", 10.0, None, None, None),
        Tablero("TD-1", "TG-B", 10.0, None, None, None),  # el mismo rótulo en el cuadro de otro tablero
        Tablero("TD-3", "TG-B", 10.0, None, None, None),
    )
    c = cruzar_nombres(t.nombres_a_cruzar, ["TG-A", "TG-B", "TD-1", "TD-2", "TD-3"])
    r = derivar_jerarquia(t, c)
    assert r.jerarquia == {"TG-A": ("TD-2",), "TG-B": ("TD-3",)}
    assert any("TD-1" in a and "más de un tablero" in a for a in r.avisos)


def test_un_ciclo_en_la_jerarquia_se_rompe_y_se_avisa():
    t = _topologia(
        Tablero("TG-B", "TG-A", 10.0, None, None, None),
        Tablero("TD-1", "TG-A", 10.0, None, None, None),
        Tablero("TG-A", "TG-B", 10.0, None, None, None),
        Tablero("TD-2", "TG-B", 10.0, None, None, None),
    )
    c = cruzar_nombres(t.nombres_a_cruzar, ["TG-A", "TG-B", "TD-1", "TD-2"])
    r = derivar_jerarquia(t, c)
    assert not _hay_ciclo(r.jerarquia)
    assert any("ciclo" in a for a in r.avisos)


def _hay_ciclo(jerarquia) -> bool:
    for inicio in jerarquia:
        visto, pila = set(), [inicio]
        while pila:
            actual = pila.pop()
            for hijo in jerarquia.get(actual, ()):
                if hijo == inicio:
                    return True
                if hijo not in visto:
                    visto.add(hijo)
                    pila.append(hijo)
    return False
