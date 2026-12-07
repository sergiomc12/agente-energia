"""Archivos que el usuario adjunta en el chat: un plano unifilar (DWG o DXF), recibos (PDF) o mediciones (CSV).

El formato se reconoce por el contenido y nunca por la extensión: un `.pdf` que en realidad es un ejecutable se rechaza.
Un CSV de mediciones puede pesar cientos de MB: se recibe por partes directo al disco, nunca entero en memoria.
Los archivos se procesan de a uno, en orden, en un hilo aparte (leer un recibo ocupa el modelo ~45 s). El archivo se
guarda con un nombre propio (nunca el del usuario) y se borra apenas se procesa: lo que importa queda en memoria.
"""

import contextlib
import itertools
import queue
import re
import secrets
import sys
import threading
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from agente_energia.errores import ErrorDatos

MAX_ADJUNTO_BYTES = 64 * 1024 * 1024  # un DXF de un plano grande pesa ~20 MB; un recibo PDF, unos cientos de KB
MAX_CSV_BYTES = 900 * 1024 * 1024  # seis meses de mediciones de un local cada minuto pesan ~800 MB
MAX_ADJUNTOS = 40
MAX_NOMBRE = 120
MAX_MENSAJE = 300
FORMATOS = ("dwg", "dxf", "pdf", "csv")
SEPARADORES_CSV = (b",", b";", b"\t", b"|")
BLOQUE_BYTES = 1024 * 1024
DWG = re.compile(rb"AC(1\d{3}|\d\.\d{1,2})")  # AC1032 (AutoCAD 2018), AC1015 (2000)... o las versiones antiguas
DXF_ASCII = re.compile(rb"\A\s*(999\s*\r?\n[^\n]*\n\s*)?0\s*\r?\nSECTION\b")
DXF_BINARIO = b"AutoCAD Binary DXF\r\n\x1a\x00"
PDF = b"%PDF-"

Procesar = Callable[..., dict]  # (formato, ruta, nombre) y, con destino, destino=id del local


def _parece_csv(cabeza: bytes) -> bool:
    """Texto plano (sin bytes nulos ni de control) con al menos dos líneas que comparten un separador de columnas."""
    texto = cabeza.removeprefix(b"\xef\xbb\xbf")
    if not texto or b"\x00" in texto:
        return False
    lineas = texto.split(b"\n")
    completas = lineas[:-1] if len(cabeza) >= 2048 else lineas  # la última de una cabeza cortada puede estar a medias
    completas = [linea.rstrip(b"\r") for linea in completas if linea.strip()]
    if len(completas) < 2:  # encabezado y al menos una fila
        return False
    if any(b < 32 and b not in (9, 13) for linea in completas for b in linea):
        return False
    return any(separador in completas[0] and separador in completas[1] for separador in SEPARADORES_CSV)


def reconocer_formato(contenido: bytes) -> str:
    """`dwg`, `dxf`, `pdf` o `csv` según los primeros bytes; cualquier otra cosa es un error que dice qué se acepta."""
    cabeza = contenido[:2048]
    if PDF in cabeza[:1024]:  # la norma permite basura antes de la cabecera, dentro del primer KB
        return "pdf"
    if DWG.match(cabeza):
        return "dwg"
    if cabeza.startswith(DXF_BINARIO) or DXF_ASCII.match(cabeza):
        return "dxf"
    if _parece_csv(cabeza):  # al final: un DXF ASCII también es texto
        return "csv"
    raise ErrorDatos(
        "ERROR: el archivo no es un plano DWG o DXF, un recibo PDF ni un CSV de mediciones.\n"
        "WHY: el formato se reconoce por el contenido, no por el nombre, para no leer algo que no es lo que dice.\n"
        "FIX: adjuntar el plano unifilar (.dwg o .dxf), los recibos de luz en PDF o las mediciones en CSV."
    )


def tope_de_bytes(formato: str) -> int:
    return MAX_CSV_BYTES if formato == "csv" else MAX_ADJUNTO_BYTES


def nombre_visible(nombre: str) -> str:
    """El nombre del archivo para mostrarlo: sin carpetas, sin caracteres de control y corto."""
    base = re.split(r"[\\/]", nombre or "")[-1]
    limpio = "".join(c for c in base if unicodedata.category(c)[0] != "C").strip()
    limpio = " ".join(limpio.split())
    if len(limpio) > MAX_NOMBRE:
        punto = limpio.rfind(".")
        extension = limpio[punto:] if punto > 0 and len(limpio) - punto <= 6 else ""
        limpio = limpio[: MAX_NOMBRE - len(extension) - 1] + "…" + extension
    return limpio or "archivo"


def _mensaje_de_error(error: BaseException) -> str:
    """La primera línea del error, sin el prefijo `ERROR:`: lo justo para mostrarlo en el chat."""
    if isinstance(error, ErrorDatos):
        primera = str(error).splitlines()[0] if str(error) else ""
        return primera.removeprefix("ERROR:").strip()[:MAX_MENSAJE]
    return "no se pudo procesar el archivo por un error interno; ver la consola del servidor."


class Adjuntos:
    """Cola de adjuntos de la sesión: `recibir` la llena, un hilo la procesa con `procesar(formato, ruta, nombre)`."""

    def __init__(
        self,
        carpeta: Path,
        procesar: Procesar,
        max_adjuntos: int = MAX_ADJUNTOS,
        destino: Callable[[], tuple[str, str]] | None = None,
    ):
        """Con `destino` (que da el id y el nombre del local activo) cada adjunto se ata al local activo al subirlo
        y se procesa con `procesar(formato, ruta, nombre, destino=id)`, aunque después se elija otro local."""
        self._carpeta = Path(carpeta)
        self._procesar = procesar
        self._destino = destino
        self._max = max_adjuntos
        self._cerrojo = threading.Lock()
        self._lista: list[dict] = []
        self._version = 0
        self._contador = itertools.count(1)
        self._cola: queue.Queue = queue.Queue()
        threading.Thread(target=self._trabajar, daemon=True, name="adjuntos").start()

    def recibir(self, nombre: str, contenido: bytes, resto: BinaryIO | None = None, largo_resto: int = 0) -> dict:
        """`contenido` trae al menos el comienzo del archivo; si es largo, `resto` da los `largo_resto` bytes que
        faltan y se copian al disco por bloques."""
        formato = reconocer_formato(contenido)
        if len(contenido) + largo_resto > tope_de_bytes(formato):
            raise ErrorDatos(
                f"ERROR: el archivo supera el tope de {tope_de_bytes(formato) // (1024 * 1024)} MB para un {formato}.\n"
                "WHY: el tope evita llenar el disco y la memoria del servidor.\n"
                "FIX: adjuntar un archivo más chico (por ejemplo, menos meses de mediciones)."
            )
        with self._cerrojo:
            if len(self._lista) >= self._max:
                raise ErrorDatos(
                    f"ERROR: ya se adjuntaron {self._max} archivos en esta sesión.\n"
                    "WHY: el tope evita llenar el disco y la memoria del servidor.\n"
                    "FIX: reiniciar la interfaz para empezar de nuevo."
                )
            id_ = f"{next(self._contador):03d}{secrets.token_hex(4)}"
            id_local, nombre_local = self._destino() if self._destino is not None else (None, None)
        self._carpeta.mkdir(parents=True, exist_ok=True)
        ruta = self._carpeta / f"{id_}.{formato}"
        self._guardar(ruta, contenido, resto, largo_resto)
        adjunto = {"id": id_, "nombre": nombre_visible(nombre), "formato": formato, "estado": "en_cola"}
        if nombre_local is not None:
            adjunto["local"] = nombre_local
        with self._cerrojo:
            self._lista.append(adjunto)
        self._cola.put((adjunto, ruta, id_local))
        return dict(adjunto)

    @staticmethod
    def _guardar(ruta: Path, contenido: bytes, resto: BinaryIO | None, largo_resto: int) -> None:
        """Escribe el archivo; si la subida se corta a medias no queda nada en disco."""
        try:
            with ruta.open("wb") as destino:
                destino.write(contenido)
                faltan = largo_resto
                while resto is not None and faltan > 0:
                    bloque = resto.read(min(BLOQUE_BYTES, faltan))
                    if not bloque:
                        raise ErrorDatos(
                            "ERROR: la subida se cortó antes de terminar.\n"
                            "WHY: llegaron menos bytes de los anunciados.\n"
                            "FIX: volver a adjuntar el archivo."
                        )
                    destino.write(bloque)
                    faltan -= len(bloque)
        except BaseException:
            with contextlib.suppress(OSError):
                ruta.unlink()
            raise

    def estado(self) -> dict:
        with self._cerrojo:
            return {"version": self._version, "adjuntos": [dict(a) for a in self._lista]}

    def _actualizar(self, adjunto: dict, **cambios) -> None:
        with self._cerrojo:
            adjunto.update(cambios)
            if cambios.get("estado") == "listo":
                self._version += 1

    def _trabajar(self) -> None:
        while True:
            adjunto, ruta, id_local = self._cola.get()
            self._actualizar(adjunto, estado="leyendo")
            try:
                if id_local is None:
                    resumen = self._procesar(adjunto["formato"], ruta, adjunto["nombre"])
                else:
                    resumen = self._procesar(adjunto["formato"], ruta, adjunto["nombre"], destino=id_local)
            except Exception as error:  # un archivo malo no puede detener la cola de los demás
                if not isinstance(error, ErrorDatos):
                    print(f"ERROR: adjunto {adjunto['id']}: {type(error).__name__}: {error}", file=sys.stderr)
                cambios = {"estado": "error", "mensaje": _mensaje_de_error(error)}
            else:
                cambios = {"estado": "listo", "resumen": resumen}
            with contextlib.suppress(OSError):  # se borra antes de avisar que terminó
                ruta.unlink()
            self._actualizar(adjunto, **cambios)
