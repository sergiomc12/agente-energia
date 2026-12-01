"""El mes y el año de un recibo leídos del TEXTO con código, sin modelo de lenguaje.

Existe porque el modelo local dejó el periodo vacío en los 6 recibos reales que se probaron aunque el texto decía
«Mes: Abril 2026». Solo se acepta una etiqueta explícita («Mes», «Periodo», «Periodo de consumo»...) seguida de un mes
(nombre o número) y un año: una fecha suelta («14/04/2026 19:00») no es el periodo. Si el texto trae dos periodos
distintos, o ninguno claro, no se adivina.
"""

import re
import unicodedata

from agente_energia.recibos.esquema import Periodo

MESES = {
    "enero": 1,
    "ene": 1,
    "febrero": 2,
    "feb": 2,
    "marzo": 3,
    "mar": 3,
    "abril": 4,
    "abr": 4,
    "mayo": 5,
    "may": 5,
    "junio": 6,
    "jun": 6,
    "julio": 7,
    "jul": 7,
    "agosto": 8,
    "ago": 8,
    "setiembre": 9,
    "septiembre": 9,
    "sept": 9,
    "set": 9,
    "sep": 9,
    "octubre": 10,
    "oct": 10,
    "noviembre": 11,
    "nov": 11,
    "diciembre": 12,
    "dic": 12,
}
ANIO_MINIMO, ANIO_MAXIMO = 1990, 2100  # los mismos límites que acepta `Periodo`
# los espacios entre las partes están acotados: con `\s*` seguidos el tiempo crecía con el cuadrado del texto
_ETIQUETA = r"(?<![a-z0-9])(?:mes|periodo(?:\s{1,5}de\s{1,5}(?:consumo|facturacion))?)\s{0,5}[:\-]?\s{0,5}"
_NOMBRES = "|".join(sorted(MESES, key=len, reverse=True))
_CON_NOMBRE = re.compile(
    rf"{_ETIQUETA}({_NOMBRES})\b\.?\s{{0,5}}(?:de\s{{1,5}}|del\s{{1,5}}|[-/]\s{{0,5}})?(\d{{4}})(?!\d)"
)
_CON_NUMERO = re.compile(rf"{_ETIQUETA}(\d{{1,2}})\s{{0,3}}[/\-]\s{{0,3}}(\d{{4}})(?!\d)")


def _normalizar(texto: str) -> str:
    sin_tildes = "".join(c for c in unicodedata.normalize("NFD", texto.lower()) if unicodedata.category(c) != "Mn")
    return re.sub(r"[ \t]+", " ", sin_tildes)


def _validos(pares: list[tuple[int, int]]) -> set[tuple[int, int]]:
    return {(mes, anio) for mes, anio in pares if 1 <= mes <= 12 and ANIO_MINIMO <= anio <= ANIO_MAXIMO}


def periodo_del_texto(texto: str) -> Periodo | None:
    """El periodo que el texto dice con una etiqueta explícita, o None si no hay uno claro y único."""
    limpio = _normalizar(texto)
    encontrados = [(MESES[m.group(1)], int(m.group(2))) for m in _CON_NOMBRE.finditer(limpio)]
    encontrados += [(int(m.group(1)), int(m.group(2))) for m in _CON_NUMERO.finditer(limpio)]
    # un mes fuera de rango («13/2026») no puede dejar pasar otro periodo distinto como si fuera el único
    validos = _validos(encontrados)
    if len(validos) != 1 or len(validos) < len(set(encontrados)):
        return None
    ((mes, anio),) = validos
    return Periodo(mes=mes, anio=anio)
