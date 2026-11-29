"""Simulador de ahorro de reactiva: kvar libres necesarios y kvarh evitados al mes.

Supuestos (también escritos en cada resultado): seguimiento perfecto hasta la tan φ objetivo, limitado por los
kvar libres; el perfil instantáneo (kW y kvar) solo reparte cuánto se podría quitar y cuándo, y el exceso sale de
los contadores; no se ven las pérdidas reactivas de los transformadores.
"""

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from agente_energia.formato import numero_es
from agente_energia.herramientas.reactiva_base import (
    AVISO_ESCALA_SERIE,
    EXCESO_DESPRECIABLE_KVARH,
    MIN_FILAS_SIMULACION,
    NAN,
    TAN_PHI_OBJETIVO,
    TOLERANCIA_FLOTANTE,
    TOLERANCIA_SERIE,
    ReactivaMensual,
    describir_regla,
    reactiva_mensual,
    seleccionar,
    validar_kvar,
    validar_tan_phi,
)


@dataclass(frozen=True)
class SimulacionMes:
    """Simulación de un mes (cifras llevadas a un mes completo): exceso, kvarh evitados y kvar libres necesarios."""

    mes: str
    completo: bool
    exceso_kvarh_mes: float
    evitados_kvarh_mes: float
    residual_kvarh_mes: float
    kvar_libres_necesarios: float
    cubre_todo: bool
    escala_serie: float


@dataclass(frozen=True)
class SimulacionReactiva:
    """Cuántos kvar libres hacen falta para llevar el exceso a cero y cuántos kvarh se evitan al mes.

    Las cifras mensuales promedian los meses completos (o, si no hay ninguno, el periodo parcial proyectado a un
    mes: `base_mensual`). `kvar_libres` es el tope dado (None = sin tope). `kvar_libres_necesarios` es el peor mes
    y es NaN si el perfil instantáneo no explica todo el exceso de los contadores (`cubre_todo` False).
    """

    punto: str
    determinable: bool
    motivo: str
    tan_phi_objetivo: float
    kvar_libres: float | None
    kvar_libres_necesarios: float = NAN
    exceso_kvarh_mes: float = NAN
    kvarh_evitados_mes: float = NAN
    exceso_residual_kvarh_mes: float = NAN
    base_mensual: str = ""
    cubre_todo: bool = False
    meses_evaluados: int = 0
    meses_completos: int = 0
    meses_con_exceso: int = 0
    meses: tuple[SimulacionMes, ...] = ()
    supuestos: tuple[str, ...] = ()


def _libres_para(r: np.ndarray, objetivo_medio: float) -> float:
    """Menor tope L con media(mín(r, L)) >= objetivo_medio (r >= 0); NaN si ni sin tope se alcanza."""
    n = len(r)
    orden = np.sort(r)
    acumulado = np.concatenate(([0.0], np.cumsum(orden)))
    valores = (acumulado[:-1] + orden * (n - np.arange(n))) / n  # media(mín(r, L)) con L = cada valor ordenado
    k = int(np.searchsorted(valores, objetivo_medio * (1 - TOLERANCIA_FLOTANTE)))
    if k >= n:
        return NAN
    return float(max(0.0, (objetivo_medio * n - acumulado[k]) / (n - k)))


def _reactiva_sobre_objetivo(grupo: pd.DataFrame, tan_phi_objetivo: float) -> np.ndarray:
    """kvar de cada lectura por encima de tan φ objetivo × kW (lo que la compensación tendría que quitar)."""
    validas = grupo.dropna(subset=["kw", "kvar"])
    sobra = validas["kvar"] - tan_phi_objetivo * validas["kw"].clip(lower=0)
    return sobra.clip(lower=0).to_numpy(dtype=float)


def _media_con_tope(r: np.ndarray, tope: float | None) -> float:
    return float(r.mean() if tope is None else np.minimum(r, tope).mean())


def _simular_mes(fila: ReactivaMensual, grupo: pd.DataFrame | None, tan_phi_objetivo: float, tope: float | None):
    """SimulacionMes de un mes con exceso determinable, o None si no hay lecturas instantáneas suficientes."""
    exceso = fila.exceso_kvarh_mes_equivalente
    if math.isnan(exceso):  # un mes con una sola lectura: no hay con qué proyectarlo
        return None
    if exceso <= EXCESO_DESPRECIABLE_KVARH:
        return SimulacionMes(fila.mes, fila.completo, 0.0, 0.0, 0.0, 0.0, True, 1.0)
    r = _reactiva_sobre_objetivo(grupo, tan_phi_objetivo) if grupo is not None else np.array([])
    if len(r) < MIN_FILAS_SIMULACION:
        return None
    horas_mes = pd.Period(fila.mes).days_in_month * 24
    horas = horas_mes * (fila.cobertura_pct / 100 if fila.completo else 1.0)
    objetivo_medio = exceso / horas
    escala = objetivo_medio / r.mean() if r.mean() > 0 else math.inf
    cubre = escala <= 1 + TOLERANCIA_SERIE
    if cubre:
        r = r * max(1.0, escala)
    evitados = min(exceso, _media_con_tope(r, tope) * horas)
    necesarios = _libres_para(r, objetivo_medio) if cubre else NAN
    return SimulacionMes(
        fila.mes, fila.completo, exceso, evitados, exceso - evitados, necesarios, cubre, float(max(1.0, escala))
    )


def _supuestos_simulacion(tan_phi_objetivo, restar, tope, meses_base, base_mensual) -> tuple[str, ...]:
    supuestos = [
        "Seguimiento perfecto: la compensación adicional sigue a la reactiva minuto a minuto hasta llevar la "
        f"tan φ al objetivo de {numero_es(tan_phi_objetivo, 2)}, sin pasar de los kvar libres.",
        f"Regla de cobro supuesta: {describir_regla(tan_phi_objetivo, restar)}.",
        "No ve las pérdidas reactivas de los transformadores ni la reactiva de cargas sin medir: el exceso real a "
        "eliminar puede ser algo mayor.",
        "El perfil minuto a minuto reparte el exceso que miden los contadores, así que hereda los errores de medida.",
    ]
    if tope is None:
        supuestos.append(
            "Sin tope de capacidad: los «kvar libres necesarios» son la compensación adicional que debería poder dar; "
            "compararla con la capacidad real del banco."
        )
    else:
        supuestos.append(f"Tope de {numero_es(tope, 1)} kvar libres de compensación adicional.")
    escala = max((m.escala_serie for m in meses_base if m.cubre_todo), default=1.0)
    if escala > AVISO_ESCALA_SERIE:
        supuestos.append(
            f"El perfil instantáneo se amplió hasta un {numero_es(100 * (escala - 1), 1)} % para cuadrar con el "
            f"contador (máximo tolerado {numero_es(100 * TOLERANCIA_SERIE, 0)} %)."
        )
    if not all(m.cubre_todo for m in meses_base):
        supuestos.append(
            "El perfil instantáneo no explica todo el exceso de los contadores: los kvar libres necesarios no se "
            "pueden determinar y lo evitado es solo lo que el perfil permite."
        )
    if base_mensual != "meses_completos":
        supuestos.append("El exceso se proyectó de un periodo parcial (menos de un mes completo) a un mes.")
    return tuple(supuestos)


def _agregar_simulacion(punto, tan_phi_objetivo, restar, tope, meses: tuple[SimulacionMes, ...]) -> SimulacionReactiva:
    completos = [m for m in meses if m.completo]
    base = completos or list(meses)
    base_mensual = "meses_completos" if completos else "periodo_parcial_proyectado"
    cubre = all(m.cubre_todo for m in base)

    def media(atributo: str) -> float:
        return float(np.mean([getattr(m, atributo) for m in base]))

    return SimulacionReactiva(
        punto=punto,
        determinable=True,
        motivo="",
        tan_phi_objetivo=tan_phi_objetivo,
        kvar_libres=tope,
        kvar_libres_necesarios=max(m.kvar_libres_necesarios for m in base) if cubre else NAN,
        exceso_kvarh_mes=media("exceso_kvarh_mes"),
        kvarh_evitados_mes=media("evitados_kvarh_mes"),
        exceso_residual_kvarh_mes=media("residual_kvarh_mes"),
        base_mensual=base_mensual,
        cubre_todo=cubre,
        meses_evaluados=len(meses),
        meses_completos=len(completos),
        meses_con_exceso=sum(m.exceso_kvarh_mes > EXCESO_DESPRECIABLE_KVARH for m in meses),
        meses=meses,
        supuestos=_supuestos_simulacion(tan_phi_objetivo, restar, tope, base, base_mensual),
    )


def simular_ahorro(
    df: pd.DataFrame,
    punto: str,
    *,
    kvar_libres: float | None = None,
    tan_phi_objetivo: float = TAN_PHI_OBJETIVO,
    restar_capacitiva: bool = False,
) -> SimulacionReactiva:
    """Cuántos kvar libres necesita `punto` para llevar su exceso a cero y cuántos kvarh al mes se evitan.

    Supuestos (escritos en `supuestos`): seguimiento perfecto hasta la tan φ objetivo, limitado por `kvar_libres`
    (None = sin tope), y que no se ven las pérdidas reactivas de los transformadores. El exceso sale de los
    contadores y el perfil instantáneo (kW y kvar) solo reparte cuánto se podría quitar y cuándo. Para pasar los
    kvarh evitados a soles usar `ahorro.valor_exceso_reactiva`.
    """
    tan_phi_objetivo = validar_tan_phi(tan_phi_objetivo)
    tope = None if kvar_libres is None else validar_kvar(kvar_libres, "kvar_libres", positivo=False)
    sub = seleccionar(df, [punto])
    filas = [
        f
        for f in reactiva_mensual(sub, tan_phi_objetivo=tan_phi_objetivo, restar_capacitiva=restar_capacitiva)
        if f.exceso_determinable
    ]
    if not filas:
        return SimulacionReactiva(
            punto, False, "el punto no tiene energía reactiva (contador inductivo) que permita calcular un exceso.",
            tan_phi_objetivo, tope,
        )  # fmt: skip
    por_mes = {m: g for m, g in sub.groupby(sub["ts"].dt.to_period("M").astype(str).to_numpy())}
    meses = tuple(
        m for m in (_simular_mes(f, por_mes.get(f.mes), tan_phi_objetivo, tope) for f in filas) if m is not None
    )
    if not meses:
        return SimulacionReactiva(
            punto, False, "faltan lecturas instantáneas (kW y kvar) para repartir el exceso de reactiva.",
            tan_phi_objetivo, tope,
        )  # fmt: skip
    return _agregar_simulacion(punto, tan_phi_objetivo, restar_capacitiva, tope, meses)
