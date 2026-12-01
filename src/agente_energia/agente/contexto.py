"""Contexto de un local: los datos normalizados y lo que se sabe de su instalación.

Todo lo que no se puede inferir de las mediciones (jerarquía de medidores, facturas, tarifa, calendario de feriados)
se entrega aquí de forma explícita; el catálogo solo ofrece al agente las herramientas que ese contexto puede cumplir.
"""

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from agente_energia.datos.carga import ReporteCarga, cargar_csv, normalizar
from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.ahorro import Tarifa
from agente_energia.herramientas.energia import CALENDARIO_2026, CalendarioPunta
from agente_energia.unifilar.cruce import Cruce
from agente_energia.unifilar.topologia import Topologia

_MES = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


@dataclass(frozen=True)
class ContextoLocal:
    df: pd.DataFrame
    reporte: ReporteCarga
    nombre: str = "local"
    calendario: CalendarioPunta = CALENDARIO_2026
    jerarquia: Mapping[str, Sequence[str]] = field(default_factory=dict)  # medidor padre -> sus medidores hijos
    facturas_kwh: Mapping[str, float] = field(default_factory=dict)  # «AAAA-MM» -> energía facturada (kWh)
    puntos_de_entrada: tuple[str, ...] = ()  # medidores que, sumados, dan el total del local
    factor_perdidas: float = 1.0
    relaciones_tc: tuple[float, ...] = ()
    tarifa: Tarifa | None = None  # sin ella no hay soles: las acciones salen ordenadas por gravedad
    capacidad_kvar: Mapping[str, float] = field(default_factory=dict)  # medidor padre -> kvar de su banco
    punto_facturacion: str | None = None  # el punto cuyo exceso de reactiva cobra la factura
    horario_cerrado: tuple[float, float] | None = None  # (desde, hasta) en horas; None = inferirlo de los datos
    topologia: Topologia | None = None  # lo que dice el plano (unifilar); ver `agente.unifilar_contexto.con_unifilar`
    cruce_unifilar: Cruce | None = None  # nombres del plano emparejados con los puntos de medición
    cache: dict = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        existentes = set(self.df["punto"].unique())
        for padre, hijos in self.jerarquia.items():
            _exigir_existentes([padre, *hijos], existentes, "la jerarquía")
        _exigir_existentes(self.puntos_de_entrada, existentes, "los puntos de entrada")
        _exigir_existentes(list(self.capacidad_kvar), existentes, "las capacidades de banco")
        if self.punto_facturacion is not None:
            _exigir_existentes([self.punto_facturacion], existentes, "el punto de facturación")
        _exigir_facturas(self.facturas_kwh, self.puntos_de_entrada)

    @property
    def puntos(self) -> list[str]:
        return sorted(str(p) for p in self.df["punto"].unique())

    @classmethod
    def desde_crudo(cls, crudo: pd.DataFrame, **opciones) -> "ContextoLocal":
        df, reporte = normalizar(crudo)
        return cls(df, reporte, **opciones)

    @classmethod
    def desde_csv(cls, ruta: str | Path, lectura: Mapping | None = None, **opciones) -> "ContextoLocal":
        """`lectura` se pasa a `cargar_csv` (mapeo, dayfirst, separador, decimal, codificacion, punto_unico)."""
        df, reporte = cargar_csv(ruta, **dict(lectura or {}))
        return cls(df, reporte, **opciones)


def _exigir_existentes(nombres: Sequence[str], existentes: set, donde: str) -> None:
    faltan = [n for n in nombres if n not in existentes]
    if faltan:
        raise ErrorDatos(
            f"ERROR: {donde} menciona puntos que no existen en los datos: {faltan}.\n"
            "WHY: una jerarquía o una conciliación con puntos inexistentes daría cifras sin sentido.\n"
            f"FIX: usar nombres de punto que existan, por ejemplo: {sorted(existentes)[:5]}."
        )


def _exigir_facturas(facturas: Mapping[str, float], puntos_de_entrada: tuple[str, ...]) -> None:
    if not facturas:
        return
    if not puntos_de_entrada:
        raise ErrorDatos(
            "ERROR: hay facturas pero no se indicó con qué medidores se compara.\n"
            "WHY: sin saber qué medidores suman el total del local no se puede conciliar con la factura.\n"
            "FIX: pasar puntos_de_entrada con los medidores que, sumados, dan el total (sin contar uno "
            "aguas abajo de otro)."
        )
    malas = [
        str(mes)[:20]
        for mes, kwh in facturas.items()
        if not isinstance(mes, str)
        or not _MES.match(mes)
        or isinstance(kwh, bool)
        or not isinstance(kwh, (int, float))
        or not math.isfinite(kwh)
        or kwh <= 0
    ]
    if malas:
        raise ErrorDatos(
            f"ERROR: facturas con mes o energía inválidos: {malas}.\n"
            "WHY: un mes que no sea AAAA-MM se ignoraría en silencio y una energía no positiva no se puede conciliar.\n"
            "FIX: usar claves «AAAA-MM» (p. ej. «2026-04») y energías en kWh finitas y mayores que cero."
        )
