"""Contexto de un local del que solo hay recibos (y, si se tiene, el plano unifilar): no hay mediciones propias.

Es el modo reducido del agente: sin una curva horaria no se pueden detectar picos, consumo fuera de horario ni un
contador que no avanza, pero con un recibo por mes sí se puede ver el consumo mensual, el precio de la energía, el
exceso de reactiva y la coherencia de lo facturado con el plano. La fuente del consumo es el recibo del proveedor y no
un medidor propio, y el contexto lo declara así.
"""

import math
from dataclasses import dataclass, field, replace

from agente_energia.errores import ErrorDatos
from agente_energia.recibos.leido import ReciboLeido
from agente_energia.recibos.mensual import MesFacturado, meses_facturados
from agente_energia.unifilar.topologia import Topologia


@dataclass(frozen=True)
class ContextoRecibos:
    lecturas: tuple[ReciboLeido, ...]
    nombre: str = "local"
    topologia: Topologia | None = None  # lo que dice el plano (unifilar), si se tiene
    tipo_cambio: float | None = None  # soles por dólar: sin él, los importes en soles y en dólares no se comparan
    avisos_de_carga: tuple[str, ...] = ()  # lo que falló al cargar los recibos (un PDF ilegible, por ejemplo)
    meses: tuple[MesFacturado, ...] = field(init=False, repr=False, compare=False)
    avisos: tuple[str, ...] = field(init=False, repr=False, compare=False)
    cache: dict = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.tipo_cambio is not None and (
            isinstance(self.tipo_cambio, bool) or not math.isfinite(self.tipo_cambio) or self.tipo_cambio <= 0
        ):
            raise ErrorDatos(
                f"ERROR: tipo_cambio={self.tipo_cambio!r} no es un número positivo.\n"
                "WHY: un tipo de cambio cero o negativo daría importes absurdos al pasar dólares a soles.\n"
                "FIX: pasar los soles que vale un dólar según el contrato (por ejemplo 3.75), o no pasarlo."
            )
        meses, avisos = meses_facturados([lectura.recibo for lectura in self.lecturas])
        if not meses:
            raise ErrorDatos(
                "ERROR: ningún recibo dice a qué mes corresponde.\n"
                "WHY: sin el periodo no se pueden ordenar ni comparar los meses.\n"
                "FIX: pasar recibos con su mes y año (revisar la lectura de los PDF)."
            )
        dudosos = {lectura.mes for lectura in self.lecturas if lectura.dudosa and lectura.mes}
        meses = tuple(replace(m, lectura_dudosa=m.mes in dudosos) for m in meses)
        object.__setattr__(self, "meses", meses)
        object.__setattr__(self, "avisos", avisos)

    def con_topologia(self, topologia: Topologia) -> "ContextoRecibos":
        """Un contexto nuevo con el plano; estrena su caché para que ningún resultado viejo se cuele."""
        return replace(self, topologia=topologia, cache={})
