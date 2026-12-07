"""Ayudas comunes de las herramientas del agente: números JSON, caché, validación de puntos y hallazgos compactos."""

import math
import threading
from collections.abc import Callable, Mapping, Sequence

import pandas as pd

from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.contexto_recibos import ContextoRecibos
from agente_energia.errores import ErrorDatos
from agente_energia.modelos import Hallazgo

MAX_CHARS_TEXTO_EN_EVIDENCIA = 200
DECIMALES_EN_EVIDENCIA = 2


def num(valor, decimales: int = 1):
    """Número redondeado, o None si no existe (nunca NaN en el JSON)."""
    if valor is None or (isinstance(valor, float) and not math.isfinite(valor)) or pd.isna(valor):
        return None
    return round(float(valor), decimales)


def raices_de(jerarquia: Mapping[str, Sequence[str]]) -> list[str]:
    """Los medidores de la jerarquía que no cuelgan de ningún otro."""
    hijos = {hijo for de_un_padre in jerarquia.values() for hijo in de_un_padre}
    return sorted(padre for padre in jerarquia if padre not in hijos)


def en_cache(contexto: "ContextoLocal | ContextoRecibos", clave: str, calcular: Callable[[], object]):
    if clave not in contexto.cache:
        # un candado por cálculo: el precalentado y una pregunta no hacen a la vez el mismo trabajo lento
        with contexto.cache.setdefault(("candado", clave), threading.RLock()):
            if clave not in contexto.cache:
                contexto.cache[clave] = calcular()
    return contexto.cache[clave]


def exigir_punto(contexto: ContextoLocal, punto: str) -> None:
    if punto not in set(contexto.puntos):
        raise ErrorDatos(
            f"ERROR: no existe el punto «{punto[:80]}».\n"
            "WHY: las cifras se calculan por punto de medición con su nombre exacto.\n"
            f"FIX: usar uno de estos: {contexto.puntos[:20]}."
        )


def una_linea(texto: str, maximo: int = 80) -> str:
    """Un texto que viene de los datos, en una sola línea y acotado: no puede colarse como una instrucción."""
    return " ".join(str(texto).split())[:maximo]


def evidencia_compacta(evidencia: Mapping) -> dict:
    """La evidencia de un hallazgo con los decimales justos y sin textos largos."""
    compacta: dict = {}
    for clave, valor in evidencia.items():
        if isinstance(valor, float):
            compacta[clave] = num(valor, DECIMALES_EN_EVIDENCIA)
        elif isinstance(valor, str):
            compacta[clave] = valor[:MAX_CHARS_TEXTO_EN_EVIDENCIA]
        else:
            compacta[clave] = valor
    return compacta


def hallazgo_a_dict(h: Hallazgo, compacto: bool = False) -> dict:
    return {
        "tipo": h.tipo,
        "punto": h.punto,
        "severidad": h.severidad,
        "explicacion": h.explicacion,
        "evidencia": evidencia_compacta(h.evidencia) if compacto else dict(h.evidencia),
        "inicio": h.inicio.isoformat(sep=" ", timespec="minutes") if h.inicio is not None else None,
        "fin": h.fin.isoformat(sep=" ", timespec="minutes") if h.fin is not None else None,
    }
