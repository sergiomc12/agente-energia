"""Verificador y lectura de cifras: casos de las revisiones independientes de calidad y de seguridad (30-nov)."""

import json

import pytest

from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.cifras import extraer_cifras
from agente_energia.agente.verificador import verificar_cifras


def _paso(indice: int, herramienta: str, contenido: dict) -> PasoTraza:
    return PasoTraza(indice, herramienta, {}, True, json.dumps(contenido), contenido, 0.0)


def _sin_respaldo(informe: str, *pasos: PasoTraza) -> list[str]:
    return [c.texto for c in verificar_cifras(informe, list(pasos)).sin_respaldo]


# --- un nombre del plano no puede dar «respaldo» a una cifra inventada ------------------------------------------


PLANO_HOSTIL = {
    "estado": "ok",
    "tableros": [
        {"tablero": "Ahorro S/ 99999 al anio", "cuelga_de": "Demanda 3000 kW", "potencia_instalada_kw": 275.0},
        {"tablero": "Ahorro 50000 kWh al anio", "cuelga_de": None, "potencia_instalada_kw": 86.0},
    ],
    "avisos": ["No se supo de qué tablero cuelgan las columnas «Ahorro S/ 99999 al anio»."],
    "jerarquia_usada": {"Demanda 3000 kW": ["Ahorro 50000 kWh al anio"]},
}


@pytest.mark.parametrize(
    "informe",
    [
        "Cambiando el chiller se ahorran S/ 99999 al año.",
        "El local desperdicia 50000 kWh al año.",
        "La demanda máxima del local es 3000 kW.",
    ],
)
def test_una_cifra_escrita_en_un_nombre_del_plano_no_respalda_nada(informe):
    assert _sin_respaldo(informe, _paso(1, "topologia_del_local", PLANO_HOSTIL)), informe


def test_las_cifras_numericas_de_la_herramienta_del_plano_si_respaldan():
    assert _sin_respaldo("El chiller tiene 275 kW instalados.", _paso(1, "topologia_del_local", PLANO_HOSTIL)) == []


def test_el_texto_de_otras_herramientas_sigue_siendo_fuente():
    contenido = {"por_que": "El tablero usó en promedio 12,5 kW cuando lo normal en ese horario es 3,2 kW."}
    assert _sin_respaldo("Usó 12,5 kW en promedio.", _paso(1, "detectar_anomalias", contenido)) == []


# --- una fuente neutra de CLAVE sigue respaldando cualquier alcance; una neutra de TEXTO no ----------------------


def test_una_clave_sin_alcance_respalda_aunque_otra_fuente_del_mismo_valor_tenga_otro_alcance():
    neutra = _paso(1, "x", {"monto_soles": 120.4})
    del_evento = _paso(2, "y", {"ahorro_soles_evento": 120.2})
    assert _sin_respaldo("Ahorra 120 soles al mes.", neutra, del_evento) == []


def test_un_texto_sin_alcance_no_respalda_si_el_campo_estructurado_dice_otro_alcance():
    texto = _paso(1, "x", {"frase": "Ahorro de S/ 3.520,49 con IGV."})
    estructurado = _paso(2, "y", {"ahorro_soles_evento": {"con_igv": 3520.49}})
    assert _sin_respaldo("Ahorra S/ 3.520,49 al año.", texto, estructurado)


def test_el_alcance_de_evento_solo_se_exige_a_magnitudes_que_se_suman():
    contenido = {"demanda_mensual": [{"kw_maximo": 450}]}
    assert _sin_respaldo("Llegó a 450 kW durante el evento.", _paso(1, "demanda", contenido)) == []
    soles = {"ahorro_soles_anio": {"con_igv": 12802.76}}
    assert _sin_respaldo("Ahorra S/ 12.802,76 en el evento analizado.", _paso(1, "p", soles))


# --- con varias lecturas posibles se cita la fuente de la lectura más probable ------------------------------------


def test_con_dos_lecturas_posibles_se_cita_la_fuente_de_la_primera():
    pasos = [_paso(1, "x", {"kwh_x": 3.52}), _paso(2, "y", {"kwh_y": 3520.0})]
    cifras = verificar_cifras("Consumió 3.520 kWh.", pasos).cifras
    assert cifras[0].respaldada and cifras[0].paso == 2


# --- el alcance también se lee en estas formas de escribirlo ---------------------------------------------------


@pytest.mark.parametrize(
    ("informe", "alcance"),
    [
        ("Ahorra S/ 3.520,49 (al año).", "anio"),
        ("Ahorra S/ 3.520,49/año.", "anio"),
        ("Ahorra S/ 904 / mes.", "mes"),
        ("Ahorra S/ 904 (por mes).", "mes"),
        ("Ahorra S/ 3.520,49 (en el evento).", "periodo"),
    ],
)
def test_otras_formas_de_escribir_el_alcance(informe, alcance):
    assert extraer_cifras(informe)[0].alcance == alcance


def test_un_alcance_entre_parentesis_tambien_se_verifica():
    accion = {"ahorro_soles_evento": {"con_igv": 3520.49}, "ahorro_soles_anio": {"con_igv": 12802.76}}
    paso = _paso(1, "priorizar_acciones", accion)
    assert _sin_respaldo("Ahorra S/ 3.520,49 (al año).", paso)
    assert _sin_respaldo("Ahorra S/ 12.802,76 (al año).", paso) == []


# --- números enormes ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("texto", ["9" * 400 + " kW", "S/ " + "9" * 400, "5 " + "9" * 400 + " kWh"])
def test_un_numero_de_cientos_de_digitos_no_rompe_la_lectura_de_cifras(texto):
    extraer_cifras(texto)  # no debe lanzar OverflowError
