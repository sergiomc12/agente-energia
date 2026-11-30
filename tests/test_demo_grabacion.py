"""La grabación que se publica (demo/grabacion.json) reproduce las tres preguntas sugeridas de verdad.

Si una herramienta cambia, o los datos sintéticos salen distintos, la clave de una respuesta grabada puede dejar de
coincidir. El revisor lo capturaría en silencio («revisor no disponible»), así que esta prueba exige que cada pregunta
llegue hasta un veredicto válido del revisor y no a un fallo de clave.
"""

from pathlib import Path

import pytest

from agente_energia.agente.casete import Casete, ClienteReproductor
from agente_energia.agente.catalogo import crear_registro
from agente_energia.agente.flujo import analizar
from agente_energia.web.__main__ import contexto_demo
from agente_energia.web.aplicacion import PREGUNTAS_SUGERIDAS

GRABACION = Path(__file__).parent.parent / "demo" / "grabacion.json"


@pytest.fixture(scope="module")
def registro():
    return crear_registro(contexto_demo())


def test_la_grabacion_publicada_esta_marcada_como_hecha_con_datos_sinteticos():
    assert Casete.cargar(GRABACION).sinteticos


@pytest.mark.parametrize("indice", range(len(PREGUNTAS_SUGERIDAS)))
def test_cada_pregunta_sugerida_llega_al_veredicto_del_revisor(registro, indice):
    reproductor = ClienteReproductor(Casete.cargar(GRABACION))
    resultado = analizar(reproductor, registro, PREGUNTAS_SUGERIDAS[indice], revisor=reproductor)
    veredicto = resultado.veredicto
    assert veredicto is not None and veredicto.valido, getattr(veredicto, "motivo", "sin veredicto")
    assert "no está en la grabación" not in " ".join(resultado.advertencias)


def test_la_primera_y_la_tercera_pregunta_quedan_verificadas_y_aprobadas(registro):
    for indice in (0, 2):
        reproductor = ClienteReproductor(Casete.cargar(GRABACION))
        resultado = analizar(reproductor, registro, PREGUNTAS_SUGERIDAS[indice], revisor=reproductor)
        assert resultado.verificacion.aprobado and resultado.aprobado
