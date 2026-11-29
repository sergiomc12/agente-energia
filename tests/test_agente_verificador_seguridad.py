"""Verificador: texto hostil o degenerado del modelo (Unicode, repeticiones, tamaño) sin congelar ni dejar pasar."""

import json
import time

import pytest

from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.cifras import extraer_cifras
from agente_energia.agente.verificador import MAX_CHARS_INFORME, verificar_cifras


def paso(contenido: dict) -> PasoTraza:
    return PasoTraza(1, "h", {}, True, json.dumps(contenido), contenido, 0.0)


@pytest.mark.parametrize(
    "informe",
    [
        "Gasta 5000 k​Wh.",  # espacio de ancho cero dentro de la unidad
        "Gasta 5​000 kWh.",  # y dentro del número
        "Gasta 5000﻿kWh.",
        "Gasta ５０００ kWh.",  # dígitos de ancho completo
        "Gasta 5000 k­Wh.",  # guion blando
    ],
)
def test_los_caracteres_invisibles_y_de_ancho_completo_no_esconden_una_cifra(informe):
    cifras = extraer_cifras(informe)
    assert [c.valores for c in cifras] == [(5000.0,)]


@pytest.mark.parametrize(
    ("informe", "unidad"),
    [
        ("Ahorra 5000 sol.", "soles"),
        ("Ahorra 5000 nuevos soles.", "soles"),
        ("Gasta 5000 kilovatios hora.", "energia"),
        ("Gasta 5000 kilovatios-hora.", "energia"),
        ("Marca 5000 kilovatios.", "potencia"),
        ("Marca 5 megavatios.", "potencia"),
    ],
)
def test_otras_formas_de_escribir_las_unidades(informe, unidad):
    assert [c.unidad for c in extraer_cifras(informe)] == [unidad]


@pytest.mark.parametrize("repeticion", ["000 ", "000 ", "000 ", "111 "])
def test_una_repeticion_degenerada_de_grupos_de_miles_no_congela_al_verificador(repeticion):
    informe = "Informe: " + repeticion * 12_000  # ~50 KB, como una repetición sin fin de un modelo
    inicio = time.monotonic()
    verificar_cifras(informe, [paso({"soles_mes": 1.0})])
    assert time.monotonic() - inicio < 2.0


def test_un_informe_gigante_no_se_aprueba_y_se_dice_por_que():
    informe = "Ahorra S/ 1090. " * (MAX_CHARS_INFORME // 10)
    inicio = time.monotonic()
    r = verificar_cifras(informe, [paso({"soles_mes": 1090.0})])
    assert time.monotonic() - inicio < 2.0
    assert r.demasiado_largo and not r.aprobado


def test_un_informe_de_tamano_normal_no_se_marca_como_largo():
    assert not verificar_cifras("Ahorra S/ 1090.", [paso({"soles_mes": 1090.0})]).demasiado_largo


def test_muchas_cifras_sin_respaldo_se_verifican_en_tiempo_razonable():
    informe = " ".join(f"S/ {n}" for n in range(1000, 1600))
    pasos = [paso({"soles_mes": float(n), "kwh": float(n)}) for n in range(2000, 2100)]
    inicio = time.monotonic()
    r = verificar_cifras(informe, pasos)
    assert time.monotonic() - inicio < 2.0
    assert len(r.sin_respaldo) == 600
