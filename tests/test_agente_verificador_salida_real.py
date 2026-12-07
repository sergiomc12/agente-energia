"""Verificador: el alcance (año, mes, evento) se vigila con la SALIDA REAL de `priorizar_acciones`.

Una auditoría independiente encontró que las pruebas de alcance usaban un fixture sin `frase_de_ahorro`, que la
salida real sí trae: ese texto repite los montos sin su alcance estructurado y hacía que «3.520 soles al año» (el
total de un evento) saliera respaldada. Estas pruebas usan la frase tal como la escribe el código.
"""

import json

import pytest

from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.catalogo_acciones import _frase_de_ahorro, priorizar_acciones
from agente_energia.agente.cifras import extraer_cifras
from agente_energia.agente.verificador import verificar_cifras
from agente_energia.formato import soles_es
from agente_energia.web.__main__ import contexto_demo


def _accion() -> dict:
    accion = {
        "ahorro_soles_evento": {"sin_igv": 2983.47, "con_igv": 3520.49},
        "ahorro_soles_mes": {"sin_igv": 904.15, "con_igv": 1066.9},
        "ahorro_soles_anio": {"sin_igv": 10849.79, "con_igv": 12802.76},
    }
    accion["frase_de_ahorro"] = _frase_de_ahorro(accion, True)
    return accion


def _paso(contenido: dict) -> PasoTraza:
    return PasoTraza(1, "priorizar_acciones", {}, True, json.dumps(contenido), contenido, 0.0)


def _sin_respaldo(informe: str, contenido: dict) -> list[str]:
    return [c.texto for c in verificar_cifras(informe, [_paso(contenido)]).sin_respaldo]


@pytest.mark.parametrize(
    "informe",
    [
        "Se ahorran 3.520 soles al año.",  # el error real: el total del evento presentado como anual
        "Se ahorran S/ 3.520,49 al año con IGV.",
        "Se ahorran S/ 2.983,47 al año.",  # el mismo evento sin IGV, presentado como anual
        "Se ahorran S/ 10.849,79 al mes.",  # el anual sin IGV presentado como mensual
        "Se ahorran S/ 12.802,76 al mes.",
        "Se ahorran S/ 12.802,76 en el evento analizado.",  # el anual presentado como lo de un evento
        "Se ahorran S/ 1.066,90 al año.",  # el mensual presentado como anual
        "Ahorro mensual de S/ 3.520,49.",
    ],
)
def test_una_cifra_con_el_alcance_de_otra_se_marca_aunque_la_frase_de_la_herramienta_la_repita(informe):
    assert _sin_respaldo(informe, {"acciones": [_accion()]}), informe


@pytest.mark.parametrize(
    "informe",
    [
        "Se ahorran S/ 12.802,76 al año con IGV (S/ 10.849,79 sin IGV).",
        "Se ahorran S/ 10.849,79 al año sin IGV.",
        "Se ahorran S/ 1.066,90 al mes con IGV.",
        "Se ahorran S/ 904,15 al mes sin IGV.",
        "Se ahorran S/ 3.520,49 en el evento analizado.",
        "Se ahorran S/ 2.983,47 en ese evento sin IGV.",
        "Se ahorran S/ 3.520,49.",  # sin alcance escrito no se exige ninguno
    ],
)
def test_la_cifra_con_su_alcance_correcto_sigue_respaldada(informe):
    assert _sin_respaldo(informe, {"acciones": [_accion()]}) == [], informe


def test_la_frase_de_ahorro_copiada_tal_cual_se_aprueba():
    accion = _accion()
    assert _sin_respaldo(accion["frase_de_ahorro"], {"acciones": [accion]}) == []


def test_una_frase_con_ahorro_anual_no_dice_a_la_vez_que_no_se_anualiza():
    frase = _accion()["frase_de_ahorro"]
    assert "al año con IGV" in frase and "periodo analizado" in frase
    assert "no se anualiza" not in frase


def test_el_error_real_se_marca_con_la_salida_real_de_priorizar_acciones():
    contenido = priorizar_acciones(contexto_demo())
    accion = next(a for a in contenido["acciones"] if a["ahorro_soles_evento"] and a["ahorro_soles_anio"])
    evento = soles_es(accion["ahorro_soles_evento"]["con_igv"])
    anual = soles_es(accion["ahorro_soles_anio"]["con_igv"])
    assert _sin_respaldo(f"Se ahorran {evento} al año.", contenido), "el total del evento no es el del año"
    assert _sin_respaldo(f"Se ahorran {anual} en el evento analizado.", contenido), "el anual no es el del evento"
    assert _sin_respaldo(f"Se ahorran {anual} al año.", contenido) == []
    assert _sin_respaldo(f"Se ahorran {evento} en el evento analizado.", contenido) == []


@pytest.mark.parametrize(
    ("informe", "alcance"),
    [
        ("Ahorra 3.520,49 soles en ese evento.", "periodo"),
        ("Ahorra S/ 3.520,49 con IGV en el evento o periodo analizado.", "periodo"),
        ("Ahorra S/ 3.520,49 durante el evento.", "periodo"),
        ("Ahorra S/ 3.520,49 del evento.", "periodo"),
        ("Ahorra S/ 904 al mes en el evento.", "mes"),  # lo más cercano manda: «al mes» pegado a la cifra
        ("Ahorra S/ 3.520,49 por evento.", "periodo"),
        ("Ahorra S/ 3.520,49 en el periodo.", None),  # un «periodo» suelto puede ser un mes completo: no es el evento
    ],
)
def test_el_evento_es_un_alcance_que_se_lee_del_texto(informe, alcance):
    assert extraer_cifras(informe)[0].alcance == alcance
