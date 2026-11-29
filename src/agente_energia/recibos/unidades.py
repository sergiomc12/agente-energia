"""Unidades de energía, potencia y reactiva que traen los recibos, y su conversión a la unidad base.

Las mayúsculas no se distinguen (`mWh` se lee como `MWh`: ningún recibo factura en miliwatios hora). Un sufijo
de periodo como `-mes` se ignora (`kW-mes` es `kW`).
"""

import re
import unicodedata
from typing import Literal

Familia = Literal["energia", "potencia", "reactiva"]

# Unidad normalizada -> (familia, factor para llegar a la unidad base de la familia)
_UNIDADES: dict[str, tuple[Familia, float]] = {
    "wh": ("energia", 1e-3),
    "kwh": ("energia", 1.0),
    "mwh": ("energia", 1e3),
    "gwh": ("energia", 1e6),
    "w": ("potencia", 1e-3),
    "kw": ("potencia", 1.0),
    "mw": ("potencia", 1e3),
    "varh": ("reactiva", 1e-3),
    "kvarh": ("reactiva", 1.0),
    "mvarh": ("reactiva", 1e3),
}
UNIDAD_BASE: dict[Familia, str] = {"energia": "kWh", "potencia": "kW", "reactiva": "kvarh"}
UNIDADES_ACEPTADAS: dict[Familia, str] = {
    "energia": "Wh, kWh, MWh o GWh",
    "potencia": "W, kW o MW",
    "reactiva": "varh, kvarh o Mvarh",
}

_SUFIJO_DE_PERIODO = re.compile(r"[-/]?(mes|month)$")
_CENTIMOS = re.compile(r"(?<![a-z])(ctms?|ctvs?|cts|ct|cent\w*)(?![a-z])|¢|c€")
_PUNTUACION_DE_UNIDAD = re.compile(r"[.\-·_]")


def _sin_acentos(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn")


def normalizar_unidad(unidad: str | None) -> str:
    """Minúsculas, sin acentos, espacios, puntos ni guiones y sin sufijo de periodo.

    «kVAr h» -> «kvarh», «kW.h» -> «kwh», «kW-h» -> «kwh», «kW-mes» -> «kw».
    """
    if not unidad:
        return ""
    limpia = re.sub(r"\s+", "", _sin_acentos(unidad).lower())
    return _PUNTUACION_DE_UNIDAD.sub("", _SUFIJO_DE_PERIODO.sub("", limpia))


def clasificar_unidad(unidad: str | None) -> tuple[Familia, float] | None:
    """Familia y factor a la unidad base (kWh, kW, kvarh), o None si la unidad no se reconoce."""
    return _UNIDADES.get(normalizar_unidad(unidad))


def denominador_de_precio(unidad_precio: str | None) -> str | None:
    """Lo que hay después de la última barra de una unidad de precio: «US$/MWh» -> «MWh», «S//MWh» -> «MWh»."""
    if not unidad_precio or "/" not in unidad_precio:
        return None
    denominador = unidad_precio.rsplit("/", 1)[1].strip()
    return denominador or None


def es_centimos(unidad_precio: str | None) -> bool:
    """True si el precio está en céntimos («ctm. S/./kWh», «ctvs», «ct/kWh», «c€/kWh»): 100 son una unidad de moneda."""
    if not unidad_precio:
        return False
    return _CENTIMOS.search(_sin_acentos(unidad_precio).lower()) is not None


def formatear_numero(valor: float, decimales: int = 6) -> str:
    """Un número sin ceros ni punto sobrantes: 100000.0 -> «100000», 0.5 -> «0.5»."""
    texto = f"{valor:.{decimales}f}"
    if "." in texto:
        texto = texto.rstrip("0").rstrip(".")
    return texto if texto not in ("", "-0") else "0"
