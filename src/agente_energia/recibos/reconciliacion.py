"""Verificador aritmético determinista de un recibo: sin modelo de lenguaje, solo cuentas con tolerancia explícita.

Comprueba, por factura, que cantidad × precio ≈ importe, que la suma de los conceptos ≈ subtotal, que
subtotal + IGV ≈ total y que IGV ≈ tasa × subtotal; y en el recibo, que la energía en punta (y fuera de punta) no
supere a la total, que punta + fuera de punta ≈ total y que el «total a pagar» de cada moneda sume los totales de
sus facturas. Lo que no se puede comprobar por falta de campos se declara en `comprobaciones_omitidas`.

Una discrepancia es un hecho («la cifra X figura como A y la cuenta da B»), no un veredicto sobre quién se
equivocó: puede ser un error de lectura, pero también una incoherencia del propio recibo (por ejemplo un precio
impreso que no cuadra con importe / cantidad porque la energía en punta lleva una prima).
"""

import math
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

from agente_energia.errores import ErrorDatos
from agente_energia.recibos.esquema import FAMILIA_DE_CAMPO, Concepto, Factura, Medida, Recibo
from agente_energia.recibos.unidades import (
    clasificar_unidad,
    denominador_de_precio,
    es_centimos,
    formatear_numero,
    normalizar_unidad,
)

Veredicto = Literal["validado", "con_discrepancias", "no_determinable"]
EPSILON = 1e-9  # solo absorbe el error de coma flotante; la tolerancia real es la de `Tolerancias`


@dataclass(frozen=True)
class Tolerancias:
    """Márgenes de redondeo y tasa de impuesto con los que se compara. Todos son configurables.

    - `redondeo`: una unidad del último decimal impreso de la moneda (0,01). Una relación aditiva con n términos
      admite (n + 1) / 2 veces esta cifra: cada término impreso puede estar redondeado en medio céntimo.
    - `relativa_producto`: fracción del importe que se tolera en cantidad × precio (0,5 %), porque el precio unitario
      se imprime con pocos decimales y su redondeo se arrastra al producto.
    - `relativa_energia`: fracción de la energía total que se tolera al comparar energías (0,1 %).
    - `redondeo_energia_kwh`: una unidad del último decimal impreso de la energía, en kWh (1 kWh si se imprime en
      MWh con tres decimales). Piso de la tolerancia al comparar energías, con la misma regla de (n + 1) / 2.
    - `tasa_igv`: tasa del impuesto sobre el subtotal (0,18; 0 para facturas exoneradas).
    """

    redondeo: float = 0.01
    relativa_producto: float = 0.005
    relativa_energia: float = 0.001
    redondeo_energia_kwh: float = 1.0
    tasa_igv: float = 0.18

    def __post_init__(self) -> None:
        for nombre in ("redondeo", "relativa_producto", "relativa_energia", "redondeo_energia_kwh"):
            valor = getattr(self, nombre)
            if not (math.isfinite(valor) and valor >= 0):
                raise self._invalida(nombre, valor, "un número finito mayor o igual que 0")
        if not (math.isfinite(self.tasa_igv) and 0 <= self.tasa_igv < 1):
            raise self._invalida("tasa_igv", self.tasa_igv, "una fracción entre 0 y 1 (0.18 para un 18 %)")

    @staticmethod
    def _invalida(nombre: str, valor: float, esperado: str) -> ErrorDatos:
        return ErrorDatos(
            f"ERROR: la tolerancia {nombre}={valor} no es válida.\n"
            "WHY: una tolerancia negativa o absurda haría fallar (o aprobar) todas las comprobaciones.\n"
            f"FIX: pasar {esperado}."
        )


class Discrepancia(BaseModel):
    """Una cifra que no cuadra: qué cifra, dónde, cuánto se esperaba, cuánto se encontró y la diferencia."""

    model_config = ConfigDict(frozen=True)

    comprobacion: str
    ubicacion: str
    cifra: str
    esperado: float
    encontrado: float
    diferencia: float  # encontrado - esperado
    descripcion: str


class ResultadoReconciliacion(BaseModel):
    """Veredicto de la reconciliación, con lo que no cuadra y lo que no se pudo comprobar."""

    model_config = ConfigDict(frozen=True)

    veredicto: Veredicto
    discrepancias: tuple[Discrepancia, ...]
    comprobaciones_realizadas: int
    comprobaciones_omitidas: tuple[str, ...]


@dataclass(frozen=True)
class _Salida:
    """Acumulador inmutable: sumar dos salidas da una nueva."""

    realizadas: int = 0
    discrepancias: tuple[Discrepancia, ...] = ()
    omitidas: tuple[str, ...] = ()
    facturas_sin_comprobar: int = 0

    def __add__(self, otra: "_Salida") -> "_Salida":
        return _Salida(
            self.realizadas + otra.realizadas,
            self.discrepancias + otra.discrepancias,
            self.omitidas + otra.omitidas,
            self.facturas_sin_comprobar + otra.facturas_sin_comprobar,
        )


def _omitida(texto: str) -> _Salida:
    return _Salida(omitidas=(texto,))


def _faltan(**campos: object) -> list[str]:
    return [nombre.replace("_", " ") for nombre, valor in campos.items() if valor is None]


def _tolerancia_aditiva(tol: Tolerancias, terminos: int) -> float:
    return tol.redondeo * (terminos + 1) / 2


def _tolerancia_energia(tol: Tolerancias, total_kwh: float, terminos: int) -> float:
    return max(tol.relativa_energia * abs(total_kwh), tol.redondeo_energia_kwh * (terminos + 1) / 2)


def _comparar(
    comprobacion: str,
    ubicacion: str,
    cifra: str,
    esperado: float,
    encontrado: float,
    tolerancia: float,
    como_se_calcula: str,
    *,
    solo_exceso: bool = False,
) -> _Salida:
    """Compara una cifra con lo que da la cuenta. Con `solo_exceso` solo cuenta que se pase de lo esperado."""
    diferencia = encontrado - esperado
    desvio = diferencia if solo_exceso else abs(diferencia)
    if desvio <= tolerancia + EPSILON:
        return _Salida(realizadas=1)
    descripcion = (
        f"En {ubicacion}, {cifra} figura como {formatear_numero(encontrado, 4)} y {como_se_calcula} da "
        f"{formatear_numero(esperado, 4)} (diferencia {diferencia:+.4f}; tolerancia {formatear_numero(tolerancia, 4)})."
    )
    hallazgo = Discrepancia(
        comprobacion=comprobacion,
        ubicacion=ubicacion,
        cifra=cifra,
        esperado=esperado,
        encontrado=encontrado,
        diferencia=diferencia,
        descripcion=descripcion,
    )
    return _Salida(realizadas=1, discrepancias=(hallazgo,))


# ------------------------------------------------------------------------------------ por factura


def _factor_producto(concepto: Concepto) -> float | None:
    """Cuánto multiplicar cantidad × precio para llevarlo a la moneda del importe.

    None si las unidades no se pueden comparar: son de familias distintas, o una se reconoce y la otra, impresa,
    no, o ninguna se reconoce y no coinciden por escrito. Si un lado no imprime unidad se supone la del otro.
    """
    denominador = denominador_de_precio(concepto.unidad_precio)
    cantidad, precio = clasificar_unidad(concepto.unidad), clasificar_unidad(denominador)
    impresa_cantidad, impresa_precio = normalizar_unidad(concepto.unidad), normalizar_unidad(denominador)
    factor = 1.0
    if cantidad and precio:
        if cantidad[0] != precio[0]:
            return None
        factor = cantidad[1] / precio[1]  # cantidad en MWh con precio por kWh: x 1000
    elif impresa_cantidad and impresa_precio and impresa_cantidad != impresa_precio:
        return None
    return factor / 100 if es_centimos(concepto.unidad_precio) else factor


def _producto(ubicacion: str, concepto: Concepto, tol: Tolerancias) -> _Salida:
    if concepto.cantidad is None and concepto.precio_unitario is None:
        return _Salida()  # cargos fijos y similares: no hay producto que comprobar
    lugar = f"{ubicacion} / concepto «{concepto.descripcion}»"
    faltantes = _faltan(cantidad=concepto.cantidad, precio_unitario=concepto.precio_unitario)
    if faltantes:
        return _omitida(f"{lugar}: cantidad × precio (falta: {', '.join(faltantes)})")
    factor = _factor_producto(concepto)
    if factor is None:
        return _omitida(
            f"{lugar}: cantidad × precio (unidades no comparables: «{concepto.unidad}» y «{concepto.unidad_precio}»)"
        )
    esperado = concepto.cantidad * concepto.precio_unitario * factor
    tolerancia = max(tol.redondeo, tol.relativa_producto * max(abs(esperado), abs(concepto.importe)))
    return _comparar(
        "cantidad_por_precio", lugar, "importe", esperado, concepto.importe, tolerancia, "cantidad × precio unitario"
    )


def _suma_conceptos(ubicacion: str, factura: Factura, tol: Tolerancias) -> _Salida:
    faltantes = _faltan(subtotal=factura.subtotal) + ([] if factura.conceptos else ["conceptos"])
    if faltantes:
        return _omitida(f"{ubicacion}: suma de conceptos = subtotal (falta: {', '.join(faltantes)})")
    esperado = math.fsum(c.importe for c in factura.conceptos)
    return _comparar(
        "suma_conceptos",
        ubicacion,
        "subtotal",
        esperado,
        factura.subtotal,
        _tolerancia_aditiva(tol, len(factura.conceptos)),
        "la suma de los importes de sus conceptos",
    )


def _subtotal_mas_igv(ubicacion: str, factura: Factura, tol: Tolerancias) -> _Salida:
    faltantes = _faltan(subtotal=factura.subtotal, igv=factura.igv, total=factura.total)
    if faltantes:
        return _omitida(f"{ubicacion}: subtotal + IGV = total (falta: {', '.join(faltantes)})")
    return _comparar(
        "subtotal_mas_igv",
        ubicacion,
        "total",
        factura.subtotal + factura.igv,
        factura.total,
        _tolerancia_aditiva(tol, 2),
        "subtotal + IGV",
    )


def _igv_sobre_base(ubicacion: str, factura: Factura, tol: Tolerancias) -> _Salida:
    faltantes = _faltan(subtotal=factura.subtotal, igv=factura.igv)
    if faltantes:
        return _omitida(f"{ubicacion}: IGV = tasa × subtotal (falta: {', '.join(faltantes)})")
    return _comparar(
        "igv_sobre_base",
        ubicacion,
        "igv",
        tol.tasa_igv * factura.subtotal,
        factura.igv,
        _tolerancia_aditiva(tol, 1),
        f"la tasa de IGV de {formatear_numero(tol.tasa_igv * 100, 2)} % sobre el subtotal",
    )


def _total_vs_conceptos(ubicacion: str, factura: Factura, tol: Tolerancias) -> _Salida:
    """Sin subtotal impreso, el total se contrasta con la suma de los conceptos más el IGV."""
    if factura.subtotal is not None:
        return _Salida()  # lo cubre «subtotal + IGV = total»
    faltantes = _faltan(igv=factura.igv, total=factura.total) + ([] if factura.conceptos else ["conceptos"])
    if faltantes:
        return _omitida(f"{ubicacion}: suma de conceptos + IGV = total (falta: {', '.join(faltantes)})")
    return _comparar(
        "total_vs_conceptos",
        ubicacion,
        "total",
        math.fsum(c.importe for c in factura.conceptos) + factura.igv,
        factura.total,
        _tolerancia_aditiva(tol, len(factura.conceptos) + 1),
        "la suma de los conceptos más el IGV",
    )


def _cifras_sin_contrastar(factura: Factura, comprobaciones: dict[str, tuple[_Salida, set[str]]]) -> list[str]:
    """Subtotal, IGV o total impresos que ninguna comprobación realizada de la factura llegó a contrastar."""
    cubiertas = set().union(*(cifras for hecha, cifras in comprobaciones.values() if hecha.realizadas))
    presentes = [n for n in ("subtotal", "igv", "total") if getattr(factura, n) is not None]
    return [n for n in presentes if n not in cubiertas]


def _verificar_factura(indice: int, factura: Factura, tol: Tolerancias) -> _Salida:
    ubicacion = f"factura {indice} ({factura.moneda})"
    productos = _Salida()
    for concepto in factura.conceptos:
        productos += _producto(ubicacion, concepto, tol)
    agregados = {
        "suma_conceptos": (_suma_conceptos(ubicacion, factura, tol), {"subtotal"}),
        "subtotal_mas_igv": (_subtotal_mas_igv(ubicacion, factura, tol), {"subtotal", "igv", "total"}),
        "igv_sobre_base": (_igv_sobre_base(ubicacion, factura, tol), {"subtotal", "igv"}),
        "total_vs_conceptos": (_total_vs_conceptos(ubicacion, factura, tol), {"igv", "total"}),
    }
    salida = productos
    for hecha, _ in agregados.values():
        salida += hecha
    sin_contrastar = _cifras_sin_contrastar(factura, agregados)
    if sin_contrastar:
        salida += _omitida(f"{ubicacion}: {', '.join(sin_contrastar)} sin contrastar (ninguna comprobación lo cubre)")
    if sin_contrastar or salida.realizadas == 0:
        salida += _Salida(facturas_sin_comprobar=1)
    return salida


# ------------------------------------------------------------------------------------ del recibo


def _kwh(medida: Medida) -> float:
    return medida.valor * clasificar_unidad(medida.unidad)[1]  # la unidad ya se validó en el esquema


def _no_supera_la_total(campo: str, medida: Medida | None, total: Medida | None, tol: Tolerancias) -> _Salida:
    faltantes = _faltan(**{campo: medida, "energia_activa_total": total})
    if faltantes:
        return _omitida(f"{campo} <= energia_activa_total (falta: {', '.join(faltantes)})")
    limite = _kwh(total)
    return _comparar(
        f"{campo}_vs_total",
        campo,
        "valor (kWh)",
        limite,
        _kwh(medida),
        _tolerancia_energia(tol, limite, 1),
        "la energía total",
        solo_exceso=True,
    )


def _punta_mas_fuera_de_punta(recibo: Recibo, tol: Tolerancias) -> _Salida:
    punta, fuera, total = recibo.energia_punta, recibo.energia_fuera_punta, recibo.energia_activa_total
    faltantes = _faltan(energia_punta=punta, energia_fuera_punta=fuera, energia_activa_total=total)
    if faltantes:
        return _omitida(f"energía en punta + fuera de punta = total (falta: {', '.join(faltantes)})")
    return _comparar(
        "energia_punta_mas_fuera_punta",
        "energia_activa_total",
        "valor (kWh)",
        _kwh(punta) + _kwh(fuera),
        _kwh(total),
        _tolerancia_energia(tol, _kwh(total), 2),
        "la energía en punta más la de fuera de punta",
    )


def _energia(recibo: Recibo, tol: Tolerancias) -> _Salida:
    total = recibo.energia_activa_total
    return (
        _no_supera_la_total("energia_punta", recibo.energia_punta, total, tol)
        + _no_supera_la_total("energia_fuera_punta", recibo.energia_fuera_punta, total, tol)
        + _punta_mas_fuera_de_punta(recibo, tol)
    )


def _total_a_pagar(recibo: Recibo, tol: Tolerancias) -> _Salida:
    salida = _Salida()
    for pagar in recibo.totales_a_pagar:
        lugar = f"total a pagar en {pagar.moneda}"
        numeradas = [(i, f) for i, f in enumerate(recibo.facturas, start=1) if f.moneda == pagar.moneda]
        sin_total = [str(i) for i, f in numeradas if f.total is None]
        if not numeradas:
            salida += _omitida(f"{lugar}: no hay facturas en esa moneda")
        elif sin_total:
            salida += _omitida(f"{lugar}: falta el total de la factura {', '.join(sin_total)}")
        else:
            esperado = math.fsum(f.total for _, f in numeradas)
            salida += _comparar(
                "total_a_pagar",
                lugar,
                "importe",
                esperado,
                pagar.importe,
                _tolerancia_aditiva(tol, len(numeradas)),
                "la suma de los totales de sus facturas",
            )
    return salida


def _magnitudes_negativas(recibo: Recibo) -> _Salida:
    """Una energía, demanda o reactiva negativa no existe en un recibo: se señala (no cuenta como comprobación)."""
    hallazgos = []
    for campo in FAMILIA_DE_CAMPO:
        medida: Medida | None = getattr(recibo, campo)
        if medida is not None and medida.valor < 0:
            hallazgos.append(
                Discrepancia(
                    comprobacion="magnitud_negativa",
                    ubicacion=campo,
                    cifra="valor",
                    esperado=0.0,
                    encontrado=medida.valor,
                    diferencia=medida.valor,
                    descripcion=f"En {campo}, el valor figura como {formatear_numero(medida.valor, 4)}, negativo.",
                )
            )
    return _Salida(discrepancias=tuple(hallazgos))


def _veredicto(salida: _Salida) -> Veredicto:
    if salida.discrepancias:
        return "con_discrepancias"
    if salida.realizadas == 0 or salida.facturas_sin_comprobar:
        return "no_determinable"
    return "validado"


def verificar_recibo(recibo: Recibo, tolerancias: Tolerancias | None = None) -> ResultadoReconciliacion:
    """Reconcilia aritméticamente un recibo y da un veredicto.

    - `validado`: todo lo que se pudo comprobar cuadra, y cada factura tuvo al menos una comprobación.
    - `con_discrepancias`: alguna cifra no cuadra (ver `discrepancias`; son hechos, no culpas).
    - `no_determinable`: faltan campos para comprobar (no hubo ninguna comprobación, o alguna factura no pudo
      comprobarse); `comprobaciones_omitidas` dice qué faltó.
    """
    tol = tolerancias or Tolerancias()
    salida = _Salida()
    for indice, factura in enumerate(recibo.facturas, start=1):
        salida += _verificar_factura(indice, factura, tol)
    salida += _energia(recibo, tol) + _total_a_pagar(recibo, tol) + _magnitudes_negativas(recibo)
    return ResultadoReconciliacion(
        veredicto=_veredicto(salida),
        discrepancias=salida.discrepancias,
        comprobaciones_realizadas=salida.realizadas,
        comprobaciones_omitidas=salida.omitidas,
    )
