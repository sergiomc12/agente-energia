"""Herramientas de hallazgos del agente: anomalías de consumo, reactiva y acciones priorizadas en soles.

El modelo nunca valora ni ordena: `priorizar_acciones` junta los hallazgos de las demás herramientas, los convierte
en soles con la tarifa del local (si la hay) y los ordena con reglas fijas. El modelo solo redacta lo que sale de aquí.
"""

import warnings

from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.salidas import en_cache, exigir_punto, hallazgo_a_dict, una_linea
from agente_energia.errores import ErrorDatos
from agente_energia.formato import soles_es
from agente_energia.herramientas.ahorro import EstimacionAhorro, Monto, ahorro_de_hallazgo
from agente_energia.herramientas.anomalias import ResultadoAnomalias, analizar_anomalias
from agente_energia.herramientas.anomalias_perfil import AvisoAnomalias
from agente_energia.herramientas.calidad import hallazgos_fase_muerta, hallazgos_p_kva
from agente_energia.herramientas.reactiva import hallazgos_reactiva
from agente_energia.herramientas.reactiva_base import TAN_PHI_OBJETIVO, describir_regla
from agente_energia.modelos import Hallazgo

MAX_HALLAZGOS_MOSTRADOS = 12
MAX_ACCIONES = 8
MAX_AVISOS = 10
MAX_SUPUESTOS = 3
MAX_CHARS_POR_QUE = 350
MAX_CHARS_SUPUESTO = 200
TAN_PHI_MAXIMO = 2.0
TIPOS_DE_ANOMALIA = ("consumo_nocturno", "pico_hora_punta", "contador_plano", "desviacion_sostenida")
ORDEN_SEVERIDAD = {"alta": 0, "media": 1, "baja": 2}
NOTA_REACTIVA = (
    "Si la factura mide la suma de varios medidores, el exceso de un medidor aislado no es el facturado: "
    "el ahorro se estima sobre el punto de facturación del local cuando se conoce."
)
NOTA_SIN_TARIFA = (
    "No hay tarifa configurada para este local, así que no se puede valorar en soles: las acciones van "
    "ordenadas por gravedad. Con la tarifa del recibo (precios de energía, demanda y reactiva) se valoran."
)


# --- resultados cacheados ------------------------------------------------------------------------------------------


def _calidad(contexto: ContextoLocal) -> list[Hallazgo]:
    return en_cache(
        contexto, "hallazgos_de_calidad", lambda: [*hallazgos_p_kva(contexto.df), *hallazgos_fase_muerta(contexto.df)]
    )


def _anomalias(contexto: ContextoLocal) -> ResultadoAnomalias:
    def calcular() -> ResultadoAnomalias:
        lecturas_imposibles = [h for h in _calidad(contexto) if h.tipo == "lectura_imposible"]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", AvisoAnomalias)  # los avisos viajan en el resultado, no por stderr
            return analizar_anomalias(contexto.df, contexto.horario_cerrado, contexto.calendario, lecturas_imposibles)

    return en_cache(contexto, "anomalias", calcular)


def _puntos_de_facturacion(contexto: ContextoLocal) -> list[str] | None:
    if contexto.punto_facturacion:
        return [contexto.punto_facturacion]
    return list(contexto.puntos_de_entrada) or None


def _reactiva(contexto: ContextoLocal, tan_phi: float) -> list[Hallazgo]:
    def calcular() -> list[Hallazgo]:
        return hallazgos_reactiva(
            contexto.df,
            puntos=_puntos_de_facturacion(contexto),
            tan_phi_objetivo=tan_phi,
            hijos=contexto.jerarquia or None,
            capacidad_kvar=contexto.capacidad_kvar or None,
            punto_facturacion=contexto.punto_facturacion,
        )

    return en_cache(contexto, f"reactiva|{tan_phi}", calcular)


def tiene_reactiva(contexto: ContextoLocal) -> bool:
    """Si los datos traen potencia o energía reactiva: sin ella no se ofrece la herramienta."""
    columnas = [c for c in ("kvar", "kvarh_adelante") if c in contexto.df.columns]
    return any(contexto.df[c].notna().any() for c in columnas)


# --- detectar_anomalias ----------------------------------------------------------------------------------------------


def _hora(horas: float) -> str:
    return f"{int(horas):02d}:{int(round((horas % 1) * 60)):02d}"


def _exceso(h: Hallazgo) -> float:
    valor = h.evidencia.get("exceso_kwh", 0)
    return float(valor) if isinstance(valor, (int, float)) else 0.0


def detectar_anomalias(contexto: ContextoLocal, tipo: str | None = None, punto: str | None = None) -> dict:
    if punto is not None:
        exigir_punto(contexto, punto)
    resultado = _anomalias(contexto)
    hallazgos = [
        h
        for h in resultado.hallazgos
        if h.tipo in TIPOS_DE_ANOMALIA and (tipo is None or h.tipo == tipo) and (punto is None or h.punto == punto)
    ]
    ordenados = sorted(hallazgos, key=lambda h: (ORDEN_SEVERIDAD[h.severidad], -_exceso(h), h.punto))
    mostrados = ordenados[:MAX_HALLAZGOS_MOSTRADOS]
    horario = resultado.horario_cerrado
    return {
        "total": len(ordenados),
        "mostrados": len(mostrados),
        "omitidos": len(ordenados) - len(mostrados),
        "hallazgos": [hallazgo_a_dict(h, compacto=True) for h in mostrados],
        "avisos": [una_linea(a, 300) for a in resultado.avisos[:MAX_AVISOS]],
        "horario_cerrado": f"{_hora(horario[0])} a {_hora(horario[1])}" if horario else None,
        "puntos_no_determinables": [una_linea(p) for p in resultado.puntos_no_determinables],
        "nota": (
            "Cada punto se mide contra su propia base. Un hecho de un tablero aparece también en el medidor general "
            "que lo contiene: no sumar sus excesos."
        ),
    }


# --- analizar_reactiva -------------------------------------------------------------------------------------------


def analizar_reactiva(contexto: ContextoLocal, tan_phi_objetivo: float = TAN_PHI_OBJETIVO) -> dict:
    if isinstance(tan_phi_objetivo, bool) or not 0 <= tan_phi_objetivo <= TAN_PHI_MAXIMO:
        raise ErrorDatos(
            f"ERROR: tan_phi_objetivo debe estar entre 0 y {TAN_PHI_MAXIMO} y llegó {tan_phi_objetivo!r}.\n"
            "WHY: es cuánta reactiva por kWh tolera el cobro; fuera de ese rango no tiene sentido físico.\n"
            "FIX: usar el valor del recibo o del contrato (0,30 por defecto)."
        )
    hallazgos = _reactiva(contexto, float(tan_phi_objetivo))
    return {
        "regla": describir_regla(float(tan_phi_objetivo)),
        "evaluado_sobre": _puntos_de_facturacion(contexto) or "todos los puntos",
        "hallazgos": [hallazgo_a_dict(h, compacto=True) for h in hallazgos[:MAX_HALLAZGOS_MOSTRADOS]],
        "nota": NOTA_REACTIVA,
    }


# --- priorizar_acciones ------------------------------------------------------------------------------------------


def _que_hacer(h: Hallazgo) -> str:
    punto = f"«{una_linea(h.punto)}»"
    if h.tipo == "desviacion_sostenida":
        if h.evidencia.get("sentido") == "bajo":
            return f"Confirmar que {punto} no esté fuera de servicio: consume menos de lo normal en ese tramo."
        return f"Revisar por qué {punto} consume más de lo normal en ese tramo y corregir la causa."
    plantillas = {
        "consumo_nocturno": f"Revisar por qué {punto} consume fuera del horario normal y apagarlo o programarlo.",
        "pico_hora_punta": f"Reducir o diferir la carga de {punto} en hora punta: la energía y la demanda cuestan más.",
        "contador_plano": f"Revisar el medidor de {punto}: dejó de registrar energía mientras había carga.",
        "exceso_reactiva": f"Reducir el exceso de reactiva de {punto}: revisar su banco de condensadores y su control.",
        "banco_condensadores": f"Revisar el banco de condensadores de {punto}: opera por debajo de su capacidad.",
        "lectura_imposible": f"Corregir la medición de {punto} (escala o transformador de corriente) antes de usarla.",
        "fase_muerta": f"Revisar la medición de {punto}: una fase marca casi cero con carga y subestima sus kW y kWh.",
    }
    return plantillas.get(h.tipo, f"Revisar {punto}.")


def _monto(monto: Monto | None) -> dict | None:
    if monto is None or monto.con_igv <= 0:
        return None
    return {"sin_igv": round(monto.sin_igv, 2), "con_igv": round(monto.con_igv, 2)}


def _estimar(h: Hallazgo, contexto: ContextoLocal) -> EstimacionAhorro | None:
    if contexto.tarifa is None:
        return None
    try:
        return ahorro_de_hallazgo(h, contexto.tarifa)
    except ErrorDatos:
        return None


def _frase_de_ahorro(accion: dict, hay_tarifa: bool) -> str:
    """El ahorro escrito por el código con el alcance correcto: el modelo la copia y no puede confundir el año con
    el mes ni con el total de un evento."""
    if not hay_tarifa:
        return "No se puede valorar en soles porque no hay tarifa configurada para este local."
    partes = []
    for campo, alcance in (("ahorro_soles_anio", "al año"), ("ahorro_soles_mes", "al mes")):
        monto = accion[campo]
        if monto is not None:
            partes.append(
                f"{soles_es(monto['con_igv'])} {alcance} con IGV ({soles_es(monto['sin_igv'])} sin IGV), "
                "suponiendo que se repite"
            )
            break
    evento = accion["ahorro_soles_evento"]
    if evento is not None:
        partes.append(
            f"{soles_es(evento['con_igv'])} con IGV en el evento o periodo analizado "
            f"({soles_es(evento['sin_igv'])} sin IGV); un hecho puntual no se anualiza"
        )
    if not partes:
        return "Esta acción no tiene un ahorro directo en soles: es un problema de medición o falta información."
    return "Ahorro estimado: " + "; ".join(partes) + "."


def _accion(h: Hallazgo, contexto: ContextoLocal) -> dict:
    accion = _datos_de_la_accion(h, _estimar(h, contexto))
    accion["frase_de_ahorro"] = _frase_de_ahorro(accion, contexto.tarifa is not None)
    return accion


def _datos_de_la_accion(h: Hallazgo, estimacion: EstimacionAhorro | None) -> dict:
    return {
        "tipo": h.tipo,
        "punto": una_linea(h.punto),
        "severidad": h.severidad,
        "que_hacer": _que_hacer(h),
        "por_que": una_linea(h.explicacion, MAX_CHARS_POR_QUE),
        "inicio": h.inicio.isoformat(sep=" ", timespec="minutes") if h.inicio is not None else None,
        "fin": h.fin.isoformat(sep=" ", timespec="minutes") if h.fin is not None else None,
        "ahorro_soles_evento": _monto(estimacion.soles_evento) if estimacion else None,
        "ahorro_soles_mes": _monto(estimacion.soles_mes) if estimacion else None,
        "ahorro_soles_anio": _monto(estimacion.soles_anio) if estimacion else None,
        "confianza": estimacion.confianza if estimacion else None,
        "supuestos": [
            una_linea(s, MAX_CHARS_SUPUESTO) for s in (estimacion.supuestos[:MAX_SUPUESTOS] if estimacion else [])
        ],
    }


def _clave_de_orden(accion: dict) -> tuple:
    """Primero las que tienen ahorro anualizado, luego mensual, luego de un evento, y al final las que no se
    valoran; dentro de cada grupo, de mayor a menor dinero y de más a menos grave."""
    for grupo, campo in enumerate(("ahorro_soles_anio", "ahorro_soles_mes", "ahorro_soles_evento")):
        monto = accion[campo]
        if monto is not None:
            return grupo, -monto["con_igv"], ORDEN_SEVERIDAD[accion["severidad"]], accion["punto"]
    return 3, 0.0, ORDEN_SEVERIDAD[accion["severidad"]], accion["punto"]


def _resumen(acciones: list[dict], total: int, hay_tarifa: bool) -> str:
    """Las dos frases iniciales del informe, escritas por el código con la acción más valiosa."""
    if not acciones:
        return "No se encontraron acciones para recomendar con los datos disponibles."
    if not hay_tarifa:
        return (
            f"Se encontraron {total} acciones; sin tarifa no se pueden valorar en soles y van ordenadas por gravedad."
        )
    primera = acciones[0]
    if all(primera[campo] is None for campo in ("ahorro_soles_anio", "ahorro_soles_mes", "ahorro_soles_evento")):
        return f"Se encontraron {total} acciones, ninguna con un ahorro que se pueda valorar en soles."
    return f"La acción más valiosa es sobre «{primera['punto']}»: {primera['que_hacer']} {primera['frase_de_ahorro']}"


def priorizar_acciones(contexto: ContextoLocal) -> dict:
    hallazgos = [
        *[h for h in _anomalias(contexto).hallazgos if h.tipo in TIPOS_DE_ANOMALIA],
        *(_reactiva(contexto, TAN_PHI_OBJETIVO) if tiene_reactiva(contexto) else []),
        *_calidad(contexto),
    ]
    acciones = sorted((_accion(h, contexto) for h in hallazgos), key=_clave_de_orden)
    mostradas = acciones[:MAX_ACCIONES]
    for orden, accion in enumerate(mostradas, start=1):
        accion["orden"] = orden
    return {
        "sin_tarifa": contexto.tarifa is None,
        "total_acciones": len(acciones),
        "resumen": _resumen(mostradas, len(acciones), contexto.tarifa is not None),
        "acciones": [{"orden": a["orden"], **{k: v for k, v in a.items() if k != "orden"}} for a in mostradas],
        "nota": (
            NOTA_SIN_TARIFA
            if contexto.tarifa is None
            else "Montos en soles, con y sin IGV. Un hecho puntual no se anualiza: solo lo que se repite o sigue."
        ),
    }
