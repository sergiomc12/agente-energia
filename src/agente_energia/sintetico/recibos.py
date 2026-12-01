"""Recibos de electricidad INVENTADOS, de varios meses seguidos y con verdad conocida.

Sirven para probar y demostrar el modo sin mediciones (solo recibos) sin datos de ningún cliente: cada recibo cuadra
aritméticamente, y lo que se inyecta (un mes de consumo disparado, un salto de precio, un exceso de reactiva sostenido,
un recibo con el total mal sumado) queda anotado en la verdad para medir si el agente lo encuentra. Todas las cifras
y precios son ficticios.
"""

import calendar
import random
from dataclasses import dataclass
from typing import Literal

from agente_energia.errores import ErrorDatos
from agente_energia.recibos.esquema import Recibo

TASA_IGV = 0.18
KWH_DIARIOS = 2_000.0  # energía diaria de un local mediano
RUIDO_DIARIO = 0.03  # variación normal de un mes a otro
PCT_EN_PUNTA = 0.22
DEMANDA_MAXIMA_KW = 140.0
SALTO_DE_CONSUMO = 1.45  # un mes con 45 % más energía (el criterio del reto es 30 %)
FACTOR_DE_PRECIO_ALTO = 2.5
EXCESO_REACTIVA_KVARH = 7_000.0
PRECIO_PUNTA, PRECIO_FUERA_DE_PUNTA = 0.52, 0.31  # S/ por kWh (USD: 0,12 y 0,07)
PRECIO_USD_PUNTA, PRECIO_USD_FUERA_DE_PUNTA = 0.12, 0.07
PRECIO_REACTIVA = 0.05  # S/ por kvarh
PRECIO_POTENCIA_SOLES_KW = 38.0
SUMA_EQUIVOCADA = 750.0  # lo que el recibo con error suma de más


@dataclass(frozen=True)
class ConfigRecibos:
    meses: int = 6
    anio: int = 2026
    mes_inicial: int = 1
    semilla: int = 3
    moneda_energia: Literal["PEN", "USD"] = "PEN"  # con USD la energía va en dólares y el resto en soles
    mes_con_salto: int | None = None  # índice (desde 0) del mes con el consumo disparado
    salto_de_consumo: float = SALTO_DE_CONSUMO  # factor de ese mes (1,45 = 45 % más energía)
    mes_con_precio_alto: int | None = None  # índice del mes con el precio de la energía multiplicado
    mes_con_error: int | None = None  # índice del recibo cuyo total no cuadra
    reactiva_desde: int | None = None  # índice desde el cual se cobra exceso de reactiva
    con_reactiva: bool = True  # si False, ningún recibo trae la línea de reactiva


@dataclass(frozen=True)
class VerdadRecibos:
    """Lo inyectado: (tipo de hallazgo, mes AAAA-MM o None si es del suministro entero)."""

    eventos: tuple[tuple[str, str | None], ...]


def _mes_de(config: ConfigRecibos, indice: int) -> tuple[int, int]:
    total = (config.mes_inicial - 1) + indice
    return config.anio + total // 12, total % 12 + 1


def _validar(config: ConfigRecibos) -> None:
    for campo in ("mes_con_salto", "mes_con_precio_alto", "mes_con_error", "reactiva_desde"):
        indice = getattr(config, campo)
        minimo = 1 if campo in ("mes_con_salto", "mes_con_precio_alto") else 0  # sin mes anterior no hay salto
        if indice is not None and not minimo <= indice < config.meses:
            raise ErrorDatos(
                f"ERROR: {campo}={indice} no es un mes de los {config.meses} generados.\n"
                "WHY: un evento fuera del rango no aparecería en ningún recibo y la verdad quedaría falsa.\n"
                f"FIX: usar un índice entre {minimo} y {config.meses - 1}."
            )
    if config.meses < 2 or not 1 <= config.mes_inicial <= 12:
        raise ErrorDatos(
            "ERROR: hacen falta al menos 2 meses y un mes inicial entre 1 y 12.\n"
            "WHY: sin dos meses seguidos no hay con qué comparar.\n"
            "FIX: pasar meses >= 2 y mes_inicial entre 1 y 12."
        )


def _linea(descripcion: str, cantidad: float, unidad: str, precio: float, unidad_precio: str) -> dict:
    return {
        "descripcion": descripcion,
        "cantidad": round(cantidad, 3),
        "unidad": unidad,
        "precio_unitario": precio,
        "unidad_precio": unidad_precio,
        "importe": round(round(cantidad, 3) * precio, 2),
    }


def _factura(moneda: str, conceptos: list[dict]) -> dict:
    subtotal = round(sum(c["importe"] for c in conceptos), 2)
    igv = round(TASA_IGV * subtotal, 2)
    return {
        "moneda": moneda,
        "conceptos": conceptos,
        "subtotal": subtotal,
        "igv": igv,
        "total": round(subtotal + igv, 2),
    }


def _recibo(config: ConfigRecibos, indice: int, rng: random.Random) -> dict:
    anio, mes = _mes_de(config, indice)
    dias = calendar.monthrange(anio, mes)[1]
    kwh_dia = KWH_DIARIOS * (1 + rng.uniform(-RUIDO_DIARIO, RUIDO_DIARIO))
    if indice == config.mes_con_salto:
        kwh_dia *= config.salto_de_consumo
    kwh = round(kwh_dia * dias)
    punta = round(kwh * PCT_EN_PUNTA)
    fuera = kwh - punta
    en_dolares = config.moneda_energia == "USD"
    p_punta, p_fuera = (
        (PRECIO_USD_PUNTA, PRECIO_USD_FUERA_DE_PUNTA) if en_dolares else (PRECIO_PUNTA, PRECIO_FUERA_DE_PUNTA)
    )
    if indice == config.mes_con_precio_alto:
        p_punta, p_fuera = round(p_punta * FACTOR_DE_PRECIO_ALTO, 4), round(p_fuera * FACTOR_DE_PRECIO_ALTO, 4)
    moneda = config.moneda_energia
    unidad_precio = f"{'US$' if en_dolares else 'S/.'}/kWh"
    energia = [
        _linea("Energía activa en hora punta", punta, "kWh", p_punta, unidad_precio),
        _linea("Energía activa fuera de punta", fuera, "kWh", p_fuera, unidad_precio),
    ]
    demanda = round(DEMANDA_MAXIMA_KW * (1 + rng.uniform(-0.02, 0.02)), 2)
    cargos = [_linea("Potencia en hora punta", demanda, "kW", PRECIO_POTENCIA_SOLES_KW, "S/./kW")]
    reactiva_kvarh = 0.0
    if config.con_reactiva and config.reactiva_desde is not None and indice >= config.reactiva_desde:
        reactiva_kvarh = round(EXCESO_REACTIVA_KVARH * (1 + rng.uniform(-0.05, 0.05)), 1)
        cargos.append(
            _linea("Exceso de energía reactiva inductiva", reactiva_kvarh, "kVArh", PRECIO_REACTIVA, "S/./kVarh")
        )
    facturas = (
        [_factura(moneda, [*energia, *cargos])]
        if not en_dolares
        else [_factura("USD", energia), _factura("PEN", cargos)]
    )
    totales: dict[str, float] = {}
    for f in facturas:
        totales[f["moneda"]] = round(totales.get(f["moneda"], 0.0) + f["total"], 2)
    if indice == config.mes_con_error:
        facturas[0] = {
            **facturas[0],
            "total": round(facturas[0]["total"] + SUMA_EQUIVOCADA, 2),
        }  # no cuadra con el subtotal
    recibo = {
        "periodo": {"mes": mes, "anio": anio},
        "facturas": facturas,
        "energia_activa_total": {"valor": float(kwh), "unidad": "kWh"},
        "energia_punta": {"valor": float(punta), "unidad": "kWh"},
        "energia_fuera_punta": {"valor": float(fuera), "unidad": "kWh"},
        "demanda_maxima": {"valor": demanda, "unidad": "kW"},
        "demanda_facturada_punta": {"valor": demanda, "unidad": "kW"},
        "totales_a_pagar": [{"moneda": m, "importe": t} for m, t in totales.items()],
    }
    if reactiva_kvarh:
        recibo["exceso_reactiva_inductiva"] = {"valor": reactiva_kvarh, "unidad": "kVArh"}
        recibo["precio_exceso_reactiva"] = {"valor": PRECIO_REACTIVA, "unidad": "S/./kVarh"}
    return recibo


def _verdad(config: ConfigRecibos) -> VerdadRecibos:
    meses = [f"{a:04d}-{m:02d}" for a, m in (_mes_de(config, i) for i in range(config.meses))]
    eventos: list[tuple[str, str | None]] = []
    if config.mes_con_salto is not None:
        eventos.append(("consumo_mensual_atipico", meses[config.mes_con_salto]))
    if config.mes_con_precio_alto is not None:
        eventos.append(("precio_energia_atipico", meses[config.mes_con_precio_alto]))
    if config.mes_con_error is not None:
        eventos.append(("recibo_no_cuadra", meses[config.mes_con_error]))
    if config.con_reactiva and config.reactiva_desde is not None:
        eventos.append(("exceso_reactiva", None))
    return VerdadRecibos(tuple(eventos))


def recibos_sinteticos(config: ConfigRecibos | None = None) -> tuple[tuple[Recibo, ...], VerdadRecibos]:
    """Los recibos (uno por mes, en orden) y la verdad de lo que se inyectó."""
    config = config or ConfigRecibos()
    _validar(config)
    rng = random.Random(config.semilla)
    recibos = tuple(Recibo.model_validate(_recibo(config, i, rng)) for i in range(config.meses))
    return recibos, _verdad(config)
