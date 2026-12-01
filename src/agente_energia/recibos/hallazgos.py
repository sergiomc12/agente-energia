"""Reglas sobre los meses facturados, para el modo sin mediciones (solo recibos y, si lo hay, el plano).

Lo que sí se puede decir con un recibo por mes: el consumo se disparó (o cayó) frente al mes anterior, el precio de la
energía saltó y se mantuvo, hay un exceso de reactiva que se repite, o la lectura del recibo no cuadra. Lo que NO se
puede decir sin una curva horaria (picos, consumo fuera de horario, contador congelado) no se inventa: queda fuera.

Criterio de referencia del reto (la organización): una anomalía es un consumo mayor en 30 % al del mes anterior. Es el
umbral por defecto (`UMBRAL_CAMBIO_PCT`) y se compara por energía diaria para no confundir febrero con un ahorro.

Dos convenciones que protegen al verificador de cifras: (1) el `punto` de cada hallazgo es único por tipo («recibo
2026-04 (consumo)»), porque el verificador exige nombrar cada punto con un hallazgo grave; (2) las claves de la
evidencia de una cantidad de UN mes llevan la palabra «mes» (`kwh_del_mes`): sin ella el verificador no sabría que
«88.000 kWh al año» no es esa cifra.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from agente_energia.formato import numero_es
from agente_energia.recibos.leido import ReciboLeido
from agente_energia.recibos.mensual import HORAS_POR_DIA, MesFacturado
from agente_energia.unifilar.carga import CargaConectada

UMBRAL_CAMBIO_PCT = 30.0  # el mes anterior más 30 %
UMBRAL_GRAVE_CONSUMO_PCT = 60.0  # el doble del umbral
UMBRAL_GRAVE_PRECIO_PCT = 100.0  # el precio se duplicó
MESES_MIN_PERSISTENTE = 2  # igual que en `herramientas.ahorro`: dos meses con exceso ya es un patrón
PESO_GRAVE_REACTIVA_PCT = 5.0  # la reactiva pesa más de 5 % de la factura
PESO_NOTABLE_REACTIVA_PCT = 1.0
MARGEN_DEMANDA_SOBRE_PLANO = 1.05  # un plano es de diseño: se tolera un 5 % antes de decir que le falta carga
MONEDAS = {"PEN": "soles", "USD": "dolares"}  # solo estas se valoran; otra moneda se ignora
PUNTO_REACTIVA = "suministro general (reactiva)"
PUNTO_LECTURAS = "suministro general (lecturas)"
PUNTO_PLANO_ENERGIA = "suministro general (plano, energía)"
PUNTO_PLANO_DEMANDA = "suministro general (plano, demanda)"
Severidad = Literal["alta", "media", "baja"]
Evidencia = dict[str, float | int | str]


@dataclass(frozen=True)
class HallazgoMensual:
    """Algo que se encontró en los recibos: de qué mes (o del suministro), qué tan grave y con qué cifras."""

    tipo: str
    punto: str
    severidad: Severidad
    explicacion: str
    mes: str | None = None
    evidencia: Evidencia = field(default_factory=dict)


def punto_de_recibo(mes: str, que: str) -> str:
    return f"recibo {mes} ({que})"


def _anterior(mes: str) -> str:
    anio, numero = int(mes[:4]), int(mes[5:7])
    return f"{anio - 1:04d}-12" if numero == 1 else f"{anio:04d}-{numero - 1:02d}"


def _por_mes(meses: Sequence[MesFacturado]) -> dict[str, MesFacturado]:
    return {m.mes: m for m in meses}


# --- consumo ---------------------------------------------------------------------------------------------------


def hallazgos_de_consumo(meses: Sequence[MesFacturado], umbral_pct: float = UMBRAL_CAMBIO_PCT) -> list[HallazgoMensual]:
    """Meses cuya energía DIARIA se apartó del mes anterior más que `umbral_pct` (solo meses consecutivos).

    Tras un pico, el mes que vuelve a su nivel de antes no es una caída (el pico ya se reportó); si cae por debajo
    de ese nivel de antes, sí lo es.
    """
    por_mes = _por_mes(meses)
    hallazgos: list[HallazgoMensual] = []
    base_antes_del_pico: dict[str, float] = {}
    for actual in meses:
        previo = por_mes.get(_anterior(actual.mes))
        if previo is None or actual.kwh is None or previo.kwh is None:
            continue
        if (actual.kwh_de_las_lineas and actual.lectura_dudosa) or (previo.kwh_de_las_lineas and previo.lectura_dudosa):
            continue  # sumado de las líneas de una lectura dudosa: una línea omitida parecería un cambio de consumo
        hoy, antes = actual.kwh_por_dia, previo.kwh_por_dia
        if hoy is None or antes is None or antes <= 0:
            continue
        variacion = 100 * (hoy / antes - 1)
        if abs(variacion) < umbral_pct:
            continue
        if variacion > 0:
            base_antes_del_pico[actual.mes] = antes
        elif previo.mes in base_antes_del_pico and hoy >= base_antes_del_pico[previo.mes] * (1 - umbral_pct / 100):
            continue  # volvió a su nivel de antes del pico
        hallazgos.append(_consumo_atipico(actual, previo, variacion, (hoy - antes) * actual.dias, umbral_pct))
    return hallazgos


def _consumo_atipico(
    actual: MesFacturado, previo: MesFacturado, variacion: float, exceso_kwh: float, umbral_pct: float
) -> HallazgoMensual:
    alto = variacion > 0
    evidencia: Evidencia = {
        "sentido": "alto" if alto else "bajo",
        "kwh_del_mes": round(actual.kwh or 0.0, 2),
        "kwh_del_mes_anterior": round(previo.kwh or 0.0, 2),
        "variacion_pct": round(variacion, 1),
        "umbral_pct": umbral_pct,
    }
    if alto:
        evidencia["exceso_kwh_del_mes"] = round(exceso_kwh, 1)
        severidad: Severidad = "alta" if variacion >= UMBRAL_GRAVE_CONSUMO_PCT else "media"
        texto = (
            f"El consumo diario de {actual.mes} fue {numero_es(variacion, 1)} % mayor que el del mes anterior "
            f"({previo.mes}); sin curva horaria no se puede saber qué lo causó."
        )
    else:
        severidad = "media" if variacion <= -UMBRAL_GRAVE_CONSUMO_PCT else "baja"
        texto = (
            f"El consumo diario de {actual.mes} fue {numero_es(-variacion, 1)} % menor que el del mes anterior "
            f"({previo.mes}): confirmar que no hubo un equipo parado, un cierre o un recibo incompleto."
        )
    punto = punto_de_recibo(actual.mes, "consumo")
    return HallazgoMensual("consumo_mensual_atipico", punto, severidad, texto, actual.mes, evidencia)


# --- precio de la energía ----------------------------------------------------------------------------------------


@dataclass
class _Tramo:
    """Una racha de meses seguidos con la energía a un precio muy superior al de antes de la racha."""

    base: float  # precio medio del mes anterior al primer mes de la racha
    mes_previo: str
    meses: list[MesFacturado]
    base_dudosa: bool = False  # el recibo del precio de antes del alza tiene una lectura dudosa


def hallazgos_de_precio(meses: Sequence[MesFacturado], umbral_pct: float = UMBRAL_CAMBIO_PCT) -> list[HallazgoMensual]:
    """Tramos en que el precio medio de la energía subió más que `umbral_pct` frente al mes anterior y se mantuvo
    arriba, en la MISMA moneda. Un tramo se reporta una sola vez (en su primer mes) con el sobrecosto de todo el tramo.

    El sobrecosto es lo que se pagó de más frente al precio de antes del tramo: una diferencia de precio, no
    necesariamente un error (puede ser un cambio de contrato o de precio de mercado). Un mes sin precio conocido, o que
    no sigue al anterior, corta el tramo.
    """
    por_mes = _por_mes(meses)
    hallazgos = []
    for moneda in sorted({m for fila in meses for m in fila.energia_sin_igv if m in MONEDAS}):
        tramo: _Tramo | None = None
        for actual in meses:
            precio = actual.precio_medio_energia(moneda)
            if tramo is not None:
                sigue = tramo.meses[-1].mes == _anterior(actual.mes)
                if precio and sigue and precio >= tramo.base * (1 + umbral_pct / 100):
                    tramo.meses.append(actual)
                    continue
                hallazgos.append(_precio_alto(tramo, moneda))
                tramo = None
            previo = por_mes.get(_anterior(actual.mes))
            antes = previo.precio_medio_energia(moneda) if previo is not None else None
            if precio and antes and antes > 0 and 100 * (precio / antes - 1) >= umbral_pct:
                tramo = _Tramo(antes, _anterior(actual.mes), [actual], previo.lectura_dudosa)
        if tramo is not None:
            hallazgos.append(_precio_alto(tramo, moneda))
    return sorted(hallazgos, key=lambda h: h.mes or "")


def _precio_alto(tramo: _Tramo, moneda: str) -> HallazgoMensual:
    primero = tramo.meses[0]
    nombre = MONEDAS[moneda]
    escala, unidad = (1000.0, "mwh") if moneda == "USD" else (1.0, "kwh")
    ahora = primero.precio_medio_energia(moneda) or 0.0
    variacion = 100 * (ahora / tramo.base - 1)
    sobrecosto = sum(
        ((m.precio_medio_energia(moneda) or 0.0) - tramo.base) * m.energia_facturada_kwh[moneda] for m in tramo.meses
    )
    evidencia: Evidencia = {
        "moneda": moneda,
        f"precio_{nombre}_por_{unidad}": round(ahora * escala, 4),
        f"precio_{nombre}_por_{unidad}_antes_del_alza": round(tramo.base * escala, 4),
        "variacion_pct": round(variacion, 1),
        "meses_con_precio_alto": len(tramo.meses),
        "lectura_dudosa": int(tramo.base_dudosa or any(m.lectura_dudosa for m in tramo.meses)),
        f"sobrecosto_periodo_{nombre}": round(sobrecosto, 2),
    }
    severidad: Severidad = "alta" if variacion >= UMBRAL_GRAVE_PRECIO_PCT else "media"
    texto = (
        f"El precio medio de la energía subió {numero_es(variacion, 1)} % en {primero.mes} frente a "
        f"{tramo.mes_previo} y "
        f"siguió alto {len(tramo.meses)} mes(es) seguido(s): es una diferencia de precio, no necesariamente un error; "
        "conviene pedirle al proveedor que la explique."
    )
    if evidencia["lectura_dudosa"]:
        texto += " Ojo: se calculó con recibos cuya lectura no cuadra; confirmar los precios en el PDF."
    punto = punto_de_recibo(primero.mes, "precio")
    return HallazgoMensual("precio_energia_atipico", punto, severidad, texto, primero.mes, evidencia)


# --- reactiva ----------------------------------------------------------------------------------------------------


def _con_reactiva_conocida(meses: Sequence[MesFacturado]) -> list[MesFacturado]:
    return [m for m in meses if m.exceso_reactiva_kvarh is not None or m.reactiva_sin_igv]


def _hubo_exceso(m: MesFacturado) -> bool:
    return (m.exceso_reactiva_kvarh or 0.0) > 0 or sum(m.reactiva_sin_igv.values()) > 0


def _moneda_de_reactiva(meses: Sequence[MesFacturado]) -> str | None:
    totales: dict[str, float] = {}
    for m in meses:
        for moneda, importe in m.reactiva_sin_igv.items():
            if moneda in MONEDAS:
                totales[moneda] = totales.get(moneda, 0.0) + importe
    return max(totales, key=totales.__getitem__) if totales else None


def _peso_en_la_factura(meses: Sequence[MesFacturado], moneda: str) -> float | None:
    """Reactiva sobre el total de la factura (ambos sin IGV) en los meses que traen las dos cifras, en una moneda."""
    reactiva = total = 0.0
    for m in meses:
        if moneda in m.total_a_pagar:
            reactiva += m.reactiva_sin_igv.get(moneda, 0.0)
            total += m.total_a_pagar[moneda] / (1 + m.tasa_igv)
    return 100 * reactiva / total if total > 0 else None


def hallazgos_de_reactiva(meses: Sequence[MesFacturado], bancos_kvar: Sequence[float] = ()) -> list[HallazgoMensual]:
    """Exceso de reactiva cobrado: cuántos meses, cuánto pesa en la factura y, con un plano, si hay un banco que ya
    debería compensarlo. Con dos meses o más es un patrón (persistente) y se puede anualizar; con uno, no."""
    analizados = _con_reactiva_conocida(meses)
    con_exceso = [m for m in analizados if _hubo_exceso(m)]
    if not con_exceso:
        return []
    persistente = len(con_exceso) >= MESES_MIN_PERSISTENTE
    evidencia: Evidencia = {
        "persistente": int(persistente),
        "meses_con_exceso": len(con_exceso),
        "meses_analizados": len(analizados),
        "lectura_dudosa": int(any(m.lectura_dudosa for m in analizados)),
    }
    excesos = [m.exceso_reactiva_kvarh for m in analizados if m.exceso_reactiva_kvarh is not None]
    if excesos:
        evidencia["exceso_reactiva_mensual_medio_kvarh"] = round(sum(excesos) / len(excesos), 1)
    moneda = _moneda_de_reactiva(analizados)
    peso = None
    if moneda is not None:
        nombre = MONEDAS[moneda]
        suma = sum(m.reactiva_sin_igv.get(moneda, 0.0) for m in analizados)
        evidencia["moneda"] = moneda
        evidencia[f"reactiva_mensual_media_{nombre}"] = round(suma / len(analizados), 2)
        evidencia[f"reactiva_periodo_{nombre}"] = round(suma, 2)
        peso = _peso_en_la_factura(analizados, moneda)
        if peso is not None:
            evidencia["participacion_en_la_factura_pct"] = round(peso, 2)
    banco = sum(bancos_kvar)
    con_energia = [m.exceso_reactiva_kvarh for m in con_exceso if m.exceso_reactiva_kvarh]
    if banco > 0:
        evidencia["banco_en_el_plano_kvar"] = round(banco, 1)
    elif con_energia:
        dias = sum(m.dias for m in con_exceso) / len(con_exceso)
        evidencia["kvar_minimo_orientativo_kvar"] = round(
            sum(con_energia) / len(con_energia) / (dias * HORAS_POR_DIA), 2
        )
    return [
        HallazgoMensual(
            "exceso_reactiva",
            PUNTO_REACTIVA,
            _severidad_reactiva(peso, persistente),
            _texto_reactiva(len(con_exceso), len(analizados), banco),
            None,
            evidencia,
        )
    ]


def _severidad_reactiva(peso: float | None, persistente: bool) -> Severidad:
    if peso is not None and peso >= PESO_GRAVE_REACTIVA_PCT:
        return "alta" if persistente else "media"
    if peso is not None and peso < PESO_NOTABLE_REACTIVA_PCT:
        return "baja"
    return "media"


def _texto_reactiva(con_exceso: int, analizados: int, banco_kvar: float) -> str:
    texto = f"El recibo cobró exceso de energía reactiva en {con_exceso} de {analizados} meses."
    if banco_kvar > 0:
        texto += (
            f" El plano muestra un banco de condensadores de {numero_es(banco_kvar, 0)} kvar: si aun así se cobra "
            "exceso, el banco no está compensando lo que debería."
        )
    return texto


# --- calidad de la lectura -----------------------------------------------------------------------------------------


def hallazgos_de_calidad(lecturas: Sequence[ReciboLeido]) -> list[HallazgoMensual]:
    """Recibos cuya lectura no es de fiar, o que no cuadran aritméticamente (posible error de facturación).

    Un recibo leído de un PDF por el modelo que no cuadra NO se atribuye al proveedor: con recibos reales el modelo
    local metió subtotales como conceptos y la aritmética falló por la lectura. Solo un recibo ya estructurado (JSON,
    sin modelo de por medio) que no cuadra es un posible error de facturación, a comprobar contra el PDF. Las lecturas
    dudosas se reúnen en UNA alerta (con sus meses) para que no tapen lo importante.
    """
    dudosas: list[ReciboLeido] = []
    hallazgos = []
    for lectura in lecturas:
        de_modelo = lectura.citas_verificadas  # leído de un PDF por el modelo: una discrepancia puede ser de la lectura
        if lectura.cifras_no_citadas or lectura.textos_no_citados or (de_modelo and lectura.discrepancias):
            dudosas.append(lectura)
        elif lectura.discrepancias:
            primera = lectura.discrepancias[0]
            evidencia: Evidencia = {
                "discrepancias": len(lectura.discrepancias),
                "primera_comprobacion": primera.comprobacion,
            }
            texto = (
                f"El recibo no cuadra aritméticamente en {len(lectura.discrepancias)} comprobación(es) "
                f"(la primera: {primera.comprobacion}): puede ser un error de facturación; comprobarlo contra el PDF "
                "y, si se confirma, reclamarlo al proveedor."
            )
            punto = punto_de_recibo(lectura.mes, "facturación") if lectura.mes else "recibo sin periodo (facturación)"
            hallazgos.append(HallazgoMensual("recibo_no_cuadra", punto, "media", texto, lectura.mes, evidencia))
    if dudosas:
        hallazgos.append(_lecturas_dudosas(dudosas))
    return hallazgos


def _lecturas_dudosas(dudosas: list[ReciboLeido]) -> HallazgoMensual:
    meses = sorted(lectura.mes for lectura in dudosas if lectura.mes)
    evidencia: Evidencia = {
        "recibos_dudosos": len(dudosas),
        "cifras_sin_respaldo": sum(lectura.cifras_no_citadas for lectura in dudosas),
        "unidades_sin_respaldo": sum(lectura.textos_no_citados for lectura in dudosas),
        "discrepancias": sum(len(lectura.discrepancias) for lectura in dudosas),
    }
    texto = (
        "La lectura de estos recibos la hizo un modelo y trae cifras que el texto del PDF no respalda o que no cuadran "
        "aritméticamente: puede ser un error de la lectura o del propio recibo. Compararla con el PDF antes de "
        "usar sus cifras o de reclamar algo al proveedor."
    )
    if meses:
        texto += f" Recibos: {', '.join(meses)}."
    if len(dudosas) == 1 and dudosas[0].mes:
        mes = dudosas[0].mes
        return HallazgoMensual(
            "lectura_de_recibo_dudosa", punto_de_recibo(mes, "lectura"), "media", texto, mes, evidencia
        )
    return HallazgoMensual("lectura_de_recibo_dudosa", PUNTO_LECTURAS, "media", texto, None, evidencia)


# --- contraste con el plano -----------------------------------------------------------------------------------------


def hallazgos_contra_el_plano(meses: Sequence[MesFacturado], carga: CargaConectada) -> list[HallazgoMensual]:
    """Lo facturado frente a lo que el plano permite. La carga del plano es una cota superior (de diseño) SI está
    completa: si aun así la energía o la demanda facturadas la superan, o el plano no dibuja toda la carga o la cifra
    facturada es dudosa. Con un plano incompleto la cota ya no lo es y el hallazgo baja a gravedad media."""
    hallazgos = []
    imposibles = [
        (m, carga.kw * m.dias * HORAS_POR_DIA)
        for m in meses
        if m.kwh is not None and carga.kw > 0 and m.kwh > carga.kw * m.dias * HORAS_POR_DIA
    ]
    if imposibles:
        peor, tope = max(imposibles, key=lambda par: (par[0].kwh or 0.0) / par[1])
        evidencia: Evidencia = {
            "meses_afectados": len(imposibles),
            "kwh_del_mes": round(peor.kwh or 0.0, 1),
            "kwh_maximo_del_mes_segun_el_plano": round(tope, 1),
            "carga_conectada_kw": round(carga.kw, 1),
            "plano_incompleto": int(carga.incompleta),
        }
        texto = (
            f"El consumo facturado en {peor.mes} supera lo que daría toda la carga del plano funcionando sin parar: "
            "o el plano no dibuja toda la carga, o la cifra del recibo es dudosa."
        )
        severidad: Severidad = "media" if carga.incompleta else "alta"
        hallazgos.append(
            HallazgoMensual("energia_sobre_el_plano", PUNTO_PLANO_ENERGIA, severidad, texto, peor.mes, evidencia)
        )
    sobre = [m for m in meses if m.demanda_maxima_kw and m.demanda_maxima_kw > carga.kw * MARGEN_DEMANDA_SOBRE_PLANO]
    if sobre:
        peor = max(sobre, key=lambda m: m.demanda_maxima_kw or 0.0)
        evidencia = {
            "meses_afectados": len(sobre),
            "demanda_maxima_kw": round(peor.demanda_maxima_kw or 0.0, 1),
            "carga_conectada_kw": round(carga.kw, 1),
            "plano_incompleto": int(carga.incompleta),
        }
        texto = (
            f"La demanda máxima facturada en {peor.mes} supera la carga conectada que suma el plano: el plano no "
            "incluye toda la carga del local y conviene actualizarlo antes de usarlo."
        )
        hallazgos.append(
            HallazgoMensual("demanda_sobre_el_plano", PUNTO_PLANO_DEMANDA, "media", texto, peor.mes, evidencia)
        )
    return hallazgos
