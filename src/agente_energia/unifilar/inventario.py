"""Inventario del plano por texto: potencias en kVA, bancos de condensadores y relaciones de transformador de corriente.

Es lo que casi cualquier unifilar escribe con una forma parecida («630kVA», «100 KVAR,380V», «1250/5A»), así que no
depende de cómo esté armado el dibujo. Lo que NO dice es a qué equipo pertenece cada cifra: un «kVA» puede ser un
transformador, un UPS o un grupo, y por eso se informa como «potencias mencionadas» y no como transformadores.

Un número escrito de forma ambigua («10.000 kVA»: ¿diez mil o diez?) no se adivina: se omite y se declara en `omitidos`.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from agente_energia.agente.cifras import valores_posibles
from agente_energia.unifilar.texto import TextoPlano, limpiar_valor

KVA_MINIMO, KVA_MAXIMO = 5.0, 20000.0
MAX_RELACIONES_TC = 12  # un unifilar real trae unas pocas; cientos sería ruido o un plano hecho para confundir
MAX_OMITIDOS = 10
_NUMERO = r"(?:\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)"  # un espacio NO separa miles: «TR1 630 kVA»
_KVA = re.compile(rf"(?<![\d.,])(?P<n>{_NUMERO})\s*kva(?![rh])", re.IGNORECASE)
_BANCO = re.compile(rf"(?<![\d.,])(?P<n>{_NUMERO})\s*kvar[\s,;]*(?P<v>\d{{3,4}})\s*v\b", re.IGNORECASE)
_TC = re.compile(r"(?<![\d/.])(\d{2,5})\s*/\s*5(?:\s*/\s*5)?\s*A\b", re.IGNORECASE)


@dataclass(frozen=True)
class BancoCondensadores:
    kvar: float
    tension_v: float


@dataclass(frozen=True)
class Inventario:
    potencias_kva: tuple[float, ...] = ()
    bancos: tuple[BancoCondensadores, ...] = ()
    relaciones_tc: tuple[float, ...] = ()  # corriente del primario en amperios (1250 para «1250/5A»)
    omitidos: tuple[str, ...] = ()  # lo que el plano dice pero no se pudo leer sin ambigüedad, o que sobra


def _potencia(texto: str) -> tuple[float | None, bool]:
    """(valor, ambiguo): el único valor plausible del número escrito, o ninguno si hay dos lecturas posibles."""
    plausibles = [v for v in valores_posibles(texto) if KVA_MINIMO <= v <= KVA_MAXIMO]
    return (plausibles[0], False) if len(plausibles) == 1 else (None, len(plausibles) > 1)


def extraer_inventario(textos: Iterable[TextoPlano]) -> Inventario:
    kva: set[float] = set()
    bancos: dict[tuple[float, float], BancoCondensadores] = {}
    tc: set[float] = set()
    omitidos: list[str] = []
    for texto in textos:
        valor = limpiar_valor(texto.valor)
        for m in _KVA.finditer(valor):
            potencia, ambigua = _potencia(m.group("n"))
            if potencia is not None:
                kva.add(potencia)
            elif ambigua and len(omitidos) < MAX_OMITIDOS:
                omitidos.append(f"{m.group('n')} kVA (puede leerse de dos maneras)")
        for m in _BANCO.finditer(valor):
            lecturas = valores_posibles(m.group("n"))
            if len(lecturas) == 1:
                banco = BancoCondensadores(lecturas[0], float(m.group("v")))
                bancos.setdefault((banco.kvar, banco.tension_v), banco)
        tc.update(float(m) for m in _TC.findall(valor))
    if len(tc) > MAX_RELACIONES_TC:
        omitidos.append(f"{len(tc)} relaciones de TC distintas (más de {MAX_RELACIONES_TC}: no se usan)")
        tc = set()
    return Inventario(
        potencias_kva=tuple(sorted(kva)),
        bancos=tuple(bancos[k] for k in sorted(bancos)),
        relaciones_tc=tuple(sorted(tc)),
        omitidos=tuple(omitidos),
    )
