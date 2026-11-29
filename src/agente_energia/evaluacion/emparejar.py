"""Emparejar hallazgos con anomalías inyectadas y medir precisión y recall (por tipo y global).

Un hallazgo corresponde a una anomalía inyectada si coinciden el tipo y el punto y sus intervalos de tiempo se
solapan, ampliando el del hallazgo con una tolerancia (los detectores trabajan por tramos de 15 min y los eventos
reales no empiezan justo en una frontera). El emparejamiento es uno a uno y prefiere el mayor solapamiento.

Cómo se cuenta:
- verdadero positivo: una anomalía inyectada con su hallazgo;
- falso negativo: una anomalía inyectada sin hallazgo;
- falso positivo: un hallazgo sin anomalía; incluye al que repite una anomalía ya emparejada (un gerente lo vería
  como una alarma de más), que además se cuenta aparte en `duplicados`.
La precisión es VP / (VP + FP) y el recall VP / (VP + FN); si el denominador es 0 la métrica es `None`, no 0 ni 1.

Sirve para cualquier origen de hallazgos (F04 `hallazgos_p_kva`, F08 `detectar_anomalias`, F07...): solo mira
`tipo`, `punto`, `inicio` y `fin`. Un hallazgo sin fechas (p. ej. `fase_muerta`) se empareja solo por tipo y punto.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import timedelta

import pandas as pd

from agente_energia.errores import ErrorDatos
from agente_energia.modelos import Hallazgo
from agente_energia.sintetico.generador import AnomaliaInyectada

TOTAL = "total"


@dataclass(frozen=True)
class MetricasEmparejamiento:
    verdaderos_positivos: int
    falsos_positivos: int
    falsos_negativos: int
    precision: float | None  # None si no hubo hallazgos
    recall: float | None  # None si no había anomalías inyectadas


@dataclass(frozen=True)
class ResultadoEmparejamiento:
    total: MetricasEmparejamiento
    por_tipo: dict[str, MetricasEmparejamiento]
    emparejados: tuple[tuple[Hallazgo, AnomaliaInyectada], ...]
    hallazgos_sin_pareja: tuple[Hallazgo, ...]
    anomalias_no_detectadas: tuple[AnomaliaInyectada, ...]
    duplicados: int  # falsos positivos que repiten una anomalía ya emparejada (subconjunto de los FP)


def _tolerancia_como_timedelta(tolerancia: pd.Timedelta | timedelta | str) -> pd.Timedelta:
    try:
        valor = pd.Timedelta(tolerancia)
    except (ValueError, TypeError) as error:
        raise ErrorDatos(
            f"ERROR: la tolerancia {tolerancia!r} no se puede leer como una duración.\n"
            "WHY: sin ella no se sabe cuánto desfase temporal se admite entre un hallazgo y la anomalía.\n"
            "FIX: pasar un pd.Timedelta, un datetime.timedelta o un texto como '30min'."
        ) from error
    if pd.isna(valor) or valor < pd.Timedelta(0):
        raise ErrorDatos(
            f"ERROR: la tolerancia {tolerancia!r} es negativa o vacía.\n"
            "WHY: una tolerancia negativa exigiría que los intervalos se solapen con holgura y rechazaría "
            "hallazgos correctos.\n"
            "FIX: usar una duración de 0 o más, por ejemplo pd.Timedelta(minutes=30)."
        )
    return valor


def _exigir_hallazgos_con_fechas_ordenadas(hallazgos: list[Hallazgo]) -> None:
    for h in hallazgos:
        if h.inicio is not None and h.fin is not None and h.fin < h.inicio:
            raise ErrorDatos(
                f"ERROR: el hallazgo {h.tipo!r} de {h.punto!r} termina ({h.fin}) antes de empezar ({h.inicio}).\n"
                "WHY: con un intervalo invertido el solapamiento temporal no tiene sentido y el emparejamiento "
                "sería arbitrario.\n"
                "FIX: corregir la herramienta que lo produjo para que inicio <= fin."
            )


def _solapamiento(h: Hallazgo, a: AnomaliaInyectada, tolerancia: pd.Timedelta) -> pd.Timedelta | None:
    """Duración del solapamiento del hallazgo (ampliado con la tolerancia) y la anomalía; None si no se tocan.

    Un extremo ausente del hallazgo se toma como ilimitado: no se puede descartar por fechas lo que no las tiene.
    """
    inicio = a.inicio if h.inicio is None else max(pd.Timestamp(h.inicio) - tolerancia, a.inicio)
    fin = a.fin if h.fin is None else min(pd.Timestamp(h.fin) + tolerancia, a.fin)
    if fin < inicio:
        return None
    return fin - inicio


def _candidatos(
    hallazgos: list[Hallazgo], anomalias: list[AnomaliaInyectada], tolerancia: pd.Timedelta
) -> list[tuple[pd.Timedelta, int, int]]:
    """Pares (solapamiento, índice del hallazgo, índice de la anomalía) con igual tipo y punto."""
    por_clave: dict[tuple[str, str], list[int]] = defaultdict(list)
    for j, a in enumerate(anomalias):
        por_clave[(a.tipo, a.punto)].append(j)
    pares = []
    for i, h in enumerate(hallazgos):
        for j in por_clave.get((h.tipo, h.punto), ()):
            solape = _solapamiento(h, anomalias[j], tolerancia)
            if solape is not None:
                pares.append((solape, i, j))
    return pares


def _asignar_uno_a_uno(pares: list[tuple[pd.Timedelta, int, int]]) -> dict[int, int]:
    """Asignación voraz por mayor solapamiento: hallazgo -> anomalía, cada uno a lo sumo una vez."""
    usados_h: set[int] = set()
    usadas_a: set[int] = set()
    asignacion: dict[int, int] = {}
    for _, i, j in sorted(pares, key=lambda par: (-par[0], par[1], par[2])):
        if i not in usados_h and j not in usadas_a:
            asignacion[i] = j
            usados_h.add(i)
            usadas_a.add(j)
    return asignacion


def _metricas(vp: int, fp: int, fn: int) -> MetricasEmparejamiento:
    return MetricasEmparejamiento(
        verdaderos_positivos=vp,
        falsos_positivos=fp,
        falsos_negativos=fn,
        precision=vp / (vp + fp) if vp + fp else None,
        recall=vp / (vp + fn) if vp + fn else None,
    )


def _contar_por_tipo(
    hallazgos: list[Hallazgo], anomalias: list[AnomaliaInyectada], asignacion: dict[int, int]
) -> dict[str, MetricasEmparejamiento]:
    tipos = sorted({h.tipo for h in hallazgos} | {a.tipo for a in anomalias})
    emparejadas = set(asignacion.values())
    por_tipo = {}
    for tipo in tipos:
        vp = sum(1 for i in asignacion if hallazgos[i].tipo == tipo)
        fp = sum(1 for i, h in enumerate(hallazgos) if h.tipo == tipo and i not in asignacion)
        fn = sum(1 for j, a in enumerate(anomalias) if a.tipo == tipo and j not in emparejadas)
        por_tipo[tipo] = _metricas(vp, fp, fn)
    return por_tipo


def _sumar(por_tipo: dict[str, MetricasEmparejamiento]) -> MetricasEmparejamiento:
    return _metricas(
        sum(m.verdaderos_positivos for m in por_tipo.values()),
        sum(m.falsos_positivos for m in por_tipo.values()),
        sum(m.falsos_negativos for m in por_tipo.values()),
    )


def emparejar(
    hallazgos: Iterable[Hallazgo],
    anomalias_inyectadas: Iterable[AnomaliaInyectada],
    tolerancia: pd.Timedelta | timedelta | str,
    tipos: Collection[str] | None = None,
) -> ResultadoEmparejamiento:
    """Empareja hallazgos con anomalías inyectadas por (tipo, punto, solapamiento temporal con tolerancia).

    `tipos` limita la evaluación a esos tipos: los hallazgos y anomalías de otros tipos se ignoran (no cuentan
    como falsos positivos ni negativos). Sin `tipos` se evalúan todos los que aparezcan.
    """
    margen = _tolerancia_como_timedelta(tolerancia)
    if isinstance(tipos, str):  # un solo tipo: no comparar por subcadena
        tipos = (tipos,)
    encontrados = [h for h in hallazgos if tipos is None or h.tipo in tipos]
    verdad = [a for a in anomalias_inyectadas if tipos is None or a.tipo in tipos]
    _exigir_hallazgos_con_fechas_ordenadas(encontrados)
    pares = _candidatos(encontrados, verdad, margen)
    asignacion = _asignar_uno_a_uno(pares)
    emparejadas = set(asignacion.values())
    sin_pareja = [i for i in range(len(encontrados)) if i not in asignacion]
    repiten_una_emparejada = {i for _, i, j in pares if i not in asignacion and j in emparejadas}
    por_tipo = _contar_por_tipo(encontrados, verdad, asignacion)
    return ResultadoEmparejamiento(
        total=_sumar(por_tipo),
        por_tipo=por_tipo,
        emparejados=tuple((encontrados[i], verdad[j]) for i, j in sorted(asignacion.items())),
        hallazgos_sin_pareja=tuple(encontrados[i] for i in sin_pareja),
        anomalias_no_detectadas=tuple(a for j, a in enumerate(verdad) if j not in emparejadas),
        duplicados=len(repiten_una_emparejada),
    )
