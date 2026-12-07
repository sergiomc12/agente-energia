"""Memoria de las conversaciones abiertas: lo justo para dar continuidad sin llenar el contexto del modelo.

Vive en memoria (se pierde al reiniciar) y tiene topes: pocos turnos por conversación, respuestas acotadas y un
número máximo de conversaciones, descartando la más antigua.
"""

import threading
from collections import OrderedDict
from dataclasses import replace

from agente_energia.agente.flujo import Turno

MAX_CONVERSACIONES = 50
MAX_TURNOS = 6
MAX_CHARS_RESPUESTA = 2000
# ocupa el lugar de una respuesta que no se aprobó: si su texto volviera al historial, el modelo podría repetirlo en un
# turno sin recomendaciones (sin revisor) y saldría como verificado
RESPUESTA_NO_VERIFICADA = (
    "(Mi respuesta anterior no pasó la verificación y no la conservo. Si me la piden, vuelvo a consultar las "
    "herramientas.)"
)


class Conversaciones:
    def __init__(self, max_conversaciones: int = MAX_CONVERSACIONES, max_turnos: int = MAX_TURNOS):
        self._max_conversaciones = max_conversaciones
        self._max_turnos = max_turnos
        self._turnos: OrderedDict[str, tuple[Turno, ...]] = OrderedDict()
        self._cerrojo = threading.Lock()

    def historial(self, id_: str) -> tuple[Turno, ...]:
        with self._cerrojo:
            return self._turnos.get(id_, ())

    def agregar(self, id_: str, turno: Turno) -> None:
        if len(turno.respuesta) > MAX_CHARS_RESPUESTA:
            turno = replace(turno, respuesta=turno.respuesta[:MAX_CHARS_RESPUESTA] + "…")
        with self._cerrojo:
            anteriores = self._turnos.get(id_, ())
            usado = max([turno.mayor_indice(), *(t.mayor_indice() for t in anteriores)])
            self._turnos[id_] = (*anteriores, replace(turno, ultimo_indice=usado))[-self._max_turnos :]
            self._turnos.move_to_end(id_)
            while len(self._turnos) > self._max_conversaciones:
                self._turnos.popitem(last=False)
