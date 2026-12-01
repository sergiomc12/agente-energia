"""Acciones priorizadas del modo sin mediciones: qué hacer, valorado con lo que los propios recibos cobraron.

A diferencia del modo con mediciones (donde el ahorro sale de una tarifa por precio unitario), aquí se valora con los
importes de los recibos: lo que se pagó por exceso de reactiva, la energía de un mes disparado a su precio medio, la
diferencia de precio entre meses. Cada monto va en la moneda del recibo y no se convierte: sin tipo de cambio, soles y
dólares no se comparan entre sí (las acciones en dólares sin tipo de cambio se ordenan después de las de soles).

El modelo nunca valora ni ordena: este módulo arma las acciones, las valora y las ordena con reglas fijas, y escribe
la frase de ahorro con su alcance (año, mes o evento) para que el informe solo la copie.
"""

from agente_energia.agente.contexto_recibos import ContextoRecibos
from agente_energia.agente.salidas import en_cache, una_linea
from agente_energia.formato import dolares_es, soles_es
from agente_energia.recibos.hallazgos import (
    MONEDAS,
    HallazgoMensual,
    hallazgos_contra_el_plano,
    hallazgos_de_calidad,
    hallazgos_de_consumo,
    hallazgos_de_precio,
    hallazgos_de_reactiva,
)
from agente_energia.unifilar.carga import carga_conectada

MAX_ACCIONES = 8
MAX_CHARS_POR_QUE = 350
MESES_POR_ANIO = 12
MESES_PARA_CONFIANZA_ALTA = 3
ORDEN_SEVERIDAD = {"alta": 0, "media": 1, "baja": 2}
SIN_AHORRO = (
    "Esta acción no tiene un ahorro que se pueda valorar con los recibos: es una revisión de datos o de documentos."
)
NOTA = (
    "Montos en la moneda de cada recibo, con y sin IGV, sin convertir entre soles y dólares: sin tipo de cambio no se "
    "comparan entre sí. Un hecho puntual no se anualiza: solo lo que se repite. Sin mediciones propias no se ven picos "
    "horarios, consumo fuera de horario ni contadores que no avanzan: esas acciones no aparecen en este modo."
)
_CAMPOS_DE_AHORRO = tuple(f"ahorro_{m}_{a}" for m in ("soles", "dolares") for a in ("evento", "mes", "anio"))


def hallazgos_del_contexto(contexto: ContextoRecibos) -> list[HallazgoMensual]:
    """Todos los hallazgos de los recibos (y del plano si lo hay), con los más graves y los más antiguos primero."""

    def calcular() -> list[HallazgoMensual]:
        topologia = contexto.topologia
        bancos = tuple(b.kvar for b in topologia.inventario.bancos) if topologia is not None else ()
        meses = contexto.meses
        hallazgos = [
            *hallazgos_de_consumo(meses),
            *hallazgos_de_precio(meses),
            *hallazgos_de_reactiva(meses, bancos),
            *hallazgos_de_calidad(contexto.lecturas),
        ]
        carga = carga_conectada(topologia) if topologia is not None else None
        if carga is not None:
            hallazgos += hallazgos_contra_el_plano(meses, carga)
        return sorted(hallazgos, key=lambda h: (ORDEN_SEVERIDAD[h.severidad], h.mes or "", h.tipo))

    return en_cache(contexto, "hallazgos_de_recibos", calcular)


# --- valoración -------------------------------------------------------------------------------------------------


def _tasa_igv(contexto: ContextoRecibos) -> float:
    return sum(m.tasa_igv for m in contexto.meses) / len(contexto.meses)


def _monto(sin_igv: float, moneda: str, tasa: float) -> dict:
    """Soles con `sin_igv`/`con_igv`; dólares con `sin_impuesto`/`con_impuesto`.

    En dólares no puede haber una clave «igv»: el verificador la leería como soles."""
    con = sin_igv * (1 + tasa)
    if moneda == "PEN":
        return {"sin_igv": round(sin_igv, 2), "con_igv": round(con, 2)}
    return {"sin_impuesto": round(sin_igv, 2), "con_impuesto": round(con, 2)}


def _sin_valorar(motivo: str) -> tuple[dict, str | None, list[str]]:
    return {}, None, [motivo]


def _valorar_reactiva(h: HallazgoMensual, tasa: float) -> tuple[dict, str | None, list[str]]:
    ev = h.evidencia
    moneda = ev.get("moneda")
    if moneda not in MONEDAS:
        return _sin_valorar("El recibo informa el exceso en kvarh pero ninguna línea de importe: no se puede valorar.")
    nombre = MONEDAS[str(moneda)]
    mensual, periodo = float(ev[f"reactiva_mensual_media_{nombre}"]), float(ev[f"reactiva_periodo_{nombre}"])
    persistente = bool(ev["persistente"])
    ahorro = {f"ahorro_{nombre}_evento": _monto(periodo, str(moneda), tasa)}
    supuestos = [
        "Se valora lo que los recibos cobraron por exceso de reactiva (importe de sus líneas), no una tarifa supuesta.",
        "Ahorro máximo: todo el exceso; un banco de condensadores rara vez compensa el cien por ciento.",
    ]
    if persistente:
        ahorro[f"ahorro_{nombre}_mes"] = _monto(mensual, str(moneda), tasa)
        ahorro[f"ahorro_{nombre}_anio"] = _monto(mensual * MESES_POR_ANIO, str(moneda), tasa)
        supuestos.append("Al año: el promedio mensual de los meses analizados por doce, si el patrón se repite.")
    else:
        supuestos.append("Solo un mes con exceso: se valora ese mes y no se proyecta a un año.")
    confianza = (
        "alta"
        if persistente and int(ev["meses_analizados"]) >= MESES_PARA_CONFIANZA_ALTA
        else ("media" if persistente else "baja")
    )
    return ahorro, confianza, supuestos


def _valorar_consumo_alto(
    h: HallazgoMensual, contexto: ContextoRecibos, tasa: float
) -> tuple[dict, str | None, list[str]]:
    mes = next((m for m in contexto.meses if m.mes == h.mes), None)
    exceso = h.evidencia.get("exceso_kwh_del_mes")
    precios = {
        mon: p
        for mon in (mes.energia_sin_igv if mes else {})
        if mon in MONEDAS and (p := mes.precio_medio_energia(mon))
    }
    if mes is None or not isinstance(exceso, (int, float)) or not precios:
        return _sin_valorar("El recibo no trae el precio de la energía de ese mes: no se puede valorar el exceso.")
    moneda = max(precios, key=lambda m: mes.energia_sin_igv[m])
    ahorro = {f"ahorro_{MONEDAS[moneda]}_evento": _monto(float(exceso) * precios[moneda], moneda, tasa)}
    supuestos = [
        "El exceso de energía se valora al precio medio de la energía de ese mes, sobre el mes anterior.",
        "Sin curva horaria no se sabe cuánto cayó en hora punta ni qué lo causó: es una orientación, no una promesa.",
    ]
    return ahorro, "baja", supuestos


def _valorar_precio(h: HallazgoMensual, tasa: float) -> tuple[dict, str | None, list[str]]:
    moneda = str(h.evidencia["moneda"])
    ahorro = {
        f"ahorro_{MONEDAS[moneda]}_evento": _monto(
            float(h.evidencia[f"sobrecosto_periodo_{MONEDAS[moneda]}"]), moneda, tasa
        )
    }
    supuestos = [
        "Es la diferencia entre el precio de este mes y el del mes anterior, aplicada a la energía de este mes.",
        "Puede ser un cambio legítimo de contrato o de precio de mercado: no es un ahorro asegurado.",
    ]
    return ahorro, "media", supuestos


def _valorar(h: HallazgoMensual, contexto: ContextoRecibos) -> tuple[dict, str | None, list[str]]:
    tasa = _tasa_igv(contexto)
    if h.tipo == "exceso_reactiva":
        return _valorar_reactiva(h, tasa)
    if h.tipo == "consumo_mensual_atipico" and h.evidencia.get("sentido") == "alto":
        return _valorar_consumo_alto(h, contexto, tasa)
    if h.tipo == "precio_energia_atipico":
        return _valorar_precio(h, tasa)
    return {}, None, []


def valorar_hallazgo(h: HallazgoMensual, contexto: ContextoRecibos) -> dict:
    """Los campos `ahorro_*`, la confianza, los supuestos y la frase de ahorro de un hallazgo (None donde no aplica)."""
    ahorro, confianza, supuestos = _valorar(h, contexto)
    if h.evidencia.get("lectura_dudosa") and confianza is not None:
        confianza = "baja"
        supuestos = [
            *supuestos,
            "Se calculó con recibos cuya lectura no cuadra aritméticamente: confirmar las cifras contra el PDF.",
        ]
    campos: dict = {campo: ahorro.get(campo) for campo in _CAMPOS_DE_AHORRO}
    return {
        **campos,
        "confianza": confianza,
        "supuestos": [una_linea(s, 200) for s in supuestos],
        "frase_de_ahorro": frase_de_ahorro(campos),
    }


def frase_de_ahorro(campos: dict) -> str:
    """El ahorro escrito por el código con su alcance correcto (año, mes o evento): el informe solo lo copia."""
    partes = []
    for moneda, dar_formato, con, sin in (
        ("soles", soles_es, "con_igv", "sin_igv"),
        ("dolares", dolares_es, "con_impuesto", "sin_impuesto"),
    ):
        recurrente = False
        for alcance, texto in (("anio", "al año"), ("mes", "al mes")):
            monto = campos.get(f"ahorro_{moneda}_{alcance}")
            if monto is not None:
                recurrente = True
                partes.append(
                    f"{dar_formato(monto[con])} {texto} con IGV ({dar_formato(monto[sin])} sin IGV), "
                    "suponiendo que se repite"
                )
                break
        evento = campos.get(f"ahorro_{moneda}_evento")
        if evento is not None and recurrente:
            partes.append(
                f"{dar_formato(evento[con])} con IGV en el periodo analizado ({dar_formato(evento[sin])} sin IGV)"
            )
        elif evento is not None:
            partes.append(
                f"{dar_formato(evento[con])} con IGV en el evento o periodo analizado "
                f"({dar_formato(evento[sin])} sin IGV); un hecho puntual no se anualiza"
            )
    return "Ahorro estimado: " + "; ".join(partes) + "." if partes else SIN_AHORRO


# --- qué hacer ----------------------------------------------------------------------------------------------------


def _que_hacer(h: HallazgoMensual) -> str:
    mes = h.mes or "el periodo"
    if h.tipo == "consumo_mensual_atipico":
        if h.evidencia.get("sentido") == "alto":
            return (
                f"Averiguar qué pasó en {mes}: el local consumió bastante más por día que el mes anterior (equipos "
                "encendidos de más, un evento puntual o un error del recibo)."
            )
        return f"Confirmar que {mes} no incluya un equipo parado o un cierre, y que el recibo esté completo."
    if h.tipo == "precio_energia_atipico":
        return (
            f"Pedirle al proveedor que explique el aumento del precio de la energía en {mes} y revisar el contrato "
            "(precio de mercado, cláusula de ajuste)."
        )
    if h.tipo == "exceso_reactiva":
        if "banco_en_el_plano_kvar" in h.evidencia:
            return (
                "El plano muestra un banco de condensadores y el recibo sigue cobrando exceso de reactiva: revisar que "
                "el banco esté operando (fusibles, contactores y regulador)."
            )
        return (
            "Instalar o ampliar un banco de condensadores: la potencia mínima orientativa sale del exceso facturado "
            "(un instalador debe dimensionarla con una medición)."
        )
    plantillas = {
        "recibo_no_cuadra": (
            f"Comparar el recibo de {mes} con el PDF y, si el error se confirma, reclamar la diferencia."
        ),
        "lectura_de_recibo_dudosa": (
            f"No usar las cifras de {h.mes or 'los recibos señalados'} hasta compararlas con el PDF: la lectura "
            "trae datos sin respaldo o que no cuadran."
        ),
        "energia_sobre_el_plano": (
            "Actualizar el plano o revisar el recibo: lo facturado supera lo que la carga del plano permite."
        ),
        "demanda_sobre_el_plano": (
            "Actualizar el plano: la demanda facturada supera la carga conectada que suma el plano."
        ),
    }
    return plantillas.get(h.tipo, f"Revisar {h.punto}.")


def _accion(h: HallazgoMensual, contexto: ContextoRecibos) -> dict:
    return {
        "tipo": h.tipo,
        "punto": h.punto,
        "severidad": h.severidad,
        "que_hacer": _que_hacer(h),
        "por_que": una_linea(h.explicacion, MAX_CHARS_POR_QUE),
        "mes": h.mes,
        **valorar_hallazgo(h, contexto),
    }


def _clave_de_orden(accion: dict, tipo_cambio: float | None) -> tuple:
    """Primero lo más grave (la gravedad la fijan las reglas); a igual gravedad, lo anualizado antes que lo mensual,
    lo mensual antes que un evento y al final lo que no se valora; dentro de cada grupo, de mayor a menor dinero.
    Los dólares solo se comparan con los soles dentro de un mismo grupo y si se dio un tipo de cambio."""
    gravedad = ORDEN_SEVERIDAD[accion["severidad"]]
    for grupo, alcance in enumerate(("anio", "mes", "evento")):
        for moneda in ("soles", "dolares"):
            monto = accion[f"ahorro_{moneda}_{alcance}"]
            if monto is None:
                continue
            con = monto["con_igv"] if moneda == "soles" else monto["con_impuesto"]
            comparable = moneda == "soles" or tipo_cambio is not None
            valor = con * (tipo_cambio if moneda == "dolares" and tipo_cambio else 1.0)
            return gravedad, grupo, 0 if comparable else 1, -valor, accion["punto"]
    return gravedad, 3, 0, 0.0, accion["punto"]


def _resumen(acciones: list[dict], total: int) -> str:
    if not acciones:
        return "No se encontraron acciones para recomendar con los recibos disponibles."
    primera = acciones[0]
    if all(primera[campo] is None for campo in _CAMPOS_DE_AHORRO):
        return f"Se encontraron {total} acciones, ninguna con un ahorro que se pueda valorar con los recibos."
    return f"La acción prioritaria es sobre «{primera['punto']}»: {primera['que_hacer']} {primera['frase_de_ahorro']}"


def priorizar_acciones(contexto: ContextoRecibos) -> dict:
    acciones = sorted(
        (_accion(h, contexto) for h in hallazgos_del_contexto(contexto)),
        key=lambda a: _clave_de_orden(a, contexto.tipo_cambio),
    )
    mostradas = acciones[:MAX_ACCIONES]
    return {
        "modo": "recibos",
        "total_acciones": len(acciones),
        "resumen": _resumen(mostradas, len(acciones)),
        "acciones": [{"orden": i, **a} for i, a in enumerate(mostradas, start=1)],
        "nota": NOTA,
    }
