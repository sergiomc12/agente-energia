"""Tipos de mensaje entre el agente y el modelo de lenguaje (formato compatible con OpenAI)."""

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class LlamadaHerramienta:
    """Una herramienta que el modelo pide ejecutar.

    `argumentos` es None cuando el modelo mandó un JSON ilegible; el texto original queda en
    `argumentos_crudos` para devolverle un error que le permita corregirse.
    """

    id: str
    nombre: str
    argumentos: dict | None
    argumentos_crudos: str | None = None


@dataclass(frozen=True)
class RespuestaLLM:
    """Lo que devuelve una llamada al modelo: texto o llamadas a herramientas, más el costo."""

    texto: str
    llamadas: tuple[LlamadaHerramienta, ...]
    tokens_entrada: int
    tokens_salida: int
    segundos: float
    truncado: bool = False  # el modelo se quedó sin max_tokens a mitad de su respuesta (finish_reason = length)


def mensaje_asistente(respuesta: RespuestaLLM) -> dict:
    """Reconstruye el mensaje del asistente para devolverlo al modelo en la siguiente ronda."""
    if not respuesta.llamadas:
        return {"role": "assistant", "content": respuesta.texto}
    return {
        "role": "assistant",
        "content": respuesta.texto or None,
        "tool_calls": [
            {
                "id": llamada.id,
                "type": "function",
                "function": {"name": llamada.nombre, "arguments": _argumentos_en_texto(llamada)},
            }
            for llamada in respuesta.llamadas
        ],
    }


def _argumentos_en_texto(llamada: LlamadaHerramienta) -> str:
    if llamada.argumentos is None:
        return llamada.argumentos_crudos or "{}"
    return json.dumps(llamada.argumentos, ensure_ascii=False)
