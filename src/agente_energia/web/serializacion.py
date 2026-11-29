"""Conversión de los resultados del agente a estructuras JSON para la interfaz web.

Lo que sale hacia el navegador es JSON estricto: sin NaN ni infinitos, sin sustitutos UTF-16 sueltos (que el modelo
puede escribir) y con topes de tamaño en lo que no tiene límite (argumentos y errores del modelo). El panel muestra
lo que el modelo VIO de cada herramienta (ya acotado), no el contenido completo.
"""

import json
import math

from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.flujo import ResultadoAnalisis
from agente_energia.agente.revisor import Veredicto
from agente_energia.agente.verificador import ResultadoVerificacion

MAX_CHARS_ARGUMENTOS = 2000
MAX_CHARS_ERROR = 2000
MAX_CHARS_NOMBRE = 80


def limpio(nodo):
    """Copia segura para JSON estricto: textos sin sustitutos sueltos y números finitos."""
    if isinstance(nodo, str):
        return nodo.encode("utf-8", "replace").decode("utf-8")
    if isinstance(nodo, dict):
        return {limpio(str(k)): limpio(v) for k, v in nodo.items()}
    if isinstance(nodo, (list, tuple)):
        return [limpio(v) for v in nodo]
    if isinstance(nodo, float) and not math.isfinite(nodo):
        return None
    return nodo


def _argumentos(argumentos: dict | None):
    if argumentos is None:
        return None
    texto = json.dumps(argumentos, ensure_ascii=False, default=str)
    return argumentos if len(texto) <= MAX_CHARS_ARGUMENTOS else {"_recortado": texto[:MAX_CHARS_ARGUMENTOS]}


def _lo_que_vio_el_modelo(paso: PasoTraza):
    if not paso.ok:
        return None
    try:
        return json.loads(paso.texto)
    except (ValueError, RecursionError):
        return paso.contenido


def paso_a_dict(paso: PasoTraza) -> dict:
    return limpio(
        {
            "indice": paso.indice,
            "herramienta": str(paso.herramienta)[:MAX_CHARS_NOMBRE],
            "argumentos": _argumentos(paso.argumentos),
            "ok": paso.ok,
            "repetida": paso.repetida,
            "segundos": round(paso.segundos, 3),
            "resultado": _lo_que_vio_el_modelo(paso),
            "error": None if paso.ok else paso.texto[:MAX_CHARS_ERROR],
        }
    )


def _verificacion_a_dict(v: ResultadoVerificacion) -> dict:
    return {
        "aprobado": v.aprobado,
        "omitidos": list(v.omitidos),
        "demasiado_largo": v.demasiado_largo,
        "cifras": [
            {"texto": c.texto, "unidad": c.unidad, "respaldada": c.respaldada, "fuente": c.fuente, "paso": c.paso}
            for c in v.cifras
        ],
    }


def _veredicto_a_dict(v: Veredicto | None) -> dict | None:
    if v is None:
        return None
    return {
        "valido": v.valido,
        "aprobado": v.aprobado,
        "puntajes": dict(v.puntajes),
        "observaciones": list(v.observaciones),
        "motivo": v.motivo,
        "intentos": v.intentos,
    }


def resultado_a_dict(r: ResultadoAnalisis) -> dict:
    return limpio(
        {
            "texto": r.texto,
            "aprobado": r.aprobado,
            "correcciones": r.correcciones,
            "advertencias": list(r.advertencias),
            "terminado_por": r.terminado_por,
            "traza": [paso_a_dict(p) for p in r.traza],
            "verificacion": _verificacion_a_dict(r.verificacion),
            "veredicto": _veredicto_a_dict(r.veredicto),
            "costo": {
                "llamadas": len(r.traza),
                "tokens_entrada": r.tokens_entrada,
                "tokens_salida": r.tokens_salida,
                "segundos": round(r.segundos, 1),
                "segundos_modelo": round(r.segundos_modelo, 1),
            },
        }
    )
