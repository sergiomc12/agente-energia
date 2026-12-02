"""La grabación del modo sin mediciones (demo/grabacion_recibos.json) reproduce las cuatro preguntas sugeridas.

Misma razón que `test_demo_grabacion.py`: si una herramienta, el prompt o los datos sintéticos cambian, la clave de una
respuesta grabada deja de coincidir y el revisor fallaría en silencio. Además exige lo que se ve en la demostración:
cada respuesta trae cifras, todas respaldadas por una herramienta, y ninguna conserva huecos de la plantilla del
formato (la redacción original de la segunda pregunta los dejaba: Qwen3.5-9B no llamaba a ninguna herramienta).
"""

import re
from pathlib import Path

import pytest

from agente_energia.agente.casete import Casete, ClienteReproductor
from agente_energia.agente.catalogo import crear_registro
from agente_energia.agente.flujo import analizar
from agente_energia.web.__main__ import contexto_demo_recibos
from agente_energia.web.aplicacion import PREGUNTAS_SUGERIDAS_RECIBOS

GRABACION = Path(__file__).parent.parent / "demo" / "grabacion_recibos.json"
HUECO_DE_PLANTILLA = re.compile(r"\[[^\]\n]{2,40}\]")  # «[mes específico]», «[porcentaje]»


@pytest.fixture(scope="module")
def registro():
    return crear_registro(contexto_demo_recibos())


def _analizar(registro, indice):
    reproductor = ClienteReproductor(Casete.cargar(GRABACION))
    return analizar(reproductor, registro, PREGUNTAS_SUGERIDAS_RECIBOS[indice], revisor=reproductor)


def test_la_grabacion_de_recibos_esta_marcada_como_hecha_con_datos_sinteticos():
    assert Casete.cargar(GRABACION).sinteticos


@pytest.mark.parametrize("indice", range(len(PREGUNTAS_SUGERIDAS_RECIBOS)))
def test_cada_pregunta_sugerida_llega_al_veredicto_del_revisor(registro, indice):
    resultado = _analizar(registro, indice)
    veredicto = resultado.veredicto
    assert veredicto is not None and veredicto.valido, getattr(veredicto, "motivo", "sin veredicto")
    assert "no está en la grabación" not in " ".join(resultado.advertencias)


@pytest.mark.parametrize("indice", range(len(PREGUNTAS_SUGERIDAS_RECIBOS)))
def test_cada_respuesta_queda_verificada_aprobada_y_con_cifras_respaldadas(registro, indice):
    resultado = _analizar(registro, indice)
    assert resultado.verificacion.aprobado and resultado.aprobado
    assert resultado.verificacion.hay_cifras, "una respuesta sin cifras no demuestra nada"
    assert not resultado.verificacion.sin_respaldo
    assert not resultado.advertencias


@pytest.mark.parametrize("indice", range(len(PREGUNTAS_SUGERIDAS_RECIBOS)))
def test_ninguna_respuesta_conserva_huecos_de_la_plantilla(registro, indice):
    texto = _analizar(registro, indice).texto
    assert not HUECO_DE_PLANTILLA.search(texto), HUECO_DE_PLANTILLA.search(texto).group(0)
