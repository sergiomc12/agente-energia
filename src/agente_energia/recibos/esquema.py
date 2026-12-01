"""Esquema genérico de un recibo de electricidad (modelos inmutables, validados con pydantic).

No sigue la plantilla de ninguna distribuidora: un recibo trae una o varias facturas (cada una con su moneda,
sus conceptos y sus totales) y, aparte, magnitudes de interés con su unidad. Todo lo que el texto no diga queda
en `None`: sin dato no se inventa. El modelo de lenguaje solo transcribe a este esquema; la aritmética y la
conversión de unidades las hace código determinista.
"""

from collections.abc import Sequence
from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agente_energia.errores import ErrorDatos
from agente_energia.recibos.unidades import (
    UNIDAD_BASE,
    UNIDADES_ACEPTADAS,
    Familia,
    clasificar_unidad,
    formatear_numero,
)

if TYPE_CHECKING:
    import pandas as pd

# un recibo no trae cifras de más de un billón: con 1e308 la suma de dos importes se desbordaba
Numero = Annotated[float, Field(allow_inf_nan=False, ge=-1e12, le=1e12)]
MAX_CONCEPTOS_POR_FACTURA = 500  # un recibo trae decenas de líneas; cientos de miles es un archivo hostil

ALIAS_DE_MONEDA = {
    "us$": "USD",
    "usd": "USD",
    "s/": "PEN",
    "s/.": "PEN",
    "pen": "PEN",
    "soles": "PEN",
    "€": "EUR",
    "eur": "EUR",
}

# Campo de `Recibo` -> familia de unidades que se espera en él
FAMILIA_DE_CAMPO: dict[str, Familia] = {
    "energia_activa_total": "energia",
    "energia_punta": "energia",
    "energia_fuera_punta": "energia",
    "demanda_maxima": "potencia",
    "demanda_facturada_punta": "potencia",
    "exceso_reactiva_inductiva": "reactiva",
}


def _normalizar_moneda(moneda: str) -> str:
    """«US$» -> USD, «S/.» -> PEN, «€» -> EUR; una moneda desconocida se conserva en mayúsculas."""
    limpia = moneda.strip()
    if not limpia:
        raise ValueError("la moneda no puede estar vacía")
    return ALIAS_DE_MONEDA.get(limpia.lower(), limpia.upper())


class _Modelo(BaseModel):
    """Base común: inmutable, y los campos que el modelo de lenguaje añada de más se ignoran."""

    model_config = ConfigDict(frozen=True, extra="ignore")


class Medida(_Modelo):
    """Una cifra con su unidad tal como figura en el recibo (por ejemplo 100 MWh)."""

    valor: Numero
    unidad: str = Field(min_length=1, description="Unidad impresa junto a la cifra, sin convertir (kWh, MWh, kW...)")

    @field_validator("unidad")
    @classmethod
    def _unidad_sin_bordes(cls, unidad: str) -> str:
        limpia = unidad.strip()
        if not limpia:
            raise ValueError("la unidad no puede estar vacía")
        return limpia


class Concepto(_Modelo):
    """Una línea facturada: descripción, cantidad y precio unitario si los trae, e importe."""

    descripcion: str = Field(min_length=1, description="Texto de la línea, tal como figura")
    cantidad: Numero | None = Field(default=None, description="Cantidad facturada, o null si la línea no la trae")
    unidad: str | None = Field(default=None, description="Unidad de la cantidad, tal como figura, o null")
    precio_unitario: Numero | None = Field(default=None, description="Precio unitario impreso, o null")
    unidad_precio: str | None = Field(default=None, description="Unidad del precio (US$/MWh, ctm. S/./kWh...), o null")
    importe: Numero = Field(description="Importe facturado de la línea, tal como figura")


class Factura(_Modelo):
    """Una factura dentro del recibo, con su propia moneda (un recibo puede traer varias)."""

    moneda: str = Field(min_length=1, description="Código de moneda: USD para US$, PEN para S/, EUR para euros")
    conceptos: tuple[Concepto, ...] = Field(
        default=(),
        max_length=MAX_CONCEPTOS_POR_FACTURA,
        description="Líneas de detalle; sin subtotales, IGV ni totales, que van en sus campos",
    )
    subtotal: Numero | None = Field(default=None, description="Subtotal de la factura (antes del IGV), o null")
    igv: Numero | None = Field(default=None, description="Importe del IGV (o impuesto equivalente), o null")
    total: Numero | None = Field(default=None, description="Total de la factura (con IGV), o null")

    _moneda_normalizada = field_validator("moneda")(_normalizar_moneda)


class TotalAPagar(_Modelo):
    """El «total a pagar» de una moneda, que suele sumar los totales de varias facturas."""

    moneda: str = Field(min_length=1, description="Código de moneda: USD, PEN, EUR...")
    importe: Numero

    _moneda_normalizada = field_validator("moneda")(_normalizar_moneda)


class Periodo(_Modelo):
    """Mes y año que cubre el recibo."""

    mes: int = Field(ge=1, le=12, description="Número del mes (1 a 12)")
    anio: int = Field(ge=1990, le=2100, description="Año con cuatro cifras")


class EnergiaMensual(_Modelo):
    """Energía activa del mes en kWh, con constancia de la conversión de unidad para poder auditarla."""

    periodo: str | None = Field(description="AAAA-MM, o None si el recibo no dice su periodo")
    kwh: float
    valor_original: float
    unidad_original: str
    factor_conversion: float
    nota: str


class Recibo(_Modelo):
    """Lo que dice un recibo, en un formato común a cualquier distribuidora."""

    periodo: Periodo | None = Field(default=None, description="Mes y año del recibo, o null")
    facturas: tuple[Factura, ...] = Field(min_length=1, description="Una entrada por cada factura del recibo")
    energia_activa_total: Medida | None = Field(default=None, description="Energía activa del mes (kWh o MWh), o null")
    energia_punta: Medida | None = Field(default=None, description="Energía activa en hora punta, o null")
    energia_fuera_punta: Medida | None = Field(default=None, description="Energía activa fuera de punta, o null")
    demanda_maxima: Medida | None = Field(default=None, description="Demanda máxima del mes (kW), o null")
    demanda_facturada_punta: Medida | None = Field(default=None, description="Demanda facturada en punta (kW), o null")
    exceso_reactiva_inductiva: Medida | None = Field(
        default=None, description="Exceso de energía reactiva inductiva (kVArh), o null"
    )
    precio_exceso_reactiva: Medida | None = Field(
        default=None, description="Precio del exceso de reactiva, con su unidad de precio, o null"
    )
    totales_a_pagar: tuple[TotalAPagar, ...] = Field(default=(), description="«Total a pagar» por moneda, si figura")

    @model_validator(mode="after")
    def _unidades_coherentes(self) -> "Recibo":
        """Una energía debe venir en unidades de energía, una demanda en unidades de potencia..."""
        for campo, familia in FAMILIA_DE_CAMPO.items():
            medida: Medida | None = getattr(self, campo)
            if medida is None:
                continue
            clasificada = clasificar_unidad(medida.unidad)
            if clasificada is None or clasificada[0] != familia:
                raise ValueError(
                    f"{campo}: la unidad «{medida.unidad}» no es de {familia}; usar la que figura en el recibo "
                    f"({UNIDADES_ACEPTADAS[familia]})"
                )
        return self

    def energia_mensual_kwh(self) -> EnergiaMensual | None:
        """Energía activa total del mes en kWh y la conversión aplicada; None si el recibo no la trae.

        Es la cifra que consume `herramientas.conciliacion.conciliar` como referencia. El periodo es None si el
        recibo no lo dice (nunca se adivina).
        """
        medida = self.energia_activa_total
        if medida is None:
            return None
        clasificada = clasificar_unidad(medida.unidad)
        if clasificada is None:  # solo si alguien construyó el modelo sin validarlo
            raise ErrorDatos(
                f"ERROR: la unidad «{medida.unidad}» de la energía total no se reconoce.\n"
                "WHY: sin la unidad no se puede llevar la energía a kWh ni compararla con los medidores.\n"
                f"FIX: usar una de {UNIDADES_ACEPTADAS['energia']}."
            )
        familia, factor = clasificada
        periodo = f"{self.periodo.anio:04d}-{self.periodo.mes:02d}" if self.periodo else None
        base = UNIDAD_BASE[familia]
        if factor == 1.0:
            nota = f"{formatear_numero(medida.valor)} {medida.unidad}: ya viene en {base}, sin conversión."
        else:
            nota = (
                f"{formatear_numero(medida.valor)} {medida.unidad} x {formatear_numero(factor)} = "
                f"{formatear_numero(medida.valor * factor)} {base}."
            )
        return EnergiaMensual(
            periodo=periodo,
            kwh=medida.valor * factor,
            valor_original=medida.valor,
            unidad_original=medida.unidad,
            factor_conversion=factor,
            nota=nota,
        )


def serie_energia_kwh(recibos: Sequence[Recibo]) -> "pd.Series":
    """Energía mensual en kWh de varios recibos como `pd.Series` indexada por mes (`Period`), lista para `conciliar`.

    Los recibos sin energía se omiten (`conciliar` avisa de los meses que falten). Un recibo con energía pero sin
    periodo, o dos recibos del mismo mes, dan un `ErrorDatos`: no se puede decidir a qué mes pertenece la cifra.

    No mira el veredicto de la extracción: quien llame decide qué recibos pasan (por ejemplo, descartar los que
    tengan cifras o unidades no citadas, que son los que pueden traer una energía inventada o convertida).
    """
    import pandas as pd  # import tardío: el esquema no necesita pandas salvo para este adaptador

    energias = [e for e in (r.energia_mensual_kwh() for r in recibos) if e is not None]
    if any(e.periodo is None for e in energias):
        raise ErrorDatos(
            "ERROR: un recibo trae energía pero no dice a qué mes corresponde.\n"
            "WHY: sin periodo la energía no se puede alinear con los medidores ni con otros recibos.\n"
            "FIX: revisar el texto del recibo o completar el periodo antes de conciliar."
        )
    periodos = [e.periodo for e in energias]
    repetidos = sorted({p for p in periodos if periodos.count(p) > 1})
    if repetidos:
        raise ErrorDatos(
            f"ERROR: hay más de un recibo para el mes {', '.join(repetidos)}.\n"
            "WHY: la conciliación necesita una sola cifra de factura por mes.\n"
            "FIX: pasar un recibo por mes (o decidir cuál es el vigente si hay una refacturación)."
        )
    ordenadas = sorted(energias, key=lambda e: e.periodo)
    indice = pd.PeriodIndex([e.periodo for e in ordenadas], freq="M")
    return pd.Series([e.kwh for e in ordenadas], index=indice, dtype=float, name="energia_kwh")
