"""Lectura del texto de un recibo en PDF (con `pypdfium2`, extra opcional `recibos`).

Solo se lee el texto que el PDF ya trae. Un PDF escaneado (imágenes sin texto) NO se descifra aquí: hace falta OCR
o un modelo de visión, fuera del alcance de este módulo, y se falla con un error accionable en lugar de devolver
texto vacío o inventado.
"""

import re
import warnings
from pathlib import Path

from agente_energia.errores import ErrorDatos

CABECERA_PDF = b"%PDF-"
VENTANA_CABECERA = 1024  # la especificación admite algo de basura antes de la cabecera, no más de este tramo
MAX_BYTES = 50 * 1024 * 1024
MAX_PAGINAS = 200  # un recibo tiene pocas páginas; más de esto no es un recibo (o es un archivo hostil)
MIN_CARACTERES_UTILES = 10  # letras o dígitos para dar por «con texto» una página


def _error(error: str, why: str, fix: str) -> ErrorDatos:
    return ErrorDatos(f"ERROR: {error}\nWHY: {why}\nFIX: {fix}")


def _leer_bytes(ruta: Path) -> bytes:
    try:
        return _leer_bytes_validados(ruta)
    except OSError as exc:  # sin permiso, archivo bloqueado, ruta ilegal...
        raise _error(
            f"no se pudo leer {ruta.name} ({exc}).",
            "sin acceso al archivo no hay recibo que leer.",
            "revisar los permisos, que otro programa no lo tenga bloqueado y que la ruta sea válida.",
        ) from exc


def _leer_bytes_validados(ruta: Path) -> bytes:
    if not ruta.exists():
        raise _error(
            f"no existe el archivo {ruta}.",
            "sin el archivo no hay recibo que leer.",
            "revisar la ruta (¿carpeta de datos correcta, nombre con espacios sin comillas?).",
        )
    if not ruta.is_file():
        raise _error(f"{ruta} no es un archivo.", "se esperaba un PDF.", "pasar la ruta del PDF, no la de una carpeta.")
    if ruta.stat().st_size > MAX_BYTES:
        raise _error(
            f"{ruta.name} pesa más de {MAX_BYTES // (1024 * 1024)} MB.",
            "un recibo normal pesa unos pocos cientos de KB; un archivo así de grande no es un recibo.",
            "revisar el archivo o dividirlo antes de leerlo.",
        )
    return ruta.read_bytes()


def _validar_formato(datos: bytes, ruta: Path) -> None:
    """El formato se decide por los bytes, no por la extensión: un recibo puede llamarse `.dat` o un PNG `.pdf`."""
    if not datos:
        raise _error(
            f"{ruta.name} está vacío.",
            "no hay nada que leer; una descarga interrumpida deja archivos así.",
            "volver a descargar o exportar el recibo.",
        )
    if CABECERA_PDF not in datos[:VENTANA_CABECERA]:
        raise _error(
            f"{ruta.name} no empieza con la cabecera %PDF.",
            "el contenido no es un PDF aunque lleve esa extensión (¿imagen, HTML de error, archivo comprimido?).",
            "abrir el archivo, comprobar qué es y exportarlo de nuevo como PDF.",
        )


def _importar_pdfium():
    try:
        import pypdfium2
    except ImportError as exc:
        raise _error(
            "falta la dependencia pypdfium2 para leer PDF.",
            "sin ella no se puede extraer el texto del recibo.",
            "instalar el extra del proyecto: pip install 'agente-energia[recibos]' (o pip install pypdfium2).",
        ) from exc
    return pypdfium2


def _textos_de_paginas(datos: bytes, nombre: str) -> list[str]:
    pdfium = _importar_pdfium()
    try:
        documento = pdfium.PdfDocument(datos)
    except pdfium.PdfiumError as exc:
        raise _error(
            f"no se pudo abrir {nombre} como PDF ({exc}).",
            "el archivo está dañado, truncado o protegido con contraseña.",
            "abrirlo con un visor de PDF; si pide contraseña, quitarla; si está dañado, volver a exportarlo.",
        ) from exc
    try:
        if len(documento) > MAX_PAGINAS:
            raise _error(
                f"{nombre} tiene {len(documento)} páginas (el máximo admitido es {MAX_PAGINAS}).",
                "un recibo tiene pocas páginas; leer un documento enorme es lento y casi seguro no es un recibo.",
                "revisar que sea el archivo correcto o extraer antes las páginas del recibo.",
            )
        return [documento[i].get_textpage().get_text_range().replace("\r\n", "\n") for i in range(len(documento))]
    except pdfium.PdfiumError as exc:  # p. ej. el árbol de páginas apunta a una página que no existe
        raise _error(
            f"no se pudo leer una página de {nombre} ({exc}).",
            "la estructura del PDF está dañada: lo que se lee puede estar incompleto.",
            "abrirlo con un visor de PDF y volver a exportarlo, o pedir el original.",
        ) from exc
    finally:
        documento.close()


def _tiene_texto(texto: str) -> bool:
    return len(re.findall(r"[^\W_]", texto)) >= MIN_CARACTERES_UTILES


def leer_texto_pdf(ruta: str | Path) -> str:
    """Texto de un recibo en PDF (páginas unidas por saltos de línea). Falla con `ErrorDatos` si no hay texto que leer.

    Casos que fallan, todos con un mensaje accionable: archivo inexistente, vacío, que no es PDF (se mira la
    cabecera de los bytes, no la extensión), dañado o con contraseña, y PDF sin texto extraíble (escaneado). Si solo
    algunas páginas carecen de texto se emite un `UserWarning` con sus números, porque su contenido no se leyó.
    """
    ruta = Path(ruta)
    datos = _leer_bytes(ruta)
    _validar_formato(datos, ruta)
    paginas = _textos_de_paginas(datos, ruta.name)
    vacias = [i for i, texto in enumerate(paginas, start=1) if not _tiene_texto(texto)]
    if len(vacias) == len(paginas):
        raise _error(
            f"{ruta.name} no tiene texto extraíble (parece un escaneo o una imagen).",
            "leerlo exigiría reconocer el texto de la imagen; adivinarlo daría cifras inventadas.",
            "pasar el PDF por OCR o por un modelo de visión (fuera del alcance de este módulo) y volver a intentar "
            "con la versión con texto, o pedir a la distribuidora el PDF original.",
        )
    if vacias:
        listadas = ", ".join(f"página {i}" for i in vacias)
        warnings.warn(
            f"{ruta.name}: sin texto extraíble en {listadas}; su contenido no se leyó (¿escaneo?).",
            UserWarning,
            stacklevel=2,
        )
    return "\n".join(paginas)
