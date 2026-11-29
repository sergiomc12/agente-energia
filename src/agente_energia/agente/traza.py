"""Traza JSONL de un análisis completo: resumen, una línea por herramienta, verificación, veredicto y respuesta.

Escribe en claro lo que devolvieron las herramientas, que son datos del cliente: la carpeta de trazas debe quedar
fuera del repositorio (la aplicación solo escribe si se le pide una carpeta). El nombre del archivo lo decide quien
llama; nada de lo que escribe el modelo o el usuario entra en la ruta.
"""

import json
import os
import tempfile
from pathlib import Path

from agente_energia.agente.flujo import ResultadoAnalisis

MAX_CHARS_PREGUNTA = 500


def escribir_traza(resultado: ResultadoAnalisis, ruta: str | Path, etiqueta: str = "", pregunta: str = "") -> Path:
    """Escribe la traza de forma atómica (archivo temporal y renombrado) y devuelve la ruta."""
    destino = Path(ruta)
    destino.parent.mkdir(parents=True, exist_ok=True)
    lineas = [
        _resumen(resultado, etiqueta, pregunta),
        *_pasos(resultado),
        _verificacion(resultado),
        _veredicto(resultado),
        {"tipo": "respuesta", "texto": resultado.texto},
    ]
    descriptor, temporal = tempfile.mkstemp(dir=destino.parent, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as archivo:
            archivo.write("\n".join(json.dumps(linea, ensure_ascii=False, default=str) for linea in lineas) + "\n")
        os.replace(temporal, destino)
    except BaseException:
        Path(temporal).unlink(missing_ok=True)
        raise
    return destino


def _resumen(r: ResultadoAnalisis, etiqueta: str, pregunta: str) -> dict:
    return {
        "tipo": "resumen",
        "etiqueta": etiqueta,
        "pregunta": pregunta[:MAX_CHARS_PREGUNTA],
        "aprobado": r.aprobado,
        "correcciones": r.correcciones,
        "llamadas": len(r.traza),
        "tokens_entrada": r.tokens_entrada,
        "tokens_salida": r.tokens_salida,
        "segundos": round(r.segundos, 3),
        "segundos_modelo": round(r.segundos_modelo, 3),
        "terminado_por": r.terminado_por,
        "advertencias": list(r.advertencias),
    }


def _pasos(r: ResultadoAnalisis) -> list[dict]:
    return [
        {
            "tipo": "herramienta",
            "indice": p.indice,
            "herramienta": str(p.herramienta),
            "argumentos": p.argumentos,
            "ok": p.ok,
            "repetida": p.repetida,
            "segundos": round(p.segundos, 4),
            "resultado": p.texto,
        }
        for p in r.traza
    ]


def _verificacion(r: ResultadoAnalisis) -> dict:
    v = r.verificacion
    return {
        "tipo": "verificacion",
        "aprobado": v.aprobado,
        "omitidos": list(v.omitidos),
        "demasiado_largo": v.demasiado_largo,
        "cifras": [
            {"texto": c.texto, "unidad": c.unidad, "respaldada": c.respaldada, "fuente": c.fuente} for c in v.cifras
        ],
    }


def _veredicto(r: ResultadoAnalisis) -> dict:
    v = r.veredicto
    if v is None:
        return {"tipo": "veredicto", "revisado": False}
    return {
        "tipo": "veredicto",
        "revisado": True,
        "valido": v.valido,
        "aprobado": v.aprobado,
        "puntajes": dict(v.puntajes),
        "observaciones": list(v.observaciones),
        "motivo": v.motivo,
    }
