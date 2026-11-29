"""Clientes del modelo de lenguaje.

`ClienteOpenAI` habla el protocolo /chat/completions con herramientas, que entienden el modelo local
(`transformers serve`, vLLM, Ollama) y muchos proveedores; sin dependencias fuera de la biblioteca estándar.
`ClienteGuionado` reproduce respuestas fijas: sirve para probar el bucle del agente sin modelo.

Los datos del local viajan en cada petición, así que el cliente es restrictivo: solo http o https, nunca sigue
redirecciones (el destino recibiría la clave de API), ignora los proxies del sistema cuando el modelo es local,
limita lo que lee y no muestra credenciales en ningún mensaje.
"""

import http.client
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Protocol
from urllib.parse import urlsplit

from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
from agente_energia.errores import ErrorDatos

URL_LOCAL = "http://127.0.0.1:8000/v1"
MODELO_LOCAL = "Qwen/Qwen3.5-9B"
MAX_TOKENS_POR_DEFECTO = 1500
TIMEOUT_POR_DEFECTO_S = 300.0
MAX_BYTES_RESPUESTA = 4_000_000
MAX_CHARS_ERROR_SERVIDOR = 300
HOSTS_LOCALES = {"127.0.0.1", "localhost", "::1"}
_FORMAS_DE_BEARER = re.compile(r"Bearer\s+\S+", re.IGNORECASE)


class ErrorModelo(ErrorDatos):
    """El modelo de lenguaje no respondió o respondió algo inutilizable."""


class ClienteLLM(Protocol):
    def completar(self, mensajes: Sequence[Mapping], herramientas: Sequence[Mapping] | None = None) -> RespuestaLLM: ...


class _SinRedirecciones(urllib.request.HTTPRedirectHandler):
    """Una redirección enviaría el cuerpo (datos del local) y la clave de API a otro destino: se rechaza."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ClienteOpenAI:
    """Cliente de chat con herramientas para cualquier servidor compatible con OpenAI."""

    def __init__(
        self,
        url_base: str,
        modelo: str,
        api_key: str | None = None,
        temperatura: float = 0.0,
        max_tokens: int = MAX_TOKENS_POR_DEFECTO,
        timeout_s: float = TIMEOUT_POR_DEFECTO_S,
        max_bytes_respuesta: int = MAX_BYTES_RESPUESTA,
    ):
        partes = urlsplit(url_base.strip())
        if partes.scheme not in ("http", "https") or not partes.hostname:
            raise ErrorModelo(
                f"ERROR: la URL del modelo {url_base[:60]!r} no es una URL http o https con servidor.\n"
                "WHY: otros esquemas (file://, ftp://) leerían archivos locales o hablarían un protocolo distinto.\n"
                "FIX: usar una URL como http://127.0.0.1:8000/v1 (variable AGENTE_LLM_URL)."
            )
        self.url_base = url_base.strip().rstrip("/")
        self._host = partes.hostname
        self.url_visible = f"{partes.scheme}://{partes.hostname}" + (f":{partes.port}" if partes.port else "")
        self.modelo = modelo
        self._api_key = api_key
        self.temperatura = temperatura
        self.max_tokens = max_tokens
        self.timeout_s = timeout_s
        self._max_bytes = max_bytes_respuesta
        self._opener = _abridor(self._host in HOSTS_LOCALES)

    @property
    def es_local(self) -> bool:
        """Si el modelo corre en esta máquina: de lo contrario, los datos del local salen hacia ese servidor."""
        return self._host in HOSTS_LOCALES

    def __repr__(self) -> str:
        return f"ClienteOpenAI(url={self.url_visible!r}, modelo={self.modelo!r})"

    @classmethod
    def desde_entorno(cls, prefijo: str = "AGENTE_LLM", **kwargs) -> "ClienteOpenAI":
        """Lee {prefijo}_URL, {prefijo}_MODELO y {prefijo}_API_KEY; lo que falte se hereda de AGENTE_LLM_*.

        Con `prefijo="AGENTE_REVISOR"` el revisor puede usar otro modelo; por defecto, el modelo local.
        """
        entorno = os.environ

        def leer(sufijo: str, defecto: str | None) -> str | None:
            return entorno.get(f"{prefijo}_{sufijo}") or entorno.get(f"AGENTE_LLM_{sufijo}") or defecto

        return cls(leer("URL", URL_LOCAL), leer("MODELO", MODELO_LOCAL), leer("API_KEY", None), **kwargs)

    def completar(self, mensajes: Sequence[Mapping], herramientas: Sequence[Mapping] | None = None) -> RespuestaLLM:
        cuerpo: dict = {
            "model": self.modelo,
            "messages": list(mensajes),
            "temperature": self.temperatura,
            "max_tokens": self.max_tokens,
        }
        if herramientas:
            cuerpo["tools"] = list(herramientas)
        inicio = time.monotonic()
        datos = self._enviar(cuerpo)
        return _leer_respuesta(datos, time.monotonic() - inicio)

    def _enviar(self, cuerpo: dict) -> object:
        encabezados = {"Content-Type": "application/json"}
        if self._api_key:
            encabezados["Authorization"] = f"Bearer {self._api_key}"
        pedido = urllib.request.Request(  # noqa: S310 (el esquema se validó al crear el cliente)
            f"{self.url_base}/chat/completions",
            data=json.dumps(cuerpo).encode("utf-8"),
            headers=encabezados,
            method="POST",
        )
        try:
            with self._opener.open(pedido, timeout=self.timeout_s) as respuesta:
                crudo = respuesta.read(self._max_bytes + 1)
        except urllib.error.HTTPError as error:
            raise _error_http(error, self.url_visible, self._api_key) from None
        except TimeoutError:
            raise _error_de_tiempo(self.timeout_s) from None
        except urllib.error.URLError as error:
            if isinstance(error.reason, (TimeoutError, socket.timeout)):
                raise _error_de_tiempo(self.timeout_s) from None
            raise _error_de_conexion(self.url_visible) from None
        except (OSError, http.client.HTTPException):
            raise _error_de_lectura(self.url_visible) from None
        if len(crudo) > self._max_bytes:
            raise ErrorModelo(
                f"ERROR: la respuesta del modelo supera {self._max_bytes} bytes.\n"
                "WHY: una respuesta tan grande no es un informe: el servidor repite texto o no es el esperado.\n"
                "FIX: revisar el servidor del modelo y bajar max_tokens."
            )
        try:
            return json.loads(crudo)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ErrorModelo(
                f"ERROR: {self.url_visible} respondió algo que no es JSON.\n"
                "WHY: no es un servidor compatible con /chat/completions, o el modelo aún está arrancando.\n"
                "FIX: comprobar la URL (debe terminar en /v1) y que el servidor del modelo esté listo."
            ) from None


def _abridor(es_local: bool) -> urllib.request.OpenerDirector:
    """Sin redirecciones y, con un modelo local, sin proxies: el proxy del sistema vería datos del local."""
    manejadores: list = [_SinRedirecciones()]
    if es_local:
        manejadores.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*manejadores)


def _enmascarar(texto: str, clave: str | None) -> str:
    texto = _FORMAS_DE_BEARER.sub("Bearer ***", texto)
    return texto.replace(clave, "***") if clave else texto


def _error_http(error: urllib.error.HTTPError, url: str, clave: str | None) -> ErrorModelo:
    try:
        detalle = error.read(MAX_CHARS_ERROR_SERVIDOR * 4).decode("utf-8", "replace")
    except OSError:
        detalle = ""
    detalle = _enmascarar(detalle, clave)[:MAX_CHARS_ERROR_SERVIDOR]
    return ErrorModelo(
        f"ERROR: el servidor del modelo ({url}) respondió HTTP {error.code}: {detalle}\n"
        "WHY: la petición fue rechazada, por clave inválida, modelo inexistente, redirección o formato incorrecto.\n"
        "FIX: revisar AGENTE_LLM_URL, AGENTE_LLM_MODELO y AGENTE_LLM_API_KEY, y que el servidor admita herramientas."
    )


def _error_de_tiempo(segundos: float) -> ErrorModelo:
    return ErrorModelo(
        f"ERROR: el modelo no respondió en {segundos:g} s (tiempo de espera agotado).\n"
        "WHY: el servidor está saturado, cargando el modelo o la consulta es demasiado larga.\n"
        "FIX: esperar a que el modelo termine de cargar, acortar la pregunta o subir timeout_s."
    )


def _error_de_conexion(url: str) -> ErrorModelo:
    return ErrorModelo(
        f"ERROR: no se pudo conectar con el servidor del modelo en {url}.\n"
        "WHY: el servidor no está encendido o la URL es incorrecta.\n"
        f"FIX: iniciar el servidor (p. ej. `transformers serve {MODELO_LOCAL} --port 8000 --reasoning off`) "
        "o definir AGENTE_LLM_URL."
    )


def _error_de_lectura(url: str) -> ErrorModelo:
    return ErrorModelo(
        f"ERROR: la conexión con el modelo en {url} se interrumpió mientras llegaba la respuesta.\n"
        "WHY: el servidor se reinició, se quedó sin memoria o cortó la conexión.\n"
        "FIX: revisar el servidor del modelo y repetir la consulta."
    )


def _forma_inesperada() -> ErrorModelo:
    return ErrorModelo(
        "ERROR: la respuesta del modelo no tiene la forma de /chat/completions.\n"
        "WHY: el servidor devolvió un formato inesperado, así que no se puede leer el texto ni las llamadas.\n"
        "FIX: comprobar que el servidor sea compatible con /chat/completions con herramientas."
    )


def _entero(valor: object) -> int:
    return valor if isinstance(valor, int) and not isinstance(valor, bool) and 0 <= valor < 10**12 else 0


def _texto_del_contenido(contenido: object) -> str:
    if isinstance(contenido, str):
        return contenido
    if isinstance(contenido, list):  # algunos servidores devuelven partes: [{"type": "text", "text": "..."}]
        return "".join(
            p.get("text", "") for p in contenido if isinstance(p, Mapping) and isinstance(p.get("text"), str)
        )
    return ""


def _leer_respuesta(datos: object, segundos: float) -> RespuestaLLM:
    try:
        eleccion = datos["choices"][0]  # type: ignore[index]
        mensaje = eleccion["message"]
        if not isinstance(mensaje, Mapping):
            raise TypeError("message no es un objeto")
        brutas = mensaje.get("tool_calls") or []
        if not isinstance(brutas, list):
            raise TypeError("tool_calls no es una lista")
        llamadas = tuple(_leer_llamada(b) for b in brutas if isinstance(b, Mapping))
        uso = datos.get("usage") if isinstance(datos.get("usage"), Mapping) else {}  # type: ignore[union-attr]
    except (KeyError, IndexError, TypeError, AttributeError):
        raise _forma_inesperada() from None
    return RespuestaLLM(
        texto=_texto_del_contenido(mensaje.get("content")),
        llamadas=llamadas,
        tokens_entrada=_entero(uso.get("prompt_tokens")),
        tokens_salida=_entero(uso.get("completion_tokens")),
        segundos=segundos,
        truncado=eleccion.get("finish_reason") == "length" if isinstance(eleccion, Mapping) else False,
    )


def _leer_llamada(bruta: Mapping) -> LlamadaHerramienta:
    funcion = bruta.get("function") if isinstance(bruta.get("function"), Mapping) else {}
    identificador = bruta.get("id") if isinstance(bruta.get("id"), str) and bruta.get("id") else None
    identificador = identificador or f"llamada_{uuid.uuid4().hex[:12]}"
    nombre = funcion.get("name") if isinstance(funcion.get("name"), str) else ""
    argumentos = funcion.get("arguments")
    if isinstance(argumentos, Mapping):
        return LlamadaHerramienta(identificador, nombre, dict(argumentos))
    texto = argumentos if isinstance(argumentos, str) else ""
    if not texto.strip():
        return LlamadaHerramienta(identificador, nombre, {})
    try:
        valor = json.loads(texto)
    except (json.JSONDecodeError, RecursionError):
        return LlamadaHerramienta(identificador, nombre, None, texto)
    if not isinstance(valor, dict):
        return LlamadaHerramienta(identificador, nombre, None, texto)
    return LlamadaHerramienta(identificador, nombre, valor)


class ClienteGuionado:
    """Responde con lo que se le programó, en orden. Registra cada pedido en `pedidos`."""

    def __init__(
        self, respuestas: Sequence[RespuestaLLM | Callable[[Sequence[Mapping], Sequence | None], RespuestaLLM]]
    ):
        self._pendientes = list(respuestas)
        self.pedidos: list[tuple[list[Mapping], Sequence[Mapping] | None]] = []

    def completar(self, mensajes: Sequence[Mapping], herramientas: Sequence[Mapping] | None = None) -> RespuestaLLM:
        self.pedidos.append((list(mensajes), herramientas))
        if not self._pendientes:
            raise ErrorModelo(
                "ERROR: el cliente guionado se quedó sin respuestas programadas.\n"
                "WHY: el agente pidió más rondas al modelo de las que la prueba preparó.\n"
                "FIX: añadir respuestas al guion o reducir el trabajo que se le pide al agente."
            )
        siguiente = self._pendientes.pop(0)
        if callable(siguiente):
            return siguiente(list(mensajes), herramientas)
        return siguiente
