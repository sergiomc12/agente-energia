"""Casete: graba las respuestas de un modelo de lenguaje y las reproduce después sin modelo.

Sirve para que una demostración corra en una máquina sin GPU (o para que alguien pruebe el proyecto sin montar un
modelo): se graba una vez con el modelo real y luego se reproduce. Lo que se reproduce es solo lo que dijo el modelo;
las herramientas y el verificador de cifras corren de verdad contra los datos, así que una cifra grabada que ya no
esté respaldada por una herramienta se marca igual que con el modelo real.

Cada respuesta se guarda bajo una clave que NO depende de lo que devolvieron las herramientas (podría variar en el
último decimal entre sistemas, y un cambio futuro en una herramienta no debe dejar sin voz al revisor): el prompt de
sistema, el primer mensaje del usuario sin la evidencia calculada en vivo, y cuántos turnos del asistente van. Con la
misma pregunta y el mismo informe, el turno N siempre es el mismo.

Una grabación lleva la marca `sinteticos`: solo es verdadera si TODAS las sesiones que la escribieron usaron los
datos de demostración. Una demostración pública solo acepta grabaciones con esa marca.
"""

import contextlib
import copy
import hashlib
import json
import math
import os
import re
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from agente_energia.agente.cliente import ClienteLLM, ErrorModelo
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
from agente_energia.agente.revisor import sin_evidencia_viva

VERSION = 1
MODELO_SIN_NOMBRE = "grabación"
MAX_BYTES_ARCHIVO = (
    8 * 1024 * 1024
)  # una grabación de la demo pesa decenas de KB: un archivo enorme no es una grabación
MAX_RETARDO_S = 30.0


def _contenido(mensaje: Mapping | None) -> str:
    """El texto de un mensaje. Un contenido que no es texto (partes de imagen, por ejemplo) se serializa para que dos
    pedidos distintos no colisionen en silencio."""
    contenido = mensaje.get("content") if mensaje else None
    if contenido is None:
        return ""
    if isinstance(contenido, str):
        return contenido
    return json.dumps(contenido, ensure_ascii=False, sort_keys=True, default=str)


def _primero(mensajes: Sequence[Mapping], rol: str) -> Mapping | None:
    return next((m for m in mensajes if m.get("role") == rol), None)


# El revisor rodea los datos con un delimitador aleatorio (contra la inyección de instrucciones): cambia en cada
# ejecución y no es parte de lo que se le preguntó, así que se descarta de la clave.
_DELIMITADOR_ALEATORIO = re.compile(r"(<<<(?:FIN )?DATOS) [0-9A-Za-z]+(>>>)")


def clave_del_pedido(mensajes: Sequence[Mapping]) -> str:
    """Identifica un pedido al modelo sin mirar lo que devolvieron las herramientas."""
    turnos = sum(1 for m in mensajes if m.get("role") == "assistant")
    usuario = sin_evidencia_viva(_DELIMITADOR_ALEATORIO.sub(r"\1\2", _contenido(_primero(mensajes, "user"))))
    partes = [_contenido(_primero(mensajes, "system")), usuario, str(turnos)]
    # JSON y no un separador: ningún texto puede imitar la frontera entre campos. NFC: el mismo texto pegado desde
    # otro sistema (letras compuestas o descompuestas) encuentra su grabación.
    texto = unicodedata.normalize("NFC", json.dumps(partes, ensure_ascii=False))
    return hashlib.sha256(texto.encode("utf-8", "replace")).hexdigest()[:32]


# --- (de)serialización ----------------------------------------------------------------------------------------


def _a_dict(respuesta: RespuestaLLM) -> dict:
    return {
        "texto": respuesta.texto,
        "llamadas": [
            {
                "id": llamada.id,
                "nombre": llamada.nombre,
                "argumentos": copy.deepcopy(llamada.argumentos),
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
    return LlamadaHerramienta(datos["id"], datos["nombre"], copy.deepcopy(argumentos), crudos)


def _numero(valor: object, nombre: str) -> float:
    if isinstance(valor, bool) or not isinstance(valor, int | float) or not math.isfinite(valor):
        raise ValueError(f"«{nombre}» no es un número finito")
    return valor


def _de_dict(datos: object) -> RespuestaLLM:
    if not isinstance(datos, dict) or not isinstance(datos.get("texto"), str):
        raise ValueError("una respuesta sin texto")
    llamadas = datos.get("llamadas", [])
    if not isinstance(llamadas, list):
        raise ValueError("«llamadas» no es una lista")
    truncado = datos.get("truncado", False)
    if not isinstance(truncado, bool):
        raise ValueError("«truncado» no es verdadero ni falso")
    return RespuestaLLM(
        texto=datos["texto"],
        llamadas=tuple(_llamada_de(x) for x in llamadas),
        tokens_entrada=int(_numero(datos.get("tokens_entrada", 0), "tokens_entrada")),
        tokens_salida=int(_numero(datos.get("tokens_salida", 0), "tokens_salida")),
        segundos=float(_numero(datos.get("segundos", 0), "segundos")),
        truncado=truncado,
    )


def _tiene_el_formato(datos: object) -> bool:
    return isinstance(datos, dict) and datos.get("version") == VERSION and isinstance(datos.get("respuestas"), dict)


def _error_de_archivo(ruta: Path, que_paso: str, para_grabar: bool = False) -> ErrorModelo:
    arreglo = (
        "mover o borrar ese archivo, o grabar en otra ruta."
        if para_grabar
        else "volver a grabarla con un modelo real (--grabar RUTA) o apuntar a una grabación válida."
    )
    return ErrorModelo(
        f"ERROR: la grabación {ruta.name!r} no se puede usar: {que_paso}.\n"
        "WHY: sin una grabación válida la demostración no tiene respuestas que reproducir.\n"
        f"FIX: {arreglo}"
    )


def _error_de_escritura(ruta: Path, causa: Exception) -> ErrorModelo:
    return ErrorModelo(
        f"ERROR: no se pudo guardar la grabación {ruta.name!r} ({type(causa).__name__}).\n"
        "WHY: la respuesta del modelo ya se pagó con tiempo de máquina; si no se guarda, hay que repetir el análisis.\n"
        "FIX: comprobar que la carpeta existe y se puede escribir, que ningún programa (antivirus, sincronizador) "
        "retiene el archivo, y repetir la pregunta."
    )


# --- el archivo -----------------------------------------------------------------------------------------------


class Casete:
    """Las respuestas grabadas, en un archivo JSON. Seguro para grabar desde varios hilos de un mismo proceso.

    Un archivo tiene un solo grabador a la vez: dos procesos (o dos instancias) sobre la misma ruta se pisarían.
    """

    def __init__(self, ruta: Path, modelo: str, respuestas: dict[str, dict], sinteticos: bool = False):
        self._ruta = ruta
        self._modelo = modelo
        self._respuestas = respuestas
        self._sinteticos = sinteticos
        self._cerrojo = threading.Lock()

    @property
    def modelo(self) -> str:
        return self._modelo

    @property
    def sinteticos(self) -> bool:
        """Verdadero solo si todas las sesiones de grabación usaron los datos de demostración."""
        return self._sinteticos

    @classmethod
    def abrir(cls, ruta: Path | str, sinteticos: bool = False) -> "Casete":
        """Para grabar: continúa una grabación existente (no la pisa) o empieza una vacía."""
        ruta = Path(ruta)
        if not ruta.exists() or _esta_vacio(ruta):
            return cls(ruta, "", {}, sinteticos)
        previo = cls._leer(ruta, para_grabar=True)
        return cls(ruta, previo._modelo, previo._respuestas, previo._sinteticos and sinteticos)

    @classmethod
    def cargar(cls, ruta: Path | str) -> "Casete":
        """Para reproducir: la grabación tiene que existir y ser válida."""
        return cls._leer(Path(ruta), para_grabar=False)

    @classmethod
    def _leer(cls, ruta: Path, para_grabar: bool) -> "Casete":
        try:
            tamano = ruta.stat().st_size
        except FileNotFoundError:
            raise _error_de_archivo(ruta, "no existe", para_grabar) from None
        except OSError as error:
            raise _error_de_archivo(ruta, f"no se pudo leer ({type(error).__name__})", para_grabar) from None
        if tamano > MAX_BYTES_ARCHIVO:
            raise _error_de_archivo(ruta, f"pesa más de {MAX_BYTES_ARCHIVO // 1024 // 1024} MiB", para_grabar)
        try:
            datos = json.loads(ruta.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            raise _error_de_archivo(ruta, "no existe", para_grabar) from None
        except (OSError, ValueError, RecursionError) as error:
            raise _error_de_archivo(ruta, f"no se pudo leer ({type(error).__name__})", para_grabar) from None
        if not _tiene_el_formato(datos):
            raise _error_de_archivo(ruta, f"no tiene el formato esperado (versión {VERSION})", para_grabar)
        try:
            for respuesta in datos["respuestas"].values():
                _de_dict(respuesta)
        except (ValueError, TypeError, OverflowError) as error:
            raise _error_de_archivo(ruta, f"una respuesta está mal formada ({error})", para_grabar) from None
        modelo = datos.get("modelo")
        return cls(
            ruta, modelo if isinstance(modelo, str) else "", dict(datos["respuestas"]), datos.get("sinteticos") is True
        )

    def buscar(self, clave: str) -> RespuestaLLM | None:
        with self._cerrojo:
            guardada = self._respuestas.get(clave)
        return None if guardada is None else _de_dict(guardada)

    def registrar(self, clave: str, respuesta: RespuestaLLM, modelo: str = "") -> None:
        """Guarda la respuesta. Si escribir falla, no queda nada a medias en memoria."""
        with self._cerrojo:
            nuevas = {**self._respuestas, clave: _a_dict(respuesta)}
            nombre = self._modelo or modelo
            self._escribir(nuevas, nombre)
            self._respuestas, self._modelo = nuevas, nombre

    def _escribir(self, respuestas: dict[str, dict], modelo: str) -> None:
        """Escribe a un archivo temporal y lo renombra: un corte a mitad no deja una grabación a medias."""
        contenido = {"version": VERSION, "modelo": modelo, "sinteticos": self._sinteticos, "respuestas": respuestas}
        temporal = self._ruta.with_name(f"{self._ruta.name}.{os.getpid()}.tmp")
        try:
            self._ruta.parent.mkdir(parents=True, exist_ok=True)
            temporal.write_text(json.dumps(contenido, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(temporal, self._ruta)
        except (OSError, UnicodeError) as error:
            raise _error_de_escritura(self._ruta, error) from None
        finally:
            with contextlib.suppress(OSError):
                temporal.unlink(missing_ok=True)


def _esta_vacio(ruta: Path) -> bool:
    """Un archivo recién creado (0 bytes o solo espacios) es una grabación vacía, no una grabación rota."""
    try:
        return not ruta.read_text(encoding="utf-8-sig").strip()
    except (OSError, ValueError):
        return False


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
        if not math.isfinite(retardo_s) or not 0 <= retardo_s <= MAX_RETARDO_S:
            raise ErrorModelo(
                f"ERROR: el retardo simulado {retardo_s} no es un número de segundos entre 0 y {MAX_RETARDO_S:g}.\n"
                "WHY: esperar un tiempo negativo, infinito o indefinido no tiene sentido y rompería cada análisis.\n"
                "FIX: usar 0 (sin espera) o unos pocos segundos, por ejemplo 1.5."
            )
        self._casete = casete
        self._retardo_s = retardo_s
        self._dormir = dormir
        self.modelo = casete.modelo or MODELO_SIN_NOMBRE
        self.url_visible = "grabación de la demostración"

    @property
    def sinteticos(self) -> bool:
        return self._casete.sinteticos

    def completar(self, mensajes: Sequence[Mapping], herramientas: Sequence[Mapping] | None = None) -> RespuestaLLM:
        respuesta = self._casete.buscar(clave_del_pedido(mensajes))
        if respuesta is None:
            raise ErrorModelo(
                "ERROR: esta pregunta no está en la grabación de la demostración (o quedó desactualizada).\n"
                "WHY: sin un modelo en marcha solo se reproducen las preguntas grabadas, con los mismos prompts.\n"
                "FIX: elegir una de las preguntas sugeridas; si ya lo es, volver a grabar con --grabar."
            )
        if self._retardo_s:
            self._dormir(self._retardo_s)
        return respuesta
