"""Carga de recibos para el modo sin mediciones: de un JSON ya estructurado, de un PDF o de una carpeta de PDF.

Un PDF lo transcribe el modelo de lenguaje y el código lo comprueba (aritmética y citas contra el texto): ver
`recibos.extraccion`. Un JSON ya estructurado solo puede comprobarse aritméticamente, y la lectura queda marcada como
«citas no comprobadas». Un PDF que no se pueda leer no tumba el lote: se avisa cuál y se sigue con los demás.
"""

import json
import os
from pathlib import Path

from pydantic import ValidationError

from agente_energia.errores import ErrorDatos
from agente_energia.recibos.esquema import Recibo
from agente_energia.recibos.extraccion import LlamarModelo, extraer_lote
from agente_energia.recibos.leido import ReciboLeido
from agente_energia.unifilar.texto import nombre_seguro

MAX_PDF = 60  # un local tiene unos pocos recibos al año; más es una carpeta equivocada
MAX_BYTES_JSON = 20 * 1024 * 1024
MAX_CHARS_ERROR = 200


def _error(error: str, why: str, fix: str) -> ErrorDatos:
    return ErrorDatos(f"ERROR: {error}\nWHY: {why}\nFIX: {fix}")


def llamar_modelo_de(cliente) -> LlamarModelo:
    """Adapta un cliente del modelo (`completar`) a la función `prompt -> texto` que usa la extracción."""

    def llamar(prompt: str) -> str:
        respuesta = cliente.completar([{"role": "user", "content": prompt}])
        if respuesta.truncado:
            raise _error(
                "la respuesta del modelo se cortó por el límite de tokens.",
                "un JSON cortado a la mitad no es un recibo válido y habría cifras perdidas.",
                "subir el límite de tokens del cliente (por ejemplo max_tokens=8000) y repetir.",
            )
        return respuesta.texto

    return llamar


def _leer_json(ruta: Path) -> tuple[ReciboLeido, ...]:
    if ruta.stat().st_size > MAX_BYTES_JSON:
        raise _error(
            f"{ruta.name} pesa más de {MAX_BYTES_JSON // (1024 * 1024)} MB.",
            "un archivo de recibos estructurados pesa unos pocos KB.",
            "revisar que sea el archivo correcto.",
        )
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except OSError:
        raise _error(
            f"no se pudo leer {ruta.name}.", "sin el archivo no hay recibos.", "revisar la ruta y los permisos."
        ) from None
    except (ValueError, RecursionError):  # un JSON anidado un millón de veces desborda la pila
        raise _error(
            f"{ruta.name} no es un JSON válido.",
            "no se puede leer un archivo de recibos mal formado.",
            "usar un JSON con una lista de recibos (o un objeto con la clave «recibos»).",
        ) from None
    lista = datos.get("recibos") if isinstance(datos, dict) else datos
    if not isinstance(lista, list) or not lista or not all(isinstance(d, dict) for d in lista):
        raise _error(
            f"{ruta.name} no trae una lista de recibos.",
            "el análisis necesita al menos un recibo con su periodo.",
            "usar una lista de objetos con el esquema del recibo (periodo, facturas, energía...).",
        )
    return tuple(_validar(i, d, ruta.name) for i, d in enumerate(lista, start=1))


def _validar(numero: int, datos: dict, archivo: str) -> ReciboLeido:
    try:
        recibo = Recibo.model_validate(datos)
    except ValidationError as exc:
        primero = exc.errors()[0]
        donde = ".".join(str(p) for p in primero["loc"]) or "(recibo)"
        raise _error(
            f"el recibo {numero} de {archivo} no cumple el esquema ({donde}: {str(primero['msg'])[:MAX_CHARS_ERROR]}).",
            "una cifra mal escrita daría un análisis equivocado.",
            "corregir ese recibo: números planos, unidades que figuran en el recibo y null si el dato no está.",
        ) from None
    return ReciboLeido.desde_recibo(recibo, archivo)


def _rutas_de_pdf(ruta: Path) -> list[Path]:
    if ruta.is_dir():
        pdfs = sorted(p for p in ruta.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
        if not pdfs:
            raise _error(
                f"la carpeta {ruta.name} no tiene archivos PDF.",
                "no hay recibos que leer.",
                "poner los PDF de los recibos en la carpeta, o pasar un JSON ya estructurado.",
            )
        if len(pdfs) > MAX_PDF:
            raise _error(
                f"la carpeta {ruta.name} tiene {len(pdfs)} PDF (el máximo es {MAX_PDF}).",
                "no parece una carpeta de recibos de un solo local.",
                "dejar solo los recibos del local que se quiere analizar.",
            )
        return pdfs
    return [ruta]


def _leer_pdf(rutas: list[Path], llamar_modelo: LlamarModelo | None) -> tuple[tuple[ReciboLeido, ...], tuple[str, ...]]:
    if llamar_modelo is None:
        raise _error(
            "para leer un PDF hace falta el modelo de lenguaje.",
            "el modelo transcribe el recibo y el código lo comprueba; sin él no hay lectura.",
            "arrancar el modelo (AGENTE_LLM_URL) o pasar los recibos ya estructurados en un JSON.",
        )
    lecturas, avisos = [], []
    for resultado in extraer_lote(rutas, llamar_modelo):
        nombre = nombre_seguro(Path(resultado.ruta).name)
        if resultado.resultado is None:
            motivo = (resultado.error or "no se pudo leer").splitlines()[0].removeprefix("ERROR: ")
            motivo = motivo.replace(Path(resultado.ruta).name, "el archivo")  # el nombre ya va delante, saneado
            avisos.append(f"{nombre}: no se pudo leer y quedó fuera ({nombre_seguro(motivo, MAX_CHARS_ERROR)})")
        else:
            lecturas.append(ReciboLeido.desde_resultado(resultado.resultado, Path(resultado.ruta).name))
    return tuple(lecturas), tuple(avisos)


def cargar_recibos(
    ruta: str | os.PathLike, llamar_modelo: LlamarModelo | None = None
) -> tuple[tuple[ReciboLeido, ...], tuple[str, ...]]:
    """Las lecturas de los recibos de `ruta` (un .json, un .pdf o una carpeta de PDF) y los avisos de lo que falló.

    Con PDF hace falta `llamar_modelo`. Si ningún recibo se pudo leer es un error: no hay de dónde partir.
    """
    ruta = Path(ruta)
    if not ruta.exists():
        raise _error(
            f"no existe {ruta}.",
            "sin la ruta no hay recibos que leer.",
            "revisar la ruta (¿nombre con espacios sin comillas?).",
        )
    if ruta.is_file() and ruta.suffix.lower() == ".json":
        return _leer_json(ruta), ()
    lecturas, avisos = _leer_pdf(_rutas_de_pdf(ruta), llamar_modelo)
    if not lecturas:
        raise _error(
            "ningún recibo se pudo leer: " + "; ".join(avisos),
            "sin al menos un recibo el análisis no tiene de dónde partir.",
            "revisar los PDF (un escaneo sin texto necesita OCR) o pasar los recibos ya estructurados en un JSON.",
        )
    return lecturas, avisos


def guardar_recibos_json(lecturas: tuple[ReciboLeido, ...] | list[ReciboLeido], ruta: str | os.PathLike) -> Path:
    """Guarda los recibos leídos en un JSON que `cargar_recibos` vuelve a leer: sirve para revisarlos a mano y para
    no repetir la lectura con el modelo en cada arranque."""
    if any(lectura.cifras_no_citadas or lectura.textos_no_citados for lectura in lecturas):
        raise _error(
            "hay recibos con cifras o unidades que el texto del PDF no respalda.",
            "al volver a cargarlos perderían esa marca y pasarían por validados.",
            "corregir esos recibos contra su PDF antes de guardarlos.",
        )
    destino = Path(ruta)
    datos = [lectura.recibo.model_dump(mode="json") for lectura in lecturas]
    destino.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
    return destino
