"""Casete: graba las respuestas de un modelo de lenguaje y las reproduce después sin modelo.

Sirve para que una demostración corra en una máquina sin GPU (o para que alguien pruebe el proyecto sin montar un
modelo): se graba una vez con el modelo real y luego se reproduce. Lo que se reproduce es solo lo que dijo el modelo;
las herramientas y el verificador de cifras corren de verdad contra los datos, así que una cifra grabada que ya no
esté respaldada por una herramienta se marca igual que con el modelo real.

Cada respuesta se guarda bajo una clave que no depende de lo que devolvieron las herramientas (podría variar en el
último decimal entre sistemas): el prompt de sistema, el primer mensaje del usuario y cuántos turnos del asistente
van. Con la misma pregunta y los mismos prompts, el turno N siempre es el mismo.
"""

import contextlib
import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from agente_energia.agente.cliente import ClienteLLM, ErrorModelo
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM

VERSION = 1
MODELO_SIN_NOMBRE = "grabación"


def _contenido(mensaje: Mapping | None) -> str:
    contenido = mensaje.get("content") if mensaje else None
    return contenido if isinstance(contenido, str) else ""


def _primero(mensajes: Sequence[Mapping], rol: str) -> Mapping | None:
    return next((m for m in mensajes if m.get("role") == rol), None)


# El revisor rodea los datos con un delimitador aleatorio (contra la inyección de instrucciones): cambia en cada
# ejecución y no es parte de lo que se le preguntó, así que se descarta de la clave.
_DELIMITADOR_ALEATORIO = re.compile(r"(<<<(?:FIN )?DATOS) [0-9A-Za-z]+(>>>)")


def clave_del_pedido(mensajes: Sequence[Mapping]) -> str:
    """Identifica un pedido al modelo sin mirar lo que devolvieron las herramientas."""
    turnos = sum(1 for m in mensajes if m.get("role") == "assistant")
    usuario = _DELIMITADOR_ALEATORIO.sub(r"\1\2", _contenido(_primero(mensajes, "user")))
    partes = [_contenido(_primero(mensajes, "system")), usuario, str(turnos)]
    return hashlib.sha256("\x1f".join(partes).encode("utf-8")).hexdigest()[:32]


# --- (de)serialización ----------------------------------------------------------------------------------------


def _a_dict(respuesta: RespuestaLLM) -> dict:
    return {
        "texto": respuesta.texto,
        "llamadas": [
            {
                "id": llamada.id,
                "nombre": llamada.nombre,
                "argumentos": llamada.argumentos,
                "argumentos_crudos": llamada.argumentos_crudos,
            }
            for llamada in respuesta.llamadas
        ],
        "tokens_entrada": respuesta.tokens_entrada,
        "tokens_salida": respuesta.tokens_salida,
        "segundos": respuesta.segundos,
        "truncado": respuesta.truncado,
    }


def _llamada_de(datos: object) -> LlamadaHerramienta:
    if not isinstance(datos, dict) or not isinstance(datos.get("id"), str) or not isinstance(datos.get("nombre"), str):
        raise ValueError("una llamada a herramienta sin id o nombre")
    argumentos, crudos = datos.get("argumentos"), datos.get("argumentos_crudos")
    if argumentos is not None and not isinstance(argumentos, dict):
        raise ValueError("los argumentos de una llamada no son un objeto")
    if crudos is not None and not isinstance(crudos, str):
        raise ValueError("los argumentos crudos de una llamada no son texto")
    return LlamadaHerramienta(datos["id"], datos["nombre"], argumentos, crudos)


def _numero(valor: object, nombre: str) -> float:
    if isinstance(valor, bool) or not isinstance(valor, int | float):
        raise ValueError(f"«{nombre}» no es un número")
    return valor


def _de_dict(datos: object) -> RespuestaLLM:
    if not isinstance(datos, dict) or not isinstance(datos.get("texto"), str):
        raise ValueError("una respuesta sin texto")
    llamadas = datos.get("llamadas", [])
    if not isinstance(llamadas, list):
        raise ValueError("«llamadas» no es una lista")
    return RespuestaLLM(
        texto=datos["texto"],
        llamadas=tuple(_llamada_de(x) for x in llamadas),
        tokens_entrada=int(_numero(datos.get("tokens_entrada", 0), "tokens_entrada")),
        tokens_salida=int(_numero(datos.get("tokens_salida", 0), "tokens_salida")),
        segundos=float(_numero(datos.get("segundos", 0), "segundos")),
        truncado=bool(datos.get("truncado", False)),
    )


def _tiene_el_formato(datos: object) -> bool:
    return isinstance(datos, dict) and datos.get("version") == VERSION and isinstance(datos.get("respuestas"), dict)


def _error_de_archivo(ruta: Path, que_paso: str) -> ErrorModelo:
    return ErrorModelo(
        f"ERROR: la grabación {ruta.name!r} no se puede usar: {que_paso}.\n"
        "WHY: sin esa grabación la demostración no tiene respuestas que reproducir.\n"
        "FIX: volver a grabarla con un modelo real (--grabar RUTA) o apuntar a una grabación válida."
    )


# --- el archivo -----------------------------------------------------------------------------------------------


class Casete:
    """Las respuestas grabadas, en un archivo JSON. Seguro para grabar desde varios hilos."""

    def __init__(self, ruta: Path, modelo: str, respuestas: dict[str, dict]):
        self._ruta = ruta
        self._modelo = modelo
        self._respuestas = respuestas
        self._cerrojo = threading.Lock()

    @property
    def modelo(self) -> str:
        return self._modelo

    @classmethod
    def abrir(cls, ruta: Path | str) -> "Casete":
        """Para grabar: continúa una grabación existente (no la pisa) o empieza una vacía."""
        ruta = Path(ruta)
        return cls.cargar(ruta) if ruta.exists() else cls(ruta, "", {})

    @classmethod
    def cargar(cls, ruta: Path | str) -> "Casete":
        """Para reproducir: la grabación tiene que existir y ser válida."""
        ruta = Path(ruta)
        try:
            datos = json.loads(ruta.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise _error_de_archivo(ruta, "no existe") from None
        except (OSError, ValueError) as error:
            raise _error_de_archivo(ruta, f"no se pudo leer ({type(error).__name__})") from None
        if not _tiene_el_formato(datos):
            raise _error_de_archivo(ruta, f"no tiene el formato esperado (versión {VERSION})")
        try:
            for respuesta in datos["respuestas"].values():
                _de_dict(respuesta)
        except (ValueError, TypeError) as error:
            raise _error_de_archivo(ruta, f"una respuesta está mal formada ({error})") from None
        modelo = datos.get("modelo")
        return cls(ruta, modelo if isinstance(modelo, str) else "", dict(datos["respuestas"]))

    def buscar(self, clave: str) -> RespuestaLLM | None:
        with self._cerrojo:
            guardada = self._respuestas.get(clave)
        return None if guardada is None else _de_dict(guardada)

    def registrar(self, clave: str, respuesta: RespuestaLLM, modelo: str = "") -> None:
        with self._cerrojo:
            self._respuestas[clave] = _a_dict(respuesta)
            if modelo and not self._modelo:
                self._modelo = modelo
            self._escribir()

    def _escribir(self) -> None:
        """Escribe a un archivo temporal y lo renombra: un corte a mitad no deja una grabación a medias."""
        self._ruta.parent.mkdir(parents=True, exist_ok=True)
        temporal = self._ruta.with_name(self._ruta.name + ".tmp")
        contenido = {"version": VERSION, "modelo": self._modelo, "respuestas": self._respuestas}
        try:
            temporal.write_text(json.dumps(contenido, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(temporal, self._ruta)
        finally:
            with contextlib.suppress(OSError):
                temporal.unlink(missing_ok=True)


# --- los clientes ---------------------------------------------------------------------------------------------


class ClienteGrabador:
    """Envuelve a un cliente real: devuelve lo mismo que él y además guarda cada respuesta en el casete."""

    def __init__(self, real: ClienteLLM, casete: Casete):
        self._real = real
        self._casete = casete
        self.modelo: str = getattr(real, "modelo", MODELO_SIN_NOMBRE)
        self.url_visible: str = getattr(real, "url_visible", MODELO_SIN_NOMBRE)
        self.es_local: bool = getattr(real, "es_local", True)

    def completar(self, mensajes: Sequence[Mapping], herramientas: Sequence[Mapping] | None = None) -> RespuestaLLM:
        respuesta = self._real.completar(mensajes, herramientas)
        self._casete.registrar(clave_del_pedido(mensajes), respuesta, modelo=self.modelo)
        return respuesta


class ClienteReproductor:
    """Responde desde un casete, sin red ni modelo. Con `retardo_s` imita el ritmo de un modelo real."""

    es_local = True  # los datos no salen a ningún servidor: no hay servidor

    def __init__(self, casete: Casete, retardo_s: float = 0.0, dormir: Callable[[float], None] = time.sleep):
        if retardo_s < 0:
            raise ErrorModelo(
                f"ERROR: el retardo simulado {retardo_s} no puede ser negativo.\n"
                "WHY: no se puede esperar un tiempo menor que cero.\n"
                "FIX: usar 0 (sin espera) o un número de segundos positivo."
            )
        self._casete = casete
        self._retardo_s = retardo_s
        self._dormir = dormir
        self.modelo = casete.modelo or MODELO_SIN_NOMBRE
        self.url_visible = "grabación de la demostración"

    def completar(self, mensajes: Sequence[Mapping], herramientas: Sequence[Mapping] | None = None) -> RespuestaLLM:
        respuesta = self._casete.buscar(clave_del_pedido(mensajes))
        if respuesta is None:
            raise ErrorModelo(
                "ERROR: esta pregunta no está en la grabación de la demostración.\n"
                "WHY: sin un modelo en marcha solo se pueden reproducir las preguntas que se grabaron.\n"
                "FIX: elegir una de las preguntas sugeridas, o arrancar con un modelo (AGENTE_LLM_URL)."
            )
        if self._retardo_s:
            self._dormir(self._retardo_s)
        return respuesta
