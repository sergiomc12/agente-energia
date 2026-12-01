"""Un recibo visto como una fila mensual: energía, demanda, reactiva e importes por moneda.

Es el insumo del modo sin mediciones (solo recibos): todo sale de lo que el recibo dice, convertido con código y sin
inventar. Lo que el recibo no trae queda en `None`. Los importes de cada moneda se mantienen separados: no se convierte
ninguna sin un tipo de cambio que dé quien conoce el contrato.

La clasificación de las líneas del recibo (energía, reactiva) se hace por palabras de su descripción y por la familia
de su unidad: es una inferencia, y las herramientas que la usan lo declaran.
"""

import calendar
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from agente_energia.errores import ErrorDatos
from agente_energia.recibos.esquema import Concepto, Factura, Medida, Recibo
from agente_energia.recibos.unidades import clasificar_unidad

TASA_IGV_POR_DEFECTO = 0.18
HORAS_POR_DIA = 24
FACTOR_DE_CARGA_MAXIMO_PCT = (
    100.0  # por definición no puede pasar de 100 %: si pasa, las cifras no son del mismo periodo
)
_PALABRA_REACTIVA = re.compile(r"reactiv")
MAX_CHARS_DE_DESCRIPCION = 300
_SUBTOTAL_DE_ENERGIA = re.compile(r"sub ?total.{0,80}energ|energ.{0,80}sub ?total")
TOLERANCIA_SUBTOTAL = 0.005  # las líneas de energía deben sumar el subtotal impreso con un 0,5 % de margen
# La energía que se factura se reconoce por su descripción Y por la unidad: con solo la unidad, un cargo regulado en kWh
# (FOSE, FISE, LER, un peaje) o una línea de subtotal pasaban por energía en recibos reales.
_ES_DE_ENERGIA = re.compile(r"energ|hora|punta|\bhp\b|\bhfp\b|consumo")
_NO_ES_ENERGIA = re.compile(
    r"peaje|reactiv|fose|fise|\bler\b|compensa|alumbrado|sub ?total|\btotal\b|igv|mantenimiento|interes|mora"
    r"|redondeo|aporte|cargo"
)


def _sin_tildes(texto: str) -> str:
    """Minúsculas y sin tildes; solo mira el inicio del texto (una descripción hostil no puede colgar las regex)."""
    recortado = texto[:MAX_CHARS_DE_DESCRIPCION].lower()
    return "".join(c for c in unicodedata.normalize("NFD", recortado) if unicodedata.category(c) != "Mn")


@dataclass(frozen=True)
class MesFacturado:
    """Lo que dice el recibo de un mes. Los importes de energía y reactiva van SIN IGV (como figuran las líneas)."""

    mes: str  # AAAA-MM
    dias: int
    kwh: float | None = None
    kwh_de_las_lineas: bool = False  # el recibo no trae el total y se sumó de sus líneas de energía
    lectura_dudosa: bool = False  # la lectura de su recibo no cuadra o no la respalda el texto del PDF
    energia_incompleta: bool = False  # sus líneas de energía no suman el subtotal impreso: la lectura omitió alguna
    kwh_en_punta: float | None = None
    kwh_fuera_de_punta: float | None = None
    demanda_maxima_kw: float | None = None
    demanda_facturada_en_punta_kw: float | None = None
    exceso_reactiva_kvarh: float | None = None
    total_a_pagar: Mapping[str, float] = field(default_factory=dict)  # moneda -> total con IGV
    energia_sin_igv: Mapping[str, float] = field(default_factory=dict)  # moneda -> importe de las líneas de energía
    energia_facturada_kwh: Mapping[str, float] = field(default_factory=dict)  # moneda -> kWh de esas líneas
    reactiva_sin_igv: Mapping[str, float] = field(default_factory=dict)  # moneda -> importe de reactiva
    tasa_igv: float = TASA_IGV_POR_DEFECTO

    @property
    def kwh_por_dia(self) -> float | None:
        return None if self.kwh is None else self.kwh / self.dias

    @property
    def pct_en_punta(self) -> float | None:
        if self.kwh is None or self.kwh <= 0 or self.kwh_en_punta is None or self.kwh_en_punta > self.kwh * 1.001:
            return None  # una parte no puede pasar del total: las dos cifras no son del mismo recibo
        return 100 * self.kwh_en_punta / self.kwh

    @property
    def factor_de_carga_pct(self) -> float | None:
        """Energía del mes sobre lo que daría la demanda máxima sostenida todo el mes; imposible si pasa de 100 %."""
        if self.kwh is None or not self.demanda_maxima_kw or self.demanda_maxima_kw <= 0:
            return None
        factor = 100 * self.kwh / (self.demanda_maxima_kw * self.dias * HORAS_POR_DIA)
        return factor if 0 < factor <= FACTOR_DE_CARGA_MAXIMO_PCT else None

    def precio_medio_energia(self, moneda: str) -> float | None:
        """Moneda por kWh de las líneas de energía de esa moneda; None si no hay líneas o alguna no trae cantidad."""
        importe, kwh = self.energia_sin_igv.get(moneda), self.energia_facturada_kwh.get(moneda)
        return importe / kwh if importe is not None and kwh else None


def _kwh(medida: Medida | None) -> float | None:
    if medida is None:
        return None
    clasificada = clasificar_unidad(medida.unidad)
    return None if clasificada is None else medida.valor * clasificada[1]


def _es_reactiva(concepto: Concepto) -> bool:
    clasificada = clasificar_unidad(concepto.unidad)
    if clasificada is not None:  # la unidad manda: una descripción no puede volver reactiva una línea en kWh
        return clasificada[0] == "reactiva"
    return bool(_PALABRA_REACTIVA.search(_sin_tildes(concepto.descripcion)))


def _es_energia(concepto: Concepto) -> bool:
    """Una línea en kWh o MWh cuya descripción habla de energía y no de un cargo regulado, un subtotal o un peaje."""
    clasificada = clasificar_unidad(concepto.unidad)
    descripcion = _sin_tildes(concepto.descripcion)
    return (
        clasificada is not None
        and clasificada[0] == "energia"
        and not _es_reactiva(concepto)
        and bool(_ES_DE_ENERGIA.search(descripcion))
        and not _NO_ES_ENERGIA.search(descripcion)
    )


def _kwh_del_concepto(concepto: Concepto) -> float | None:
    clasificada = clasificar_unidad(concepto.unidad)
    if concepto.cantidad is None or clasificada is None or clasificada[0] != "energia":
        return None
    return concepto.cantidad * clasificada[1]


def _suma_por_moneda(facturas: Sequence[Factura], criterio) -> dict[str, float]:
    suma: dict[str, float] = {}
    for factura in facturas:
        importes = [c.importe for c in factura.conceptos if criterio(c)]
        if importes:
            suma[factura.moneda] = suma.get(factura.moneda, 0.0) + sum(importes)
    return suma


def _kwh_de_energia_por_moneda(facturas: Sequence[Factura]) -> dict[str, float]:
    """kWh de las líneas de energía por moneda; una moneda sale solo si TODAS sus líneas de energía (de todas sus
    facturas) traen cantidad: con una sola sin cantidad el precio medio saldría mal, y entonces no se da."""
    lineas: dict[str, list[Concepto]] = {}
    for factura in facturas:
        lineas.setdefault(factura.moneda, []).extend(c for c in factura.conceptos if _es_energia(c))
    kwh: dict[str, float] = {}
    for moneda, conceptos in lineas.items():
        cantidades = [_kwh_del_concepto(c) for c in conceptos]
        if conceptos and all(q is not None for q in cantidades):
            kwh[moneda] = sum(q for q in cantidades if q is not None)
    return kwh


def _lineas_de_energia_completas(factura: Factura) -> bool | None:
    """None si la factura no tiene líneas de energía. False si el subtotal de energía que el propio recibo imprime no
    coincide con la suma de sus líneas (la lectura omitió alguna: con recibos reales el modelo local dejó fuera las
    horas punta de un mes). True si coincide o no hay un subtotal contra el que contrastar."""
    lineas = [c for c in factura.conceptos if _es_energia(c)]
    if not lineas:
        return None
    propias = [_kwh_del_concepto(c) for c in lineas]
    if any(q is None for q in propias):
        return True
    for concepto in factura.conceptos:
        if _SUBTOTAL_DE_ENERGIA.search(_sin_tildes(concepto.descripcion)):
            impreso = _kwh_del_concepto(concepto)
            if impreso and abs(sum(q for q in propias if q is not None) - impreso) > TOLERANCIA_SUBTOTAL * impreso:
                return False
    return True


def _total_a_pagar(recibo: Recibo) -> dict[str, float]:
    if recibo.totales_a_pagar:
        return {t.moneda: t.importe for t in recibo.totales_a_pagar}
    totales: dict[str, float] = {}
    for factura in recibo.facturas:
        if factura.total is not None:
            totales[factura.moneda] = totales.get(factura.moneda, 0.0) + factura.total
    return totales


def _tasa_igv(facturas: Sequence[Factura]) -> float:
    tasas = [f.igv / f.subtotal for f in facturas if f.igv is not None and f.subtotal and f.subtotal > 0]
    tasas = [t for t in tasas if 0 <= t < 1]  # un IGV de -100 % o de 5 000 % es un dato hostil, no una tasa
    return sum(tasas) / len(tasas) if tasas else TASA_IGV_POR_DEFECTO


def mes_facturado(recibo: Recibo) -> MesFacturado | None:
    """La fila del mes de un recibo, o None si el recibo no dice su periodo (no se adivina a qué mes pertenece)."""
    if recibo.periodo is None:
        return None
    energia = recibo.energia_mensual_kwh()
    revisadas = [(f, _lineas_de_energia_completas(f)) for f in recibo.facturas]
    completas = [f for f, completa in revisadas if completa]
    kwh_de_lineas = _kwh_de_energia_por_moneda(completas)
    de_las_lineas = energia is None and bool(kwh_de_lineas)
    reactiva = recibo.exceso_reactiva_inductiva
    clasificada = clasificar_unidad(reactiva.unidad) if reactiva is not None else None
    return MesFacturado(
        mes=f"{recibo.periodo.anio:04d}-{recibo.periodo.mes:02d}",
        dias=calendar.monthrange(recibo.periodo.anio, recibo.periodo.mes)[1],
        kwh=energia.kwh if energia is not None else (max(kwh_de_lineas.values()) if de_las_lineas else None),
        kwh_de_las_lineas=de_las_lineas,
        energia_incompleta=any(completa is False for _, completa in revisadas),
        kwh_en_punta=_kwh(recibo.energia_punta),
        kwh_fuera_de_punta=_kwh(recibo.energia_fuera_punta),
        demanda_maxima_kw=_kwh(recibo.demanda_maxima),
        demanda_facturada_en_punta_kw=_kwh(recibo.demanda_facturada_punta),
        exceso_reactiva_kvarh=None if reactiva is None or clasificada is None else reactiva.valor * clasificada[1],
        total_a_pagar=_total_a_pagar(recibo),
        energia_sin_igv=_suma_por_moneda(completas, _es_energia),
        energia_facturada_kwh=kwh_de_lineas,
        reactiva_sin_igv=_suma_por_moneda(recibo.facturas, _es_reactiva),
        tasa_igv=_tasa_igv(recibo.facturas),
    )


def meses_facturados(recibos: Sequence[Recibo]) -> tuple[tuple[MesFacturado, ...], tuple[str, ...]]:
    """Las filas mensuales ordenadas por mes y los avisos de los recibos que no se pudieron ubicar en un mes."""
    meses: dict[str, MesFacturado] = {}
    sin_periodo = 0
    for recibo in recibos:
        fila = mes_facturado(recibo)
        if fila is None:
            sin_periodo += 1
            continue
        if fila.mes in meses:
            raise ErrorDatos(
                f"ERROR: hay más de un recibo para el mes {fila.mes}.\n"
                "WHY: el análisis mensual necesita una sola cifra por mes y no puede elegir cuál es la vigente.\n"
                "FIX: pasar un recibo por mes (o dejar solo la refacturación si la hubo)."
            )
        meses[fila.mes] = fila
    avisos = (
        (f"{sin_periodo} recibo(s) no dicen su periodo y quedaron fuera del análisis mensual.",) if sin_periodo else ()
    )
    return tuple(meses[m] for m in sorted(meses)), avisos
