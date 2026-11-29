"""Integridad de la lista de funcionalidades: el arnés no puede mentir sobre lo que existe."""

import json
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
LISTA = json.loads((RAIZ / "feature_list.json").read_text(encoding="utf-8"))["funcionalidades"]


def test_los_identificadores_son_unicos():
    ids = [f["id"] for f in LISTA]
    assert len(ids) == len(set(ids))


def test_cada_prueba_declarada_existe():
    for f in LISTA:
        for ruta in f["prueba"] or []:
            assert (RAIZ / ruta).is_file(), f"{f['id']} apunta a una prueba que no existe: {ruta}"


def test_las_pruebas_son_listas_de_rutas_o_nulo():
    assert all(f["prueba"] is None or isinstance(f["prueba"], list) for f in LISTA)


def test_una_prueba_declarada_no_puede_ser_una_lista_vacia():
    assert all(f["prueba"] is None or len(f["prueba"]) > 0 for f in LISTA)


def test_cada_funcionalidad_tiene_titulo_y_prueba_explicita():
    assert all(f["titulo"].strip() and "prueba" in f for f in LISTA)
