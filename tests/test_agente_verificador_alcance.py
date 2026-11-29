"""Verificador: el alcance temporal que el informe le da a una cifra («al año», «al mes») debe ser el de su fuente."""

import json

import pytest

from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.cifras import extraer_cifras
from agente_energia.agente.verificador import verificar_cifras

# lo que devuelve `priorizar_acciones` para una acción: el mismo monto en tres alcances distintos
ACCION = {
    "ahorro_soles_evento": {"sin_igv": 2983.47, "con_igv": 3520.49},
    "ahorro_soles_mes": {"sin_igv": 904.15, "con_igv": 1066.9},
    "ahorro_soles_anio": {"sin_igv": 10849.79, "con_igv": 12802.76},
}


def paso(contenido: dict) -> PasoTraza:
    return PasoTraza(1, "priorizar_acciones", {}, True, json.dumps(contenido), contenido, 0.0)


def sin_respaldo(informe: str, contenido: dict = ACCION) -> list[str]:
    return [c.texto for c in verificar_cifras(informe, [paso(contenido)]).sin_respaldo]


# --- detección del alcance en el texto -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("informe", "alcance"),
    [
        ("Ahorra 10.849,79 soles al año sin IGV.", "anio"),
        ("Ahorra S/ 10 849 al año.", "anio"),
        ("Un ahorro de S/ 10 849 por año.", "anio"),
        ("Ahorros anuales de S/ 10 849.", "anio"),
        ("Ahorra 10.849,79 soles sin IGV al año.", "anio"),
        ("Ahorro anual de S/ 10 849.", "anio"),
        ("Ahorra 904,15 soles al mes.", "mes"),
        ("Ahorra S/ 904 por mes.", "mes"),
        ("Cuesta S/ 904 cada mes.", "mes"),
        ("Ahorro mensual de S/ 904.", "mes"),
        ("Ahorra 3.520,49 soles en ese evento.", None),
        ("Ahorra 3.520,49 soles.", None),
    ],
)
def test_el_alcance_temporal_se_lee_del_texto_que_rodea_a_la_cifra(informe, alcance):
    assert extraer_cifras(informe)[0].alcance == alcance


# --- coincidencia de alcance con la fuente -------------------------------------------------------------------------


def test_una_cifra_del_periodo_presentada_como_anual_no_se_respalda():
    # este es el error real que cometió el modelo: 3.520 es el ahorro del evento, no el del año
    assert sin_respaldo("Un coste extra de hasta 3.520 soles al año.") == ["3.520 soles"]


def test_la_misma_cifra_con_el_alcance_correcto_si_se_respalda():
    assert sin_respaldo("Un ahorro de 3.520,49 soles en ese evento.") == []
    assert sin_respaldo("Un ahorro de 12.802,76 soles al año con IGV.") == []
    assert sin_respaldo("Un ahorro de 1.066,9 soles al mes con IGV.") == []


@pytest.mark.parametrize(
    "informe",
    [
        "Ahorra 904,15 soles al año.",  # monto mensual presentado como anual
        "Ahorra 10.849,79 soles al mes.",  # monto anual presentado como mensual
        "Ahorra 2.983,47 soles al mes.",  # monto del evento presentado como mensual
        "Ahorro anual de S/ 3.520,49.",  # el alcance antes de la cifra también cuenta
        "Ahorro mensual de S/ 12.802,76.",
    ],
)
def test_una_cifra_con_el_alcance_de_otra_magnitud_se_marca(informe):
    assert sin_respaldo(informe)


def test_sin_alcance_en_el_texto_basta_con_que_el_valor_este_en_alguna_fuente():
    assert sin_respaldo("Ahorra 3.520,49 soles.") == []
    assert sin_respaldo("Ahorra 12.802,76 soles.") == []


def test_una_fuente_sin_alcance_en_su_clave_respalda_cualquier_alcance_del_texto():
    neutra = {"soles_total": 777.0}
    assert sin_respaldo("Cuesta 777 soles al mes.", neutra) == []
    assert sin_respaldo("Cuesta 777 soles al año.", neutra) == []


def test_la_energia_mensual_de_una_fila_de_meses_no_vale_como_anual():
    contenido = {"meses": [{"mes": "2026-04", "kwh": 36160.4}]}
    assert sin_respaldo("Consumió 36.160 kWh al mes.", contenido) == []
    assert sin_respaldo("Consumió 36.160 kWh al año.", contenido) == ["36.160 kWh"]


def test_un_texto_de_la_herramienta_con_su_propio_alcance_tambien_cuenta():
    contenido = {"por_que": "Ahorra 10.849,79 soles al año si se corrige."}
    assert sin_respaldo("Ahorra 10.849,79 soles al año.", contenido) == []
    assert sin_respaldo("Ahorra 10.849,79 soles al mes.", contenido) == ["10.849,79 soles"]


def test_si_otra_fuente_si_coincide_en_alcance_la_cifra_se_respalda():
    contenido = {"ahorro_soles_evento": 500.0, "ahorro_soles_anio": 500.0}
    assert sin_respaldo("Ahorra S/ 500 al año.", contenido) == []


# --- el reproche dice qué pasó, para que el modelo pueda corregirlo -------------------------------------------------


def test_una_cifra_de_otro_alcance_explica_donde_esta_ese_valor_y_con_que_alcance():
    cifra = verificar_cifras("Un coste de hasta 3.520,49 soles al año.", [paso(ACCION)]).sin_respaldo[0]
    assert cifra.motivo and "priorizar_acciones" in cifra.motivo
    assert "periodo" in cifra.motivo and "año" in cifra.motivo


def test_una_cifra_que_no_existe_no_trae_motivo_de_alcance():
    cifra = verificar_cifras("Un coste de 9.999 soles al año.", [paso(ACCION)]).sin_respaldo[0]
    assert cifra.motivo is None


def test_la_correccion_cita_el_motivo_del_alcance_para_que_el_modelo_use_la_cifra_anual():
    from agente_energia.agente.cliente import ClienteGuionado
    from agente_energia.agente.flujo import analizar
    from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
    from agente_energia.agente.registro import Herramienta, Registro

    registro = Registro(
        [Herramienta("priorizar_acciones", "x", {"type": "object", "properties": {}}, lambda: dict(ACCION))]
    )
    cliente = ClienteGuionado(
        [
            RespuestaLLM("", (LlamadaHerramienta("c1", "priorizar_acciones", {}),), 1, 1, 0.1),
            RespuestaLLM("Hasta 3.520,49 soles al año.", (), 1, 1, 0.1),
            RespuestaLLM("Hasta 12.802,76 soles al año con IGV.", (), 1, 1, 0.1),
        ]
    )
    r = analizar(cliente, registro, "q", revisor=None)
    reproche = cliente.pedidos[2][0][-1]["content"]
    assert "3.520,49 soles" in reproche and "periodo" in reproche and "priorizar_acciones" in reproche
    assert r.aprobado and r.texto == "Hasta 12.802,76 soles al año con IGV."
