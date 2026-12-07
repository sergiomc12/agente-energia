"""Servidor HTTP de la interfaz, solo con la biblioteca estándar.

Escucha en 127.0.0.1: maneja datos de un cliente y no debe exponerse a la red. Defensas: solo se sirven tres
archivos estáticos con nombre fijo; el `Host` y el `Origin` deben ser locales (contra DNS rebinding y páginas de
otro origen); las escrituras exigen exactamente `application/json` y un `Content-Length` numérico acotado; las
conexiones que no terminan su petición se cortan por tiempo; hay un tope de conexiones simultáneas; el puerto no se
comparte con otros programas; y todas las respuestas, también las de error de la biblioteca, llevan cabeceras de
seguridad.
"""

import contextlib
import json
import re
import secrets
import socket
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from agente_energia.errores import ErrorDatos
from agente_energia.web.adjuntos import MAX_CSV_BYTES, Adjuntos, reconocer_formato, tope_de_bytes
from agente_energia.web.trabajos import ErrorOcupado, GestorDeTrabajos

HOST_POR_DEFECTO = "127.0.0.1"
PUERTO_POR_DEFECTO = 8765
MAX_CUERPO_BYTES = 8192
MAX_CUERPO_LOCALES = 1024  # un pedido de locales solo lleva un nombre o un id
ID_DE_CONVERSACION = re.compile(r"[0-9a-f]{32}")
CABEZA_ADJUNTO_BYTES = 64 * 1024  # lo que se lee primero para reconocer el formato
MAX_DESCARTE_BYTES = 65536  # lo que se lee y tira antes de rechazar, para que el cliente reciba la respuesta
TIEMPO_DE_ESPERA_S = 15.0
TIEMPO_DE_VACIADO_S = 0.15  # lo que se espera a que llegue la petición de un cliente al que se le dice 503
MAX_CONEXIONES = 32
HOSTS_LOCALES = {"127.0.0.1", "localhost", "[::1]"}
NOMBRES_LOCALES = {"127.0.0.1", "localhost", "::1"}  # como los devuelve urlsplit (sin corchetes)
# Un nombre de dominio con al menos un punto (no «localhost» ni una etiqueta suelta) que no es una IP: solo letras,
# dígitos y guiones.
DOMINIO_VALIDO = re.compile(
    r"(?=.{4,253}$)(?!\d+(\.\d+)*$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+"
)
ESTATICOS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/estilos.css": ("estilos.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/panorama.css": ("panorama.css", "text/css; charset=utf-8"),
    "/panorama.js": ("panorama.js", "text/javascript; charset=utf-8"),
    "/adjuntos.css": ("adjuntos.css", "text/css; charset=utf-8"),
    "/adjuntos.js": ("adjuntos.js", "text/javascript; charset=utf-8"),
    "/locales.css": ("locales.css", "text/css; charset=utf-8"),
    "/locales.js": ("locales.js", "text/javascript; charset=utf-8"),
    "/tema.css": ("tema.css", "text/css; charset=utf-8"),
}
RUTA_ANALISIS = re.compile(r"^/api/analisis/([0-9a-f]{12})$")
LARGO_VALIDO = re.compile(r"\d{1,9}")
CABECERAS_DE_SEGURIDAD = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def _error(que: str, por_que: str, arreglo: str) -> dict:
    return {"error": f"ERROR: {que}\nWHY: {por_que}\nFIX: {arreglo}"}


_CUERPO_503 = json.dumps(
    _error("demasiadas conexiones a la vez.", "el servidor atiende pocas a la vez.", "reintentar en unos segundos.")
).encode("ascii")
RESPUESTA_503 = (
    b"HTTP/1.0 503 Service Unavailable\r\nContent-Type: application/json\r\n"
    + f"Content-Length: {len(_CUERPO_503)}\r\nConnection: close\r\n\r\n".encode("ascii")
    + _CUERPO_503
)


def validar_dominio_publico(dominio: str | None) -> str | None:
    """El dominio permitido en minúsculas, o None si no se pidió. Un valor mal escrito no se corrige: se rechaza."""
    if dominio is None:
        return None
    normal = dominio.strip().lower()
    if not DOMINIO_VALIDO.fullmatch(normal):
        raise ErrorDatos(
            f"ERROR: el dominio público {dominio[:60]!r} no es un nombre de dominio.\n"
            "WHY: ese nombre es el único, además de los locales, que el servidor acepta en Host y Origin.\n"
            "FIX: dar solo el nombre, sin esquema, puerto ni ruta (por ejemplo energia.ejemplo.net)."
        )
    return normal


def _host_y_puerto(autoridad: str) -> tuple[str, str]:
    autoridad = autoridad.strip().lower()
    if autoridad.endswith("]") or ":" not in autoridad:
        return autoridad, ""
    nombre, _, puerto = autoridad.rpartition(":")
    return nombre, puerto


class _Manejador(BaseHTTPRequestHandler):
    server_version = "AgenteEnergia"
    sys_version = ""
    timeout = TIEMPO_DE_ESPERA_S  # una conexión que no termina su petición se corta: no ocupa un hilo para siempre

    def log_message(self, formato, *args):  # el registro por defecto va a stderr y ensucia la demo
        pass

    # --- respuestas ---

    def end_headers(self) -> None:
        """Toda respuesta lleva las cabeceras de seguridad, incluidos los errores que genera la biblioteca."""
        for nombre, valor in CABECERAS_DE_SEGURIDAD.items():
            self.send_header(nombre, valor)
        super().end_headers()

    def _responder(self, estado: int, cuerpo: bytes, tipo: str) -> None:
        self.send_response(estado)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        if self.command != "HEAD":  # HEAD es GET sin cuerpo (RFC 9110)
            self.wfile.write(cuerpo)

    def _json(self, estado: int, datos: object) -> None:
        try:
            cuerpo = json.dumps(datos, ensure_ascii=True, allow_nan=False).encode("ascii")
        except (TypeError, ValueError):
            estado = 500
            cuerpo = json.dumps(
                _error("no se pudo armar la respuesta.", "contenía un valor que no es JSON.", "repetir el análisis.")
            ).encode("ascii")
        self._responder(estado, cuerpo, "application/json; charset=utf-8")

    def _largo_del_cuerpo(self) -> int | None:
        """El Content-Length, o None si no es un número entero corto (no se confía en nada más)."""
        valor = (self.headers.get("Content-Length") or "0").strip()
        return int(valor) if LARGO_VALIDO.fullmatch(valor) else None

    def _descartar_cuerpo(self, ya_leidos: int = 0) -> None:
        """Lee y tira el cuerpo no usado: si se cierra con datos pendientes, Windows aborta la conexión del cliente."""
        largo = max((self._largo_del_cuerpo() or 0) - ya_leidos, 0)
        with contextlib.suppress(OSError):
            self.rfile.read(min(largo, MAX_DESCARTE_BYTES))
        self.close_connection = True

    # --- quién puede preguntar ---

    def _host_valido(self) -> bool:
        crudos = self.headers.get_all("Host", [])
        if len(crudos) != 1 or crudos[0].strip().endswith(":"):  # un solo Host, y sin puerto vacío
            return False
        nombre, puerto = _host_y_puerto(crudos[0])
        if nombre in HOSTS_LOCALES:
            return puerto in ("", str(self.server.server_address[1]))
        # el dominio público llega por el proxy inverso, que habla en el puerto estándar: sin puerto explícito
        return self.server.dominio_publico is not None and nombre == self.server.dominio_publico and puerto == ""

    def _es_navegacion_a_pagina(self) -> bool:
        """Un clic en un enlace desde otra web: GET de nivel superior a una de las tres páginas estáticas. Esa petición
        lleva `Sec-Fetch-Site: cross-site` y ningún `Origin`, y no lee nada de la página que la originó."""
        if self.command not in ("GET", "HEAD") or self.headers.get("Sec-Fetch-Mode") != "navigate":
            return False
        return self._ruta() in ESTATICOS

    def _origen_valido(self) -> bool:
        origen = self.headers.get("Origin")
        if origen is None:
            # `cross-site` sin Origin solo es legítimo al llegar por un enlace a la página; la API sigue cerrada
            return self.headers.get("Sec-Fetch-Site", "same-origin") != "cross-site" or self._es_navegacion_a_pagina()
        try:
            partes = urlsplit(origen)
            puerto = partes.port
        except ValueError:  # `http://[::1`, un puerto fuera de rango...
            return False
        if (
            "@" in partes.netloc or partes.path or partes.query or partes.fragment
        ):  # un Origin es esquema://host[:puerto]
            return False
        nombre = partes.hostname or ""
        if partes.scheme == "http" and nombre in NOMBRES_LOCALES:
            return puerto in (None, self.server.server_address[1])
        return (
            partes.scheme == "https"
            and self.server.dominio_publico is not None
            and nombre == self.server.dominio_publico
            and puerto is None
        )

    def _rechazar_si_no_es_local(self) -> bool:
        if self._host_valido() and self._origen_valido():
            return False
        publico = self.server.dominio_publico
        self._json(
            403,
            _error(
                "el Host o el Origin de la petición no son los permitidos.",
                "el servidor solo atiende desde su propio nombre para que otra página no lea los datos.",
                f"abrir la interfaz desde https://{publico}."
                if publico
                else "abrir la interfaz desde http://127.0.0.1:<puerto>.",
            ),
        )
        return True

    def _ruta(self) -> str | None:
        """La ruta de la petición, o None si la dirección está mal formada (por ejemplo `http://[::1`)."""
        try:
            return urlsplit(self.path).path
        except ValueError:
            return None

    def _ruta_o_400(self) -> str | None:
        ruta = self._ruta()
        if ruta is None:
            self._descartar_cuerpo()
            self._json(400, _error("la dirección está mal formada.", "no se pudo leer la ruta.", "corregir la URL."))
        return ruta

    # --- GET ---

    def do_GET(self):  # noqa: N802
        if self._rechazar_si_no_es_local():
            return
        ruta = self._ruta_o_400()
        if ruta is None:
            return
        if ruta in ESTATICOS:
            return self._servir_estatico(ruta)
        if ruta == "/api/local":
            return self._json(200, self.server.info_local())
        if ruta == "/api/estado":
            return self._json(200, self.server.estado)
        if ruta == "/api/panorama":
            return self._json(200, self.server.panorama())
        if ruta == "/api/adjuntos" and self.server.adjuntos is not None:
            return self._json(200, self.server.adjuntos.estado())
        if ruta == "/api/locales" and self.server.locales is not None:
            return self._json(200, self.server.locales.estado())
        coincide = RUTA_ANALISIS.match(ruta)
        if coincide:
            trabajo = self.server.gestor.consultar(coincide.group(1))
            if trabajo is not None:
                return self._json(200, trabajo)
        self._json(404, _error("no existe esa ruta.", "solo hay la página y la API.", "volver a la página principal."))

    # HEAD es GET sin cuerpo (RFC 9110; `_responder` no lo escribe): lo usan los verificadores de enlaces.
    do_HEAD = do_GET

    def _servir_estatico(self, ruta: str) -> None:
        nombre, tipo = ESTATICOS[ruta]
        archivo = Path(self.server.carpeta_estatica) / nombre
        try:
            cuerpo = archivo.read_bytes()
        except OSError:
            return self._json(
                404, _error("falta un archivo de la interfaz.", f"no se encontró {nombre}.", "reinstalar el paquete.")
            )
        self._responder(200, cuerpo, tipo)

    # --- POST ---

    def do_POST(self):  # noqa: N802
        if not (self._host_valido() and self._origen_valido()):
            self._descartar_cuerpo()
        if self._rechazar_si_no_es_local():
            return
        ruta = self._ruta_o_400()
        if ruta is None:
            return
        if ruta == "/api/adjuntos" and self.server.adjuntos is not None:
            return self._recibir_adjunto()
        if ruta in ("/api/locales", "/api/locales/activar") and self.server.locales is not None:
            return self._cambiar_locales(ruta)
        if ruta != "/api/analisis":
            self._descartar_cuerpo()
            return self._json(
                404, _error("no existe esa ruta.", "solo se puede enviar a /api/analisis.", "corregir la URL.")
            )
        tipo = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if tipo != "application/json":
            self._descartar_cuerpo()
            return self._json(
                415,
                _error(
                    "el contenido debe ser JSON.",
                    "la API solo entiende JSON.",
                    "enviar Content-Type: application/json.",
                ),
            )
        largo = self._largo_del_cuerpo()
        if largo is None:
            self.close_connection = True
            return self._json(
                400,
                _error(
                    "el Content-Length no es un número entero positivo.",
                    "sin saber cuánto leer no se puede atender la petición.",
                    "enviar un Content-Length numérico.",
                ),
            )
        if largo > MAX_CUERPO_BYTES:
            self._descartar_cuerpo()
            return self._json(
                413,
                _error(
                    "el cuerpo es demasiado grande.",
                    f"el tope es {MAX_CUERPO_BYTES} bytes.",
                    "enviar una pregunta corta.",
                ),
            )
        pedido = self._leer_pedido(self.rfile.read(largo))
        if pedido is None:
            return
        pregunta, anterior = pedido
        conversacion = self._conversacion(anterior)
        try:
            id_ = self.server.gestor.iniciar(pregunta, conversacion)
        except ErrorOcupado as error:
            return self._json(429, {"error": str(error)})
        except ValueError as error:
            return self._json(400, {"error": str(error)})
        self._json(202, {"id": id_} if conversacion is None else {"id": id_, "conversacion": conversacion})

    def _cambiar_locales(self, ruta: str) -> None:
        """POST /api/locales {"nombre": "..."} crea un local vacío y lo activa; /api/locales/activar {"id": "..."}."""
        tipo = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        largo = self._largo_del_cuerpo()
        if tipo != "application/json" or largo is None or largo > MAX_CUERPO_LOCALES:
            self._descartar_cuerpo()
            return self._json(
                400,
                _error(
                    "el pedido debe ser un JSON corto.",
                    "solo lleva el nombre o el id de un local.",
                    "usar la lista de locales de la página.",
                ),
            )
        try:
            datos = json.loads(self.rfile.read(largo) or b"{}")
        except (ValueError, RecursionError):
            datos = None
        if not isinstance(datos, dict):
            return self._json(400, _error("el cuerpo no es un objeto JSON.", "no se pudo leer.", "enviar un objeto."))
        try:
            if ruta == "/api/locales":
                nombre = datos.get("nombre")
                return self._json(201, self.server.locales.crear(nombre if isinstance(nombre, str) else None))
            return self._json(200, self.server.locales.activar(str(datos.get("id", ""))))
        except ErrorDatos as error:
            return self._json(409 if ruta == "/api/locales" else 404, {"error": str(error)})

    def _recibir_adjunto(self) -> None:
        """Un archivo crudo (`application/octet-stream`) con su nombre en `X-Nombre-Archivo` (codificado como URL)."""
        tipo = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if tipo != "application/octet-stream":
            self._descartar_cuerpo()
            return self._json(
                415,
                _error(
                    "un adjunto se envía como application/octet-stream.",
                    "el archivo va crudo, sin envoltorio.",
                    "usar el botón «Adjuntar» de la página.",
                ),
            )
        largo = self._largo_del_cuerpo()
        if largo is None or largo == 0 or largo > MAX_CSV_BYTES:
            self._descartar_cuerpo()
            return self._demasiado_grande(largo, MAX_CSV_BYTES)
        # el comienzo dice qué es; el resto (un CSV de cientos de MB) va directo al disco, nunca entero a memoria
        cabeza = self.rfile.read(min(largo, CABEZA_ADJUNTO_BYTES))
        nombre = unquote(self.headers.get("X-Nombre-Archivo") or "", errors="replace")
        try:
            formato = reconocer_formato(cabeza)
        except ErrorDatos as error:
            self._descartar_cuerpo(len(cabeza))
            return self._json(415, {"error": str(error)})
        if largo > tope_de_bytes(formato):
            self._descartar_cuerpo(len(cabeza))
            return self._demasiado_grande(largo, tope_de_bytes(formato))
        try:
            adjunto = self.server.adjuntos.recibir(nombre, cabeza, self.rfile, largo - len(cabeza))
        except ErrorDatos as error:
            self.close_connection = True  # puede quedar parte del cuerpo sin leer
            return self._json(429, {"error": str(error)})
        self._json(202, adjunto)

    def _demasiado_grande(self, largo: int | None, tope: int) -> None:
        self._json(
            413 if largo else 400,
            _error(
                "el adjunto está vacío, sin Content-Length o es demasiado grande.",
                f"el tope es {tope // (1024 * 1024)} MB para este tipo de archivo.",
                "adjuntar un archivo a la vez y más chico.",
            ),
        )

    def _conversacion(self, anterior: object) -> str | None:
        """El identificador de la conversación (None si la interfaz no conversa): uno que no tenga la forma de los
        que reparte el servidor se descarta y empieza una conversación nueva."""
        if not self.server.estado.get("conversacion"):
            return None
        if isinstance(anterior, str) and ID_DE_CONVERSACION.fullmatch(anterior):
            return anterior
        return secrets.token_hex(16)

    def _leer_pedido(self, cuerpo: bytes) -> tuple[str, object] | None:
        try:
            datos = json.loads(cuerpo)
        except (ValueError, RecursionError):  # JSONDecodeError y UnicodeDecodeError son ValueError
            datos = None
        if isinstance(datos, dict) and isinstance(datos.get("pregunta"), str):
            return datos["pregunta"], datos.get("conversacion")
        self._json(
            400,
            _error(
                'el cuerpo debe ser un JSON como {"pregunta": "..."}.',
                "sin una pregunta de texto no hay nada que analizar.",
                "enviar un objeto JSON con la clave «pregunta».",
            ),
        )
        return None

    def _no_permitido(self):
        self._descartar_cuerpo()
        self._json(405, _error("método no permitido.", "la API solo usa GET y POST.", "usar GET o POST."))

    do_PUT = do_DELETE = do_PATCH = _no_permitido


class _Servidor(ThreadingHTTPServer):
    """Un hilo por conexión con tope, y un puerto que ningún otro programa puede compartir."""

    # Windows: sin reutilizar, para que otro socket no pueda quitarnos el puerto. POSIX: SO_REUSEADDR no deja que dos
    # oyentes activos compartan el puerto, solo evita el EADDRINUSE por conexiones en TIME_WAIT tras un reinicio.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def __init__(self, direccion, manejador, max_conexiones: int):
        self._cupos = threading.BoundedSemaphore(max_conexiones)
        super().__init__(direccion, manejador)

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: otro socket con SO_REUSEADDR no puede quitarnos el puerto
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, client_address) -> None:
        if not self._cupos.acquire(blocking=False):
            self._rechazar_por_exceso(request)
            return
        super().process_request(request, client_address)

    def handle_error(self, request, client_address) -> None:
        """Un cliente que se cae a mitad de petición no debe imprimir trazas con rutas locales en la consola."""

    def _rechazar_por_exceso(self, request) -> None:
        """503 y cierre ordenado: se vacía lo que el cliente ya mandó, porque cerrar con datos sin leer hace que
        Windows reinicie la conexión y el cliente pierda la respuesta."""
        with contextlib.suppress(OSError):
            request.settimeout(TIEMPO_DE_VACIADO_S)
            request.sendall(RESPUESTA_503)
            request.shutdown(socket.SHUT_WR)
            request.recv(MAX_DESCARTE_BYTES)
        self.shutdown_request(request)

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._cupos.release()


def crear_servidor(
    gestor: GestorDeTrabajos,
    info_local: Callable[[], dict],
    estado: dict,
    carpeta_estatica: str | Path | None = None,
    host: str = HOST_POR_DEFECTO,
    puerto: int = PUERTO_POR_DEFECTO,
    tiempo_de_espera_s: float = TIEMPO_DE_ESPERA_S,
    max_conexiones: int = MAX_CONEXIONES,
    dominio_publico: str | None = None,
    panorama: Callable[[], dict] | None = None,
    adjuntos: Adjuntos | None = None,
    locales=None,
) -> ThreadingHTTPServer:
    """Crea el servidor sin arrancarlo (`serve_forever` lo arranca). Con `puerto=0` el sistema elige uno libre.

    `dominio_publico` permite UN nombre más, por https y sin puerto, para una demostración detrás de un proxy inverso.
    """
    dominio_publico = validar_dominio_publico(dominio_publico)
    manejador = type("ManejadorLocal", (_Manejador,), {"timeout": tiempo_de_espera_s})
    servidor = _Servidor((host, puerto), manejador, max_conexiones)
    servidor.gestor = gestor
    servidor.info_local = info_local
    servidor.estado = estado
    servidor.panorama = panorama or (lambda: {"estado": "no_disponible"})
    servidor.adjuntos = adjuntos
    servidor.locales = locales  # `Locales` (estado, crear, activar), o None si la sesión tiene un solo local
    servidor.dominio_publico = dominio_publico
    servidor.carpeta_estatica = Path(carpeta_estatica) if carpeta_estatica else Path(__file__).parent / "estatico"
    return servidor
