"""Arnés de evaluación (F12): casos sintéticos con verdad conocida y oculta, y métricas honestas de cada sistema.

Se evalúan solo los cuatro tipos de anomalía que el generador inyecta. Precisión y recall se calculan sumando los
aciertos, falsos positivos y falsos negativos de todas las corridas (no promediando razones), y una métrica sin
denominador es «n/a», no cero ni uno. Un sistema que falla en un caso suma todas sus anomalías como no encontradas.
"""

import json
import os
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from agente_energia.agente.contexto import ContextoLocal
from agente_energia.datos.esquema import ENCABEZADOS
from agente_energia.errores import ErrorDatos
from agente_energia.evaluacion.emparejar import ResultadoEmparejamiento, emparejar
from agente_energia.evaluacion.sistemas import (  # noqa: F401 (reexporta los sistemas para quien use el arnés)
    MAX_CHARS_POR_PEDIDO,
    MAX_MUESTRA_INVALIDA,
    leer_hallazgos_json,
    resumen_horario,
    resumenes_por_punto,
    sistema_agente,
    sistema_linea_base,
    sistema_llm_solo,
)
from agente_energia.evaluacion.tipos import TIPOS_EVALUADOS, Caso, RespuestaDeSistema
from agente_energia.formato import numero_es
from agente_energia.modelos import Hallazgo
from agente_energia.sintetico.generador import AnomaliaInyectada, ConfigSintetica, generar

Sistema = Callable[[Caso], RespuestaDeSistema]
TOLERANCIA_POR_DEFECTO = "30min"
COLUMNA_PUNTO = ENCABEZADOS["punto"]


# --- casos --------------------------------------------------------------------------------------------------


def generar_casos(
    sedes: int = 3, dias: int = 14, semillas: tuple[int, ...] = (1, 2), inicio: str = "2026-05-04"
) -> list[Caso]:
    """Un caso por sede y semilla. El `inicio` por defecto es un lunes: así las anomalías caen en días laborables."""
    casos = []
    for semilla in semillas:
        crudo, anomalias, _ = generar(ConfigSintetica(sedes=sedes, dias=dias, inicio=inicio, semilla=semilla))
        for k in range(1, sedes + 1):
            sede = f"S{k}"
            propio = crudo[crudo[COLUMNA_PUNTO].str.startswith(f"{sede} ")].reset_index(drop=True)
            contexto = ContextoLocal.desde_crudo(
                propio,
                nombre=f"{sede} (semilla {semilla})",
                jerarquia={f"{sede} General": (f"{sede} Chiller", f"{sede} Alumbrado 1", f"{sede} Alumbrado 2")},
            )
            casos.append(Caso(f"semilla{semilla}-{sede}", contexto, tuple(a for a in anomalias if a.sede == sede)))
    return casos


# --- métricas -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Metricas:
    verdaderos_positivos: int = 0
    falsos_positivos: int = 0
    falsos_negativos: int = 0

    @property
    def precision(self) -> float | None:
        total = self.verdaderos_positivos + self.falsos_positivos
        return self.verdaderos_positivos / total if total else None

    @property
    def recall(self) -> float | None:
        total = self.verdaderos_positivos + self.falsos_negativos
        return self.verdaderos_positivos / total if total else None

    @property
    def f1(self) -> float | None:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if p is not None and r is not None and p + r > 0 else None

    def __add__(self, otra: "Metricas") -> "Metricas":
        return Metricas(
            self.verdaderos_positivos + otra.verdaderos_positivos,
            self.falsos_positivos + otra.falsos_positivos,
            self.falsos_negativos + otra.falsos_negativos,
        )

    def a_dict(self) -> dict:
        return {
            "verdaderos_positivos": self.verdaderos_positivos,
            "falsos_positivos": self.falsos_positivos,
            "falsos_negativos": self.falsos_negativos,
            "precision": self.precision,
            "recall": self.recall,
            "f1": self.f1,
        }


@dataclass(frozen=True)
class Corrida:
    caso: str
    repeticion: int
    respuesta: RespuestaDeSistema | None  # None si el sistema falló en esta corrida
    emparejamiento: ResultadoEmparejamiento | None
    error: str | None = None
    aguas_arriba: int = 0  # hallazgos que eran el mismo evento visto por un medidor general


@dataclass(frozen=True)
class ResultadoDeSistema:
    nombre: str
    corridas: tuple[Corrida, ...]
    total: Metricas
    por_tipo: dict[str, Metricas]
    fallidas: int
    segundos_medios: float
    tokens_entrada_medios: float
    tokens_salida_medios: float
    items_invalidos: int
    informes_aprobados: float | None  # fracción de informes del agente que pasaron verificador y revisor
    cifras_respaldadas: float | None  # fracción de cifras del informe respaldadas por una herramienta
    aguas_arriba: int = 0  # hallazgos del medidor general que repetían un evento ya medido en un hijo
    extra: dict = field(default_factory=dict)

    @property
    def sin_resultados(self) -> bool:
        """Todas sus corridas fallaron: no hay nada que medir, y un recall de 0 % diría que el sistema no encontró
        nada cuando en realidad nunca llegó a analizar. Con fallas solo en parte, las métricas sí se muestran."""
        return bool(self.corridas) and self.fallidas == len(self.corridas)


def _metricas_de(emparejamiento: ResultadoEmparejamiento, tipo: str) -> Metricas:
    m = emparejamiento.por_tipo.get(tipo)
    return Metricas(m.verdaderos_positivos, m.falsos_positivos, m.falsos_negativos) if m else Metricas()


def _metricas_de_una_corrida(corrida: Corrida, caso: Caso) -> dict[str, Metricas]:
    if corrida.emparejamiento is None:  # el sistema falló: toda la verdad queda sin encontrar
        return {t: Metricas(falsos_negativos=sum(a.tipo == t for a in caso.verdad)) for t in TIPOS_EVALUADOS}
    return {t: _metricas_de(corrida.emparejamiento, t) for t in TIPOS_EVALUADOS}


def _media(valores: list[float]) -> float:
    return sum(valores) / len(valores) if valores else 0.0


def _fraccion(parte: float, todo: float) -> float | None:
    return parte / todo if todo else None


def _resumir(nombre: str, corridas: list[Corrida], casos: Mapping[str, Caso]) -> ResultadoDeSistema:
    por_tipo = {t: Metricas() for t in TIPOS_EVALUADOS}
    for corrida in corridas:
        for tipo, m in _metricas_de_una_corrida(corrida, casos[corrida.caso]).items():
            por_tipo[tipo] = por_tipo[tipo] + m
    respuestas = [c.respuesta for c in corridas if c.respuesta is not None]
    con_aprobacion = [r for r in respuestas if r.aprobado is not None]
    cifras = sum(r.cifras for r in respuestas)
    return ResultadoDeSistema(
        nombre=nombre,
        corridas=tuple(corridas),
        total=sum(por_tipo.values(), Metricas()),
        por_tipo=por_tipo,
        fallidas=sum(c.respuesta is None for c in corridas),
        segundos_medios=_media([r.segundos for r in respuestas]),
        tokens_entrada_medios=_media([r.tokens_entrada for r in respuestas]),
        tokens_salida_medios=_media([r.tokens_salida for r in respuestas]),
        items_invalidos=sum(r.items_invalidos for r in respuestas),
        informes_aprobados=_fraccion(sum(bool(r.aprobado) for r in con_aprobacion), len(con_aprobacion)),
        cifras_respaldadas=_fraccion(sum(r.cifras_respaldadas for r in respuestas), cifras),
        aguas_arriba=sum(c.aguas_arriba for c in corridas),
    )


# --- evaluación ---------------------------------------------------------------------------------------------


def _validar_tolerancia(tolerancia: str | pd.Timedelta) -> pd.Timedelta:
    try:
        valor = pd.Timedelta(tolerancia)
    except (ValueError, TypeError):
        valor = pd.NaT
    if pd.isna(valor) or valor < pd.Timedelta(0):
        raise ErrorDatos(
            f"ERROR: la tolerancia {tolerancia!r} no es una duración válida.\n"
            "WHY: sin ella no se sabe cuánto desfase se admite entre un hallazgo y la anomalía inyectada.\n"
            "FIX: usar una duración como '30min' o pd.Timedelta(minutes=30)."
        )
    return valor


def _se_solapan(h: Hallazgo, a: AnomaliaInyectada, margen: pd.Timedelta) -> bool:
    if h.inicio is None or h.fin is None:
        return False
    return pd.Timestamp(h.inicio) - margen <= a.fin and pd.Timestamp(h.fin) + margen >= a.inicio


def _es_el_mismo_evento_en_el_general(h: Hallazgo, caso: Caso, margen: pd.Timedelta) -> bool:
    """Un hallazgo en el medidor padre de una anomalía, del mismo tipo y al mismo tiempo, es ese mismo evento visto
    desde arriba: es correcto, pero no es un acierto ni un falso positivo de la verdad, que está en el hijo."""
    if caso.contexto is None:
        return False
    hijos = caso.contexto.jerarquia.get(h.punto, ())
    return any(a.tipo == h.tipo and a.punto in hijos and _se_solapan(h, a, margen) for a in caso.verdad)


def _separar_aguas_arriba(hallazgos, caso: Caso, margen: pd.Timedelta) -> tuple[list[Hallazgo], int]:
    propios = [h for h in hallazgos if not _es_el_mismo_evento_en_el_general(h, caso, margen)]
    return propios, len(hallazgos) - len(propios)


def _una_corrida(sistema: Sistema, caso: Caso, repeticion: int, tolerancia: pd.Timedelta) -> Corrida:
    try:
        respuesta = sistema(caso)
    except ErrorDatos as error:
        return Corrida(caso.nombre, repeticion, None, None, error=str(error).splitlines()[0])
    propios, aguas_arriba = _separar_aguas_arriba(respuesta.hallazgos, caso, tolerancia)
    emparejamiento = emparejar(propios, caso.verdad, tolerancia, tipos=TIPOS_EVALUADOS)
    return Corrida(caso.nombre, repeticion, respuesta, emparejamiento, aguas_arriba=aguas_arriba)


def evaluar(
    sistemas: Mapping[str, Sistema],
    casos: list[Caso],
    repeticiones: int | Mapping[str, int] = 1,
    tolerancia: str | pd.Timedelta = TOLERANCIA_POR_DEFECTO,
) -> dict[str, ResultadoDeSistema]:
    """Corre cada sistema sobre cada caso (varias veces los que no son deterministas) y puntúa contra la verdad."""
    margen = _validar_tolerancia(tolerancia)
    por_nombre = {c.nombre: c for c in casos}
    resultados = {}
    for nombre, sistema in sistemas.items():
        veces = repeticiones if isinstance(repeticiones, int) else repeticiones.get(nombre, 1)
        corridas = [_una_corrida(sistema, caso, r, margen) for caso in casos for r in range(1, veces + 1)]
        resultados[nombre] = _resumir(nombre, corridas, por_nombre)
    return resultados


# --- informe ------------------------------------------------------------------------------------------------


def _pct(valor: float | None) -> str:
    return "n/a" if valor is None else f"{numero_es(100 * valor, 1)} %"


@dataclass(frozen=True)
class _Visibles:
    precision: float | None
    recall: float | None
    f1: float | None


def _visible(m: Metricas, r: ResultadoDeSistema) -> _Visibles:
    """Las razones que se muestran: ninguna si el sistema nunca llegó a analizar (todas sus corridas fallaron)."""
    return _Visibles(None, None, None) if r.sin_resultados else _Visibles(m.precision, m.recall, m.f1)


def _metricas_a_dict(m: Metricas, r: ResultadoDeSistema) -> dict:
    datos = m.a_dict()
    if r.sin_resultados:
        datos.update(precision=None, recall=None, f1=None)
    return datos


def tabla_markdown(resultados: Mapping[str, ResultadoDeSistema]) -> str:
    general = [
        "| Sistema | Corridas | Fallidas | Precisión | Recall | F1 | Tiempo medio (s) | Tokens de entrada | "
        "JSON inválido | Informes aprobados | Cifras respaldadas | Mismo evento en el general |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    detalle = [
        "| Sistema | Tipo | Aciertos | Falsos positivos | No encontradas | Precisión | Recall |",
        "|---|---|---|---|---|---|---|",
    ]
    for nombre, r in resultados.items():
        total = _visible(r.total, r)
        general.append(
            f"| {nombre} | {len(r.corridas)} | {r.fallidas} | {_pct(total.precision)} | {_pct(total.recall)} | "
            f"{_pct(total.f1)} | {numero_es(r.segundos_medios, 1)} | {numero_es(r.tokens_entrada_medios)} | "
            f"{r.items_invalidos} | {_pct(r.informes_aprobados)} | {_pct(r.cifras_respaldadas)} | {r.aguas_arriba} |"
        )
        for tipo, m in r.por_tipo.items():
            v = _visible(m, r)
            detalle.append(
                f"| {nombre} | {tipo} | {m.verdaderos_positivos} | {m.falsos_positivos} | {m.falsos_negativos} | "
                f"{_pct(v.precision)} | {_pct(v.recall)} |"
            )
    return "\n".join(general) + "\n\n" + "\n".join(detalle) + "\n"


def guardar_json(resultados: Mapping[str, ResultadoDeSistema], ruta: str | Path) -> Path:
    """Guarda las métricas (sin las respuestas de los modelos) de forma atómica."""
    destino = Path(ruta)
    destino.parent.mkdir(parents=True, exist_ok=True)
    datos = {
        nombre: {
            "total": _metricas_a_dict(r.total, r),
            "por_tipo": {t: _metricas_a_dict(m, r) for t, m in r.por_tipo.items()},
            "corridas": len(r.corridas),
            "fallidas": r.fallidas,
            "sin_resultados": r.sin_resultados,
            "segundos_medios": round(r.segundos_medios, 2),
            "tokens_entrada_medios": round(r.tokens_entrada_medios),
            "tokens_salida_medios": round(r.tokens_salida_medios),
            "items_invalidos": r.items_invalidos,
            "informes_aprobados": r.informes_aprobados,
            "cifras_respaldadas": r.cifras_respaldadas,
            "aguas_arriba": r.aguas_arriba,
            "errores": [c.error for c in r.corridas if c.error],
            "muestras_invalidas": [
                {"caso": c.caso, "repeticion": c.repeticion, "texto_final": c.respuesta.muestra_invalida}
                for c in r.corridas
                if c.respuesta is not None and c.respuesta.muestra_invalida
            ],
        }
        for nombre, r in resultados.items()
    }
    descriptor, temporal = tempfile.mkstemp(dir=destino.parent, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as archivo:
            json.dump(datos, archivo, ensure_ascii=False, indent=2)
        os.replace(temporal, destino)
    except BaseException:
        Path(temporal).unlink(missing_ok=True)
        raise
    return destino
