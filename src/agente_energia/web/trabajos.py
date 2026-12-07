"""Gestor de trabajos de análisis: cada pregunta corre en su hilo y la interfaz consulta el avance en vivo.

Un análisis con el modelo local tarda decenas de segundos; por eso la interfaz no espera la respuesta: inicia
un trabajo y consulta su estado (fase, herramientas ya llamadas y, al final, el resultado completo).
"""

import copy
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable

from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.flujo import ResultadoAnalisis
from agente_energia.errores import ErrorDatos
from agente_energia.web.serializacion import limpio, paso_a_dict, resultado_a_dict

MAX_CHARS_PREGUNTA = 2000
MAX_SIMULTANEOS = 1
MAX_CONSERVADOS = 20

Ejecutor = Callable[..., ResultadoAnalisis]  # (pregunta, observador, [conversacion=id])


class ErrorOcupado(ErrorDatos):
    """Ya hay tantos análisis en curso como permite el gestor."""


class GestorDeTrabajos:
    def __init__(
        self,
        ejecutar: Ejecutor,
        max_simultaneos: int = MAX_SIMULTANEOS,
        max_conservados: int = MAX_CONSERVADOS,
    ):
        self._ejecutar = ejecutar
        self._max_simultaneos = max_simultaneos
        self._max_conservados = max_conservados
        self._trabajos: OrderedDict[str, dict] = OrderedDict()
        self._cerrojo = threading.Lock()

    def iniciar(self, pregunta: str, conversacion: str | None = None) -> str:
        pregunta = limpio(pregunta).strip() if isinstance(pregunta, str) else ""
        if not pregunta or len(pregunta) > MAX_CHARS_PREGUNTA:
            raise ValueError(
                f"ERROR: la pregunta está vacía o supera {MAX_CHARS_PREGUNTA} caracteres.\n"
                "WHY: una pregunta vacía no se puede analizar y una muy larga encarece el análisis.\n"
                "FIX: escribir una pregunta corta, por ejemplo «¿dónde se puede ahorrar más?»."
            )
        with self._cerrojo:
            if self._en_curso() >= self._max_simultaneos:
                raise ErrorOcupado(
                    f"ERROR: ya hay {self._max_simultaneos} análisis en curso (el máximo).\n"
                    "WHY: se limita cuántos corren a la vez para no saturar la máquina.\n"
                    "FIX: esperar a que termine uno y volver a preguntar."
                )
            id_ = uuid.uuid4().hex[:12]
            self._trabajos[id_] = {
                "id": id_,
                "pregunta": pregunta,
                "estado": "en_curso",
                "fase": "consultando",
                "pasos": [],
                "resultado": None,
                "error": None,
            }
            self._podar()
        try:
            datos = {} if conversacion is None else {"conversacion": conversacion}
            threading.Thread(target=self._correr, args=(id_, pregunta), kwargs=datos, daemon=True).start()
        except Exception:  # noqa: BLE001 (sin hilo el trabajo no corre: se marca y no ocupa el único cupo)
            self._actualizar(
                id_,
                estado="error",
                error=(
                    "ERROR: no se pudo iniciar el análisis (el sistema no dio un hilo nuevo).\n"
                    "WHY: la máquina está al límite de procesos o de memoria.\n"
                    "FIX: cerrar programas que no se usen y volver a preguntar."
                ),
            )
        return id_

    def consultar(self, id_: str) -> dict | None:
        """Copia del estado actual del trabajo (o None si no existe o ya se descartó)."""
        with self._cerrojo:
            trabajo = self._trabajos.get(id_)
            return copy.deepcopy(trabajo) if trabajo is not None else None

    def _en_curso(self) -> int:
        return sum(1 for t in self._trabajos.values() if t["estado"] == "en_curso")

    def _podar(self) -> None:
        while len(self._trabajos) > self._max_conservados:
            terminado = next((k for k, t in self._trabajos.items() if t["estado"] != "en_curso"), None)
            if terminado is None:
                return
            del self._trabajos[terminado]

    def _actualizar(self, id_: str, **cambios) -> None:
        with self._cerrojo:
            if id_ in self._trabajos:
                self._trabajos[id_].update(cambios)

    def _observar(self, id_: str, tipo: str, dato: object) -> None:
        with self._cerrojo:
            trabajo = self._trabajos.get(id_)
            if trabajo is None:
                return
            if tipo == "fase":
                trabajo["fase"] = str(dato)
            elif tipo == "paso" and isinstance(dato, PasoTraza):
                trabajo["pasos"].append(paso_a_dict(dato))

    def _correr(self, id_: str, pregunta: str, **datos) -> None:
        try:
            resultado = self._ejecutar(pregunta, lambda tipo, dato: self._observar(id_, tipo, dato), **datos)
            self._actualizar(id_, estado="listo", fase="listo", resultado=resultado_a_dict(resultado))
        except ErrorDatos as error:
            self._actualizar(id_, estado="error", error=str(error))
        except Exception as error:  # noqa: BLE001 (un fallo inesperado no debe dejar el trabajo colgado)
            self._actualizar(
                id_,
                estado="error",
                error=(
                    f"ERROR: el análisis falló con {type(error).__name__}.\n"
                    "WHY: fallo inesperado dentro del agente.\n"
                    "FIX: reintentar; si se repite, revisar el registro del servidor."
                ),
            )
