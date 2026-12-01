"""Textos de un plano y su limpieza: lo único que el lector determinista necesita de un archivo CAD.

Todo lo que sale de un plano es un dato ajeno: un nombre de tablero puede traer saltos de línea, marcas o una frase
pensada para engañar al modelo. Por eso los nombres se pasan por `nombre_seguro` antes de llegar a una herramienta.
"""

import math
import re
import unicodedata
from dataclasses import dataclass

# Códigos de AutoCAD dentro de un texto: %%U subrayado, %%O sobrerrayado, %%C diámetro, %%D grado, %%P más/menos,
# %%% por ciento
_CODIGOS_CAD = (("%%U", ""), ("%%O", ""), ("%%C", "Ø"), ("%%D", "°"), ("%%P", "±"), ("%%%", "%"))
MAX_LARGO_NOMBRE = 40
_NO_SEGURO = re.compile(r"[^\w .,()/+\-°º]")
_NUMERO_SOLO = re.compile(r"^(-?\d+(?:[.,]\d+)?)\s*(?:[A-Za-z%]{1,4})?$")


@dataclass(frozen=True)
class TextoPlano:
    """Un texto del plano con su posición, su capa y la altura de sus letras (referencia de escala del dibujo).

    `espacio` es la hoja donde está dibujado (el modelo o una lámina de papel): las coordenadas de hojas distintas no se
    comparan entre sí, así que cada hoja se analiza por separado.
    """

    valor: str
    x: float
    y: float
    capa: str = ""
    altura: float = 1.0
    espacio: str = ""


def limpiar_valor(crudo: str) -> str:
    """El texto sin códigos de AutoCAD, en una sola línea y sin espacios de sobra."""
    texto = crudo
    for codigo, reemplazo in _CODIGOS_CAD:
        texto = re.sub(re.escape(codigo), reemplazo, texto, flags=re.IGNORECASE)
    return " ".join(texto.split())


def normalizar(valor: str) -> str:
    """Mayúsculas y sin acentos, para comparar etiquetas y nombres sin que importe cómo se escribieron."""
    descompuesto = unicodedata.normalize("NFKD", limpiar_valor(valor))
    return "".join(c for c in descompuesto if not unicodedata.combining(c)).upper()


def a_numero(celda: str) -> float | None:
    """El número de una celda de tabla, o None si la celda no es un número (guion, texto, «3-1x120»).

    Una celda como «1.234,5» es ambigua y no se lee: una tabla de alimentadores no lleva miles, y leerla mal
    cambiaría la cifra por un factor de mil sin que nadie lo note.
    """
    coincide = _NUMERO_SOLO.match(limpiar_valor(celda))
    if coincide is None:
        return None
    try:
        numero = float(coincide.group(1).replace(",", "."))
    except ValueError:
        return None
    return numero if math.isfinite(numero) else None


def nombre_seguro(valor: str, maximo: int = MAX_LARGO_NOMBRE) -> str:
    """Un nombre de plano apto para mostrarse al modelo: sin marcas ni saltos de línea y de largo acotado."""
    limpio = _NO_SEGURO.sub(" ", limpiar_valor(valor))
    return " ".join(limpio.split())[:maximo].strip()
