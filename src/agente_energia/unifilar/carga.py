"""Carga conectada que dice el plano: lo que suman los alimentadores de los tableros generales.

Es carga de DISEÑO (lo conectado, no lo que se usa) y es una cota superior: si el plano repite una carga bajo dos
generales (una transferencia entre transformadores), esa carga se cuenta dos veces. Sirve como orden de magnitud para
contrastar lo facturado con lo que el plano permite, no como verdad de campo.
"""

from dataclasses import dataclass

from agente_energia.unifilar.topologia import Topologia

NOTA = (
    "Suma de los alimentadores de los tableros generales del plano (carga conectada de diseño, no demanda). Es una "
    "cota superior: si el plano repite una carga bajo dos generales (transferencia entre transformadores), se cuenta "
    "dos veces."
)


@dataclass(frozen=True)
class CargaConectada:
    kw: float
    generales: tuple[str, ...]  # los tableros generales sin padre en el plano
    incompleta: bool  # algún cuadro sin título o algún tablero sin potencia quedó fuera de la suma
    nota: str = NOTA


def carga_conectada(topologia: Topologia) -> CargaConectada | None:
    """kW conectados según el plano, o None si el plano no trae ninguna potencia que sumar."""
    tableros = topologia.tableros
    nombres = {t.nombre for t in tableros}
    # un general que a su vez es columna de otro cuadro ya está contado dentro de la potencia de su padre
    generales = tuple(dict.fromkeys(t.general for t in tableros if t.general and t.general not in nombres))
    de_los_generales = [t for t in tableros if t.general in generales]
    potencias = [t.potencia_instalada_kw for t in de_los_generales if t.potencia_instalada_kw is not None]
    if not potencias or sum(potencias) <= 0:
        return None  # sin carga no hay con qué contrastar
    sin_titulo = any(t.general is None for t in tableros)
    sin_potencia = len(potencias) < len(de_los_generales)
    return CargaConectada(kw=sum(potencias), generales=generales, incompleta=sin_titulo or sin_potencia)
