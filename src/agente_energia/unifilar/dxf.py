"""Lectura de los textos de un archivo DXF: modelo, láminas de papel y bloques.

Un plano es un archivo ajeno y puede venir roto o ser enorme. Se limita el tamaño del archivo ANTES de abrirlo (la
biblioteca carga el dibujo entero en memoria, unas 20 veces su tamaño), la cantidad de textos y el largo de cada uno
(un texto con formato MTEXT se interpreta en tiempo cuadrático), y cualquier fallo del lector se convierte en un error
accionable en lugar de un volcado de pila. `ezdxf` es una dependencia opcional (extra «unifilar»): sin ella el resto del
paquete sigue funcionando.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from agente_energia.errores import ErrorDatos
from agente_energia.unifilar.texto import TextoPlano, limpiar_valor

MAX_BYTES_DXF = 60 * 1024 * 1024  # el plano de ejemplo pesa 20 MB; 60 MB ya piden más de 1 GB de memoria
MAX_TEXTOS = 100_000  # el plano de ejemplo trae ~7 000
MAX_LARGO_TEXTO = 2000  # un rótulo o una nota tienen cientos de caracteres; más es un volcado o un ataque
MAX_BLOQUES_EXPANDIDOS = 5000
ESPACIO_DEL_MODELO = "modelo"
_FIRMAS = (b"SECTION", b"AutoCAD Binary DXF")
_BYTES_DE_FIRMA = 4096


@dataclass(frozen=True)
class LecturaDxf:
    textos: tuple[TextoPlano, ...]
    omitidos_por_largo: int = 0  # textos de más de MAX_LARGO_TEXTO caracteres que no se leyeron


def _exigir_archivo(ruta: Path) -> None:
    if not ruta.is_file():
        raise ErrorDatos(
            f"ERROR: no existe el plano {ruta.name!r}.\n"
            "WHY: sin el archivo no hay nada que leer, y no se inventa la topología del local.\n"
            "FIX: pasar la ruta completa de un plano .dxf (un DWG se convierte antes con dwg2dxf)."
        )
    tamano = ruta.stat().st_size
    if tamano > MAX_BYTES_DXF:
        raise ErrorDatos(
            f"ERROR: el plano {ruta.name!r} es demasiado grande ({tamano / 1e6:.0f} MB; el máximo es "
            f"{MAX_BYTES_DXF / 1e6:.0f} MB).\n"
            "WHY: un archivo ajeno de ese tamaño agota la memoria del equipo antes de poder revisarlo.\n"
            "FIX: exportar solo las láminas del unifilar a un DXF más chico."
        )
    with ruta.open("rb") as archivo:
        cabecera = archivo.read(_BYTES_DE_FIRMA)
    if not any(firma in cabecera for firma in _FIRMAS):
        raise ErrorDatos(
            f"ERROR: {ruta.name!r} no parece un archivo DXF.\n"
            "WHY: no trae la estructura de secciones de un DXF, y leerlo igual daría textos sin sentido.\n"
            "FIX: exportar el plano como DXF desde el programa de dibujo (o convertir el DWG con dwg2dxf)."
        )


def _importar_recover():
    try:
        from ezdxf import recover
    except ImportError as error:
        raise ErrorDatos(
            "ERROR: falta la biblioteca ezdxf para leer planos DXF.\n"
            "WHY: es una dependencia opcional del lector de unifilares.\n"
            'FIX: instalar con pip install "agente-energia[unifilar]" (o pip install ezdxf).'
        ) from error
    return recover


def _crudo(entidad) -> tuple[str, float] | None:
    """(texto sin interpretar, altura) de un TEXT, MTEXT o atributo; None si no es de texto."""
    tipo = entidad.dxftype()
    if tipo in ("TEXT", "ATTRIB"):
        return entidad.dxf.text, entidad.dxf.height
    if tipo == "MTEXT":
        return entidad.text, entidad.dxf.char_height
    return None


def _interpretar(entidad, crudo: str) -> str:
    return entidad.plain_text() if entidad.dxftype() == "MTEXT" else crudo


def _posicion(entidad) -> tuple[float, float]:
    punto = entidad.dxf.insert
    return float(punto.x), float(punto.y)


def _entidades_de_texto(capa_de_dibujo, expandidos: list[int]) -> Iterator:
    """Los TEXT, MTEXT y atributos de una hoja; los bloques se expanden (con su posición real) si tienen texto."""
    for entidad in capa_de_dibujo.query("TEXT MTEXT INSERT"):
        if entidad.dxftype() != "INSERT":
            yield entidad
            continue
        yield from entidad.attribs
        if (
            expandidos[0] < MAX_BLOQUES_EXPANDIDOS
            and entidad.block() is not None
            and entidad.block().query("TEXT MTEXT")
        ):
            expandidos[0] += 1
            yield from (v for v in entidad.virtual_entities() if v.dxftype() in ("TEXT", "MTEXT"))


def _hojas(documento) -> Iterator[tuple[str, object]]:
    yield ESPACIO_DEL_MODELO, documento.modelspace()
    for lamina in documento.layouts:
        if lamina.name.lower() != "model":
            yield f"lamina:{lamina.name}", lamina


def leer_dxf(ruta: str | Path) -> LecturaDxf:
    """Todos los textos de un DXF con su posición, capa, altura y hoja. Los vacíos y los enormes se descartan."""
    ruta = Path(ruta)
    _exigir_archivo(ruta)
    recover = _importar_recover()
    try:
        documento, _ = recover.readfile(str(ruta))
        return _recolectar(documento)
    except ErrorDatos:
        raise
    except Exception as error:  # noqa: BLE001 — el lector es una biblioteca ajena sobre un archivo ajeno
        raise ErrorDatos(
            f"ERROR: no se pudo leer {ruta.name!r} como DXF ({type(error).__name__}).\n"
            "WHY: el archivo está dañado o usa una variante que el lector no entiende.\n"
            "FIX: volver a exportar el plano como DXF (por ejemplo, DXF 2010 ASCII)."
        ) from error


def leer_textos_dxf(ruta: str | Path) -> tuple[TextoPlano, ...]:
    return leer_dxf(ruta).textos


def _recolectar(documento) -> LecturaDxf:
    textos: list[TextoPlano] = []
    omitidos = 0
    expandidos = [0]
    for nombre_de_hoja, hoja in _hojas(documento):
        for entidad in _entidades_de_texto(hoja, expandidos):
            contenido = _crudo(entidad)
            if contenido is None or not contenido[0]:
                continue
            crudo, altura = contenido
            if len(crudo) > MAX_LARGO_TEXTO:
                omitidos += 1
                continue
            valor = limpiar_valor(_interpretar(entidad, crudo))
            if not valor:
                continue
            if len(textos) >= MAX_TEXTOS:
                raise ErrorDatos(
                    f"ERROR: el plano trae demasiados textos (más de {MAX_TEXTOS}).\n"
                    "WHY: un dibujo así de cargado no es un unifilar y analizarlo agotaría el tiempo y la memoria.\n"
                    "FIX: exportar solo las láminas del unifilar a un DXF más chico."
                )
            x, y = _posicion(entidad)
            textos.append(
                TextoPlano(valor, x, y, str(entidad.dxf.layer), float(altura) if altura else 1.0, nombre_de_hoja)
            )
    return LecturaDxf(tuple(textos), omitidos)
