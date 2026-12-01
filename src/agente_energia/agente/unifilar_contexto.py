"""Enriquece el contexto de un local con lo que dice su unifilar, sin pisar nada de lo que dio el usuario."""

from dataclasses import replace

from agente_energia.agente.contexto import ContextoLocal
from agente_energia.unifilar.cruce import cruzar_nombres
from agente_energia.unifilar.topologia import Topologia, derivar_jerarquia


def con_unifilar(contexto: ContextoLocal, topologia: Topologia) -> ContextoLocal:
    """Un contexto nuevo con la topología del plano, su cruce con las mediciones y, si el usuario no los dio, la
    jerarquía de medidores y las relaciones de transformador de corriente que el plano permite derivar.

    Lo escrito a mano en la configuración manda sobre el plano. El contexto original no cambia, y el nuevo estrena su
    caché: un resultado calculado con otra jerarquía no puede colarse.
    """
    cruce = cruzar_nombres(topologia.nombres_a_cruzar, contexto.puntos)
    derivada = derivar_jerarquia(topologia, cruce)
    return replace(
        contexto,
        topologia=replace(topologia, avisos=(*topologia.avisos, *derivada.avisos)),
        cruce_unifilar=cruce,
        jerarquia=contexto.jerarquia or derivada.jerarquia,
        relaciones_tc=contexto.relaciones_tc or topologia.inventario.relaciones_tc,
        cache={},
    )
