"""De hallazgos a soles: tarifa validada, funciones de valor y estimación de ahorro por hallazgo.

Todo es código determinista: el modelo de lenguaje no calcula. Los precios NO se codifican aquí: salen del
recibo (F06) o los da el usuario; por eso `Tarifa` no trae ningún precio por defecto (solo el IGV, que es ley).

Convenciones:
- Los montos se devuelven en soles, con y sin IGV, sin redondear (formatear con `formato.soles_es`).
- Un hecho puntual NO se anualiza. Solo se proyecta a mes y año un evento recurrente (con su frecuencia) o en
  curso (con duración suficiente); si falta lo necesario, esa cifra queda en None, nunca se adivina.
- Un ahorro de demanda en hora punta solo se menciona cuando el pico pudo haber fijado el máximo del mes.

Contrato de evidencia con el detector de anomalías de consumo (herramientas/anomalias.py): sus hallazgos
traen `exceso_kwh` (energía sobre la base en todo el evento), `exceso_kw_max`, `duracion_h`, `kwh_en_punta`
(parte del exceso en hora punta), `z_robusto`, `base_kw` y `observado_kw`. Se leen con tolerancia: lo que falte
se declara «no determinable» o se valora como cota, y así se dice en los supuestos.
"""

import math
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from agente_energia.errores import ErrorDatos
from agente_energia.formato import numero_es
from agente_energia.modelos import Hallazgo, TipoHallazgo

HORAS_POR_MES = 730.5  # 8766 h al año entre 12
MESES_POR_ANIO = 12
DURACION_MIN_EN_CURSO_H = 24.0  # un evento en curso más corto no se proyecta: sería extrapolar horas a un mes
TOLERANCIA_MAXIMO_MES = 0.02  # un pico a menos de 2 % del máximo del mes pudo haberlo fijado
MESES_MIN_PERSISTENTE = 2  # un exceso de reactiva en al menos dos meses es persistente y se anualiza
MESES_COMPLETOS_ALTA = 3
Z_ALTA, Z_MEDIA = 5.0, 3.0
TIPOS_REACTIVA = ("exceso_reactiva", "banco_condensadores")
TIPOS_CONSUMO = ("consumo_nocturno", "pico_hora_punta", "desviacion_sostenida")
Confianza = Literal["alta", "media", "baja", "no_determinable"]
Evidencia = dict[str, float | int | str]

_TRADUCCION_ERRORES = {
    "missing": "falta el dato",
    "greater_than_equal": "debe ser mayor o igual que 0",
    "greater_than": "debe ser mayor que 0",
    "less_than": "debe ser menor que 1",
    "finite_number": "debe ser un número finito",
    "float_parsing": "debe ser un número",
    "float_type": "debe ser un número",
    "literal_error": "valor no permitido (usar PEN o USD)",
}


def _mensaje_de_validacion(error: ValidationError) -> str:
    detalles = []
    for e in error.errors():
        campo = ".".join(str(p) for p in e["loc"]) or "tarifa"
        motivo = _TRADUCCION_ERRORES.get(e["type"], str(e["msg"]).removeprefix("Value error, "))
        recibido = "" if e["type"] == "missing" else f" (se recibió {e.get('input')!r})"
        detalles.append(f"{campo}: {motivo}{recibido}")
    return (
        f"ERROR: tarifa inválida: {'; '.join(detalles)}.\n"
        "WHY: un precio negativo, ausente o no numérico invertiría el signo del ahorro o lo inventaría.\n"
        "FIX: tomar los cuatro precios del recibo (F06) o pedírselos al usuario, todos números >= 0 en soles por "
        "unidad (o en dólares con su tipo de cambio)."
    )


class Monto(BaseModel):
    """Dinero en soles, con y sin IGV."""

    model_config = ConfigDict(frozen=True)

    sin_igv: float
    con_igv: float


class Tarifa(BaseModel):
    """Precios que convierten energía, demanda y reactiva en dinero. Todos salen del recibo o del usuario.

    - `precio_kwh_punta` / `precio_kwh_fuera_punta`: precio de la energía por kWh.
    - `precio_kw_hp_mes`: precio de la demanda en hora punta por kW-mes (suma potencia + peaje principal).
    - `precio_kvarh`: precio de la energía reactiva en exceso por kvarh.
    - `moneda`: «PEN» (soles, por defecto) o «USD»; con «USD» hace falta `tipo_cambio` (soles por dólar).
      Con «PEN» el tipo de cambio no se usa.
    """

    model_config = ConfigDict(frozen=True)

    precio_kwh_punta: float = Field(ge=0, allow_inf_nan=False)
    precio_kwh_fuera_punta: float = Field(ge=0, allow_inf_nan=False)
    precio_kw_hp_mes: float = Field(ge=0, allow_inf_nan=False)
    precio_kvarh: float = Field(ge=0, allow_inf_nan=False)
    igv: float = Field(default=0.18, ge=0, lt=1, allow_inf_nan=False)
    moneda: Literal["PEN", "USD"] = "PEN"
    tipo_cambio: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    def __init__(self, **datos) -> None:
        try:
            super().__init__(**datos)
        except ValidationError as error:
            raise ErrorDatos(_mensaje_de_validacion(error)) from error

    @model_validator(mode="after")
    def _exigir_tipo_de_cambio(self) -> "Tarifa":
        if self.moneda == "USD" and self.tipo_cambio is None:
            raise ValueError("tipo_cambio: con precios en USD hace falta el tipo de cambio (soles por dólar)")
        return self

    @property
    def factor_a_soles(self) -> float:
        return 1.0 if self.moneda == "PEN" else float(self.tipo_cambio or 1.0)


class EstimacionAhorro(BaseModel):
    """Ahorro estimado de un hallazgo, con sus supuestos y la evidencia que se leyó.

    `soles_evento`: lo que vale el hecho observado. `soles_mes` y `soles_anio`: solo si el evento es recurrente
    o está en curso (`anualizado`). `soles_demanda_mes`: cota superior del ahorro por demanda en hora punta, solo
    para un pico que pudo fijar el máximo del mes. Cada cifra que no se pudo determinar queda en None.
    """

    model_config = ConfigDict(frozen=True)

    tipo: TipoHallazgo
    punto: str
    confianza: Confianza
    soles_evento: Monto | None = None
    soles_mes: Monto | None = None
    soles_anio: Monto | None = None
    soles_demanda_mes: Monto | None = None
    anualizado: bool = False
    supuestos: list[str] = Field(default_factory=list)
    evidencia_usada: Evidencia = Field(default_factory=dict)


# ---------- validación y valor ----------


def _exigir_tarifa(tarifa: object) -> Tarifa:
    if not isinstance(tarifa, Tarifa):
        raise ErrorDatos(
            f"ERROR: se esperaba una Tarifa y llegó {type(tarifa).__name__}.\n"
            "WHY: sin los precios validados no se puede convertir energía en dinero.\n"
            "FIX: construir la tarifa con Tarifa(precio_kwh_punta=..., precio_kwh_fuera_punta=..., "
            "precio_kw_hp_mes=..., precio_kvarh=...) con datos del recibo."
        )
    return tarifa


def _exigir_cantidad(valor: float, nombre: str, unidad: str) -> float:
    if isinstance(valor, bool) or not isinstance(valor, int | float) or not math.isfinite(valor) or valor < 0:
        raise ErrorDatos(
            f"ERROR: {nombre} debe ser un número finito mayor o igual que 0 {unidad} y llegó {valor!r}.\n"
            "WHY: una cantidad negativa o no numérica produciría un ahorro con el signo cambiado.\n"
            f"FIX: pasar {nombre} calculado por las herramientas de energía (no a mano)."
        )
    return float(valor)


def _monto(soles_sin_igv: float, tarifa: Tarifa) -> Monto:
    return Monto(sin_igv=soles_sin_igv, con_igv=soles_sin_igv * (1 + tarifa.igv))


def _soles_energia(kwh_punta: float, kwh_fuera: float, tarifa: Tarifa) -> float:
    energia = kwh_punta * tarifa.precio_kwh_punta + kwh_fuera * tarifa.precio_kwh_fuera_punta
    return energia * tarifa.factor_a_soles


def valor_energia(kwh_punta: float, kwh_fuera: float, tarifa: Tarifa) -> Monto:
    """Valor en soles de una energía repartida entre hora punta y fuera de punta."""
    _exigir_tarifa(tarifa)
    punta = _exigir_cantidad(kwh_punta, "kwh_punta", "kWh")
    fuera = _exigir_cantidad(kwh_fuera, "kwh_fuera", "kWh")
    return _monto(_soles_energia(punta, fuera, tarifa), tarifa)


def valor_recorte_demanda_hp(kw: float, tarifa: Tarifa) -> Monto:
    """Valor mensual de recortar `kw` de la demanda en hora punta (potencia + peaje principal)."""
    _exigir_tarifa(tarifa)
    kw = _exigir_cantidad(kw, "kw", "kW")
    return _monto(kw * tarifa.precio_kw_hp_mes * tarifa.factor_a_soles, tarifa)


def valor_exceso_reactiva(kvarh: float, tarifa: Tarifa) -> Monto:
    """Valor de cobrar (o evitar cobrar) `kvarh` de energía reactiva en exceso."""
    _exigir_tarifa(tarifa)
    kvarh = _exigir_cantidad(kvarh, "kvarh", "kvarh")
    return _monto(kvarh * tarifa.precio_kvarh * tarifa.factor_a_soles, tarifa)


def ahorro_mover_de_punta_a_fuera(kwh_mes: float, tarifa: Tarifa) -> Monto:
    """Ahorro mensual de pasar `kwh_mes` de hora punta a fuera de punta: la diferencia de precios.

    Es negativo si la tarifa dada cobra la hora punta más barata que fuera de punta.
    """
    _exigir_tarifa(tarifa)
    kwh_mes = _exigir_cantidad(kwh_mes, "kwh_mes", "kWh")
    diferencia = tarifa.precio_kwh_punta - tarifa.precio_kwh_fuera_punta
    return _monto(kwh_mes * diferencia * tarifa.factor_a_soles, tarifa)


# ---------- lectura tolerante de la evidencia ----------


def _numero(evidencia: Evidencia, clave: str, minimo: float | None = 0.0) -> float | None:
    """Valor numérico finito de la evidencia, o None si falta, no es número o está bajo `minimo`."""
    valor = evidencia.get(clave)
    if isinstance(valor, bool) or not isinstance(valor, int | float) or not math.isfinite(valor):
        return None
    if minimo is not None and valor < minimo:
        return None
    return float(valor)


def _usada(evidencia: Evidencia, claves: tuple[str, ...]) -> Evidencia:
    return {c: evidencia[c] for c in claves if _numero(evidencia, c, None) is not None}


def _sin_cifras(hallazgo: Hallazgo, supuesto: str, usada: Evidencia | None = None) -> EstimacionAhorro:
    return EstimacionAhorro(
        tipo=hallazgo.tipo,
        punto=hallazgo.punto,
        confianza="no_determinable",
        supuestos=[supuesto],
        evidencia_usada=usada or {},
    )


def _confianza_minima(*niveles: Confianza) -> Confianza:
    orden: tuple[Confianza, ...] = ("no_determinable", "baja", "media", "alta")
    return min(niveles, key=orden.index)


# ---------- hallazgos de reactiva ----------

CLAVES_REACTIVA = (
    "exceso_kvarh_mes",
    "exceso_kvarh_periodo",
    "kvarh_evitables_mes",
    "meses_con_exceso",
    "meses_completos",
)


def _confianza_reactiva(evidencia: Evidencia, hay_simulacion: bool) -> Confianza:
    completos = _numero(evidencia, "meses_completos") or 0.0
    if evidencia.get("base_mensual") != "meses_completos" or completos < 1:
        base: Confianza = "baja"
    else:
        base = "alta" if completos >= MESES_COMPLETOS_ALTA else "media"
    return _confianza_minima(base, "media") if hay_simulacion else base


def _supuestos_reactiva(evidencia: Evidencia, tarifa: Tarifa, hay_simulacion: bool) -> list[str]:
    regla = evidencia.get("regla") or (
        "exceso = max(0, reactiva inductiva - tan φ objetivo × energía activa) por mes (tan φ objetivo en la "
        "evidencia del hallazgo); confirmar la regla con el recibo"
    )
    supuestos = [
        f"Regla de cobro supuesta: {regla}.",
        f"Precio de la reactiva: {numero_es(tarifa.precio_kvarh * tarifa.factor_a_soles, 4)} soles por kvarh, "
        "de la tarifa dada.",
        "El exceso se cobra en los puntos de facturación: si este punto es un submedidor, su reactiva ya está en la "
        "de su padre y no se suma el ahorro del padre con el de sus hijos.",
    ]
    if hay_simulacion:
        supuestos.append(
            "Ahorro = kvarh que la simulación evita con seguimiento perfecto hasta la tan φ objetivo y los kvar "
            "libres indicados; no ve las pérdidas reactivas de los transformadores."
        )
    else:
        supuestos.append("Sin simulación: el ahorro máximo es todo el exceso que hoy se cobra (cota superior).")
    if evidencia.get("base_mensual") != "meses_completos":
        supuestos.append("El exceso mensual se proyectó de un periodo parcial (menos de un mes completo).")
    return supuestos


def _ahorro_reactiva(hallazgo: Hallazgo, tarifa: Tarifa) -> EstimacionAhorro:
    ev = hallazgo.evidencia
    usada = _usada(ev, CLAVES_REACTIVA)
    evitables = _numero(ev, "kvarh_evitables_mes")
    exceso_mes = _numero(ev, "exceso_kvarh_mes")
    kvarh_mes = evitables if evitables is not None else exceso_mes
    if hallazgo.tipo == "banco_condensadores" and evitables is None:
        return _sin_cifras(hallazgo, "No determinable: falta `kvarh_evitables_mes` (simulación del banco).", usada)
    if kvarh_mes is None:
        return _sin_cifras(hallazgo, "No determinable: falta `exceso_kvarh_mes` en la evidencia.", usada)
    mes = valor_exceso_reactiva(kvarh_mes, tarifa)
    persistente = (_numero(ev, "meses_con_exceso") or 0.0) >= MESES_MIN_PERSISTENTE
    periodo = _numero(ev, "exceso_kvarh_periodo")
    evento = None
    if periodo is not None:
        fraccion = evitables / exceso_mes if evitables is not None and exceso_mes else 1.0
        evento = valor_exceso_reactiva(periodo * min(fraccion, 1.0), tarifa)
    return EstimacionAhorro(
        tipo=hallazgo.tipo,
        punto=hallazgo.punto,
        confianza=_confianza_reactiva(ev, evitables is not None),
        soles_evento=evento,
        soles_mes=mes,
        soles_anio=_monto(mes.sin_igv * MESES_POR_ANIO, tarifa) if persistente else None,
        anualizado=persistente,
        supuestos=_supuestos_reactiva(ev, tarifa, evitables is not None),
        evidencia_usada=usada,
    )


# ---------- hallazgos de consumo (contrato con F08) ----------

CLAVES_EVENTO = (
    "exceso_kwh",
    "exceso_kw_max",
    "duracion_h",
    "kwh_en_punta",
    "z_robusto",
    "base_kw",
    "observado_kw",
)


@dataclass(frozen=True)
class _Contexto:
    recurrente: bool
    en_curso: bool
    eventos_por_mes: float | None
    demanda_hp_mes_kw: float | None


def _contexto(ev: Evidencia, recurrente, en_curso, eventos_por_mes, demanda_hp_mes_kw) -> _Contexto:
    """Los argumentos explícitos mandan sobre lo que traiga la evidencia."""

    def bandera(explicita: bool | None, clave: str) -> bool:
        return bool(explicita) if explicita is not None else bool(_numero(ev, clave, None))

    frecuencia = eventos_por_mes if eventos_por_mes is not None else _numero(ev, "eventos_por_mes")
    if frecuencia is not None:
        frecuencia = _exigir_cantidad(frecuencia, "eventos_por_mes", "eventos")
    if demanda_hp_mes_kw is not None:
        demanda_hp_mes_kw = _exigir_cantidad(demanda_hp_mes_kw, "demanda_hp_mes_kw", "kW")
    return _Contexto(bandera(recurrente, "recurrente"), bandera(en_curso, "en_curso"), frecuencia, demanda_hp_mes_kw)


def _energia_del_evento(exceso: float, en_punta: float | None, tarifa: Tarifa) -> tuple[float, list[str]]:
    """Soles sin IGV del exceso de energía del evento y los supuestos del reparto punta / fuera de punta."""
    if en_punta is None:
        return _soles_energia(0.0, exceso, tarifa), [
            "No se informó `kwh_en_punta`: todo el exceso se valora a precio fuera de punta (cota inferior)."
        ]
    punta = min(en_punta, exceso)
    return _soles_energia(punta, exceso - punta, tarifa), [
        f"{numero_es(punta, 1)} kWh del exceso cayeron en hora punta y el resto fuera de punta."
    ]


def _proyeccion_mensual(
    exceso: float, en_punta: float | None, duracion: float | None, contexto: _Contexto, evento: float, tarifa: Tarifa
) -> tuple[float | None, list[str]]:
    """Soles sin IGV al mes si el evento es en curso o recurrente; None (y por qué) si no se puede."""
    if contexto.en_curso:
        if duracion is None or duracion < DURACION_MIN_EN_CURSO_H:
            return None, [
                f"El evento está en curso pero dura menos de {DURACION_MIN_EN_CURSO_H:g} h (o no se informó la "
                "duración): es demasiado corto para proyectar a un mes."
            ]
        kwh_mes = exceso / duracion * HORAS_POR_MES
        punta_mes = kwh_mes * (en_punta / exceso if en_punta is not None and exceso > 0 else 0.0)
        return _soles_energia(punta_mes, kwh_mes - punta_mes, tarifa), [
            f"Evento en curso: se proyecta su exceso medio ({numero_es(exceso / duracion, 1)} kW) a un mes de "
            f"{numero_es(HORAS_POR_MES, 1)} h; si el exceso no es continuo (por ejemplo, solo de noche), es una "
            "cota superior de lo que se evitaría."
        ]
    if contexto.recurrente:
        if contexto.eventos_por_mes is None:
            return None, [
                "Se indicó que el evento es recurrente pero no su frecuencia (`eventos_por_mes`): "
                "no determinable al mes."
            ]
        return evento * contexto.eventos_por_mes, [
            f"Evento recurrente: {numero_es(contexto.eventos_por_mes, 1)} evento(s) al mes de igual magnitud."
        ]
    return None, [
        "Evento puntual: se valora solo este evento y no se proyecta a mes ni a año porque no se sabe que se repita "
        "ni que siga en curso (si se confirma, repetir el cálculo con recurrente=True y eventos_por_mes, o "
        "en_curso=True)."
    ]


def _demanda_del_pico(ev: Evidencia, contexto: _Contexto, tarifa: Tarifa) -> tuple[Monto | None, list[str]]:
    observado, recorte = _numero(ev, "observado_kw"), _numero(ev, "exceso_kw_max")
    sin_promesa = (
        None,
        [
            "No se promete ahorro de demanda: la factura cobra el máximo de hora punta del mes y este pico podría "
            "no serlo; para valorarlo hace falta `demanda_hp_mes_kw` (máximo de hora punta del mes)."
        ],
    )
    if contexto.demanda_hp_mes_kw is None or observado is None or recorte is None:
        return sin_promesa
    if observado < contexto.demanda_hp_mes_kw * (1 - TOLERANCIA_MAXIMO_MES):
        return None, [
            "El pico quedó por debajo del máximo de hora punta del mes: no fijó la demanda facturada y no se "
            "cuenta ahorro de demanda."
        ]
    return valor_recorte_demanda_hp(recorte, tarifa), [
        f"El pico pudo fijar el máximo del mes: recortar {numero_es(recorte, 1)} kW valdría esa demanda al mes "
        "(cota superior: el nuevo máximo sería el de las demás horas del mes, que se desconoce)."
    ]


def _confianza_evento(ev: Evidencia) -> Confianza:
    if _numero(ev, "kwh_en_punta") is None:
        return "baja"
    z = _numero(ev, "z_robusto", None)
    if z is None:
        return "media"
    return "alta" if z >= Z_ALTA else "media" if z >= Z_MEDIA else "baja"


def _ahorro_consumo(hallazgo: Hallazgo, tarifa: Tarifa, contexto: _Contexto) -> EstimacionAhorro:
    ev = hallazgo.evidencia
    usada = _usada(ev, CLAVES_EVENTO)
    exceso = _numero(ev, "exceso_kwh")
    if exceso is None:
        return _sin_cifras(hallazgo, "No determinable: falta `exceso_kwh` en la evidencia del hallazgo.", usada)
    en_punta, duracion = _numero(ev, "kwh_en_punta"), _numero(ev, "duracion_h")
    evento, supuestos = _energia_del_evento(exceso, en_punta, tarifa)
    mes, extra = _proyeccion_mensual(exceso, en_punta, duracion, contexto, evento, tarifa)
    supuestos += extra
    demanda = None
    if hallazgo.tipo == "pico_hora_punta":
        demanda, extra = _demanda_del_pico(ev, contexto, tarifa)
        supuestos += extra
    return EstimacionAhorro(
        tipo=hallazgo.tipo,
        punto=hallazgo.punto,
        confianza=_confianza_evento(ev),
        soles_evento=_monto(evento, tarifa),
        soles_mes=None if mes is None else _monto(mes, tarifa),
        soles_anio=None if mes is None else _monto(mes * MESES_POR_ANIO, tarifa),
        soles_demanda_mes=demanda,
        anualizado=mes is not None,
        supuestos=supuestos,
        evidencia_usada=usada,
    )


# ---------- punto de entrada ----------


def ahorro_de_hallazgo(
    hallazgo: Hallazgo,
    tarifa: Tarifa,
    *,
    recurrente: bool | None = None,
    en_curso: bool | None = None,
    eventos_por_mes: float | None = None,
    demanda_hp_mes_kw: float | None = None,
) -> EstimacionAhorro:
    """Convierte un hallazgo en soles leyendo su evidencia; lo que no se pueda determinar queda en None.

    `recurrente`, `en_curso` y `eventos_por_mes` solo importan en hallazgos de consumo y mandan sobre las claves
    de mismo nombre de la evidencia: sin ellos el evento es puntual y no se anualiza. `demanda_hp_mes_kw` (máximo
    de hora punta del mes) permite valorar la demanda de un `pico_hora_punta` si pudo ser el máximo.
    Los hallazgos de calidad de datos (lectura imposible, huecos, contador plano, fase muerta) no tienen ahorro
    directo y salen «no_determinable».
    """
    tarifa = _exigir_tarifa(tarifa)
    if hallazgo.tipo in TIPOS_REACTIVA:
        return _ahorro_reactiva(hallazgo, tarifa)
    if hallazgo.tipo in TIPOS_CONSUMO:
        contexto = _contexto(hallazgo.evidencia, recurrente, en_curso, eventos_por_mes, demanda_hp_mes_kw)
        return _ahorro_consumo(hallazgo, tarifa, contexto)
    return _sin_cifras(
        hallazgo,
        f"Un hallazgo de tipo «{hallazgo.tipo}» no tiene ahorro directo: es un problema de datos o de medición, "
        "no un consumo evitable.",
    )
