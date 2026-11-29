"""F07: energía reactiva, exceso que cobra la factura, origen, banco de condensadores y ahorro simulado.

API pública de F07 (las piezas viven en `reactiva_base`, `reactiva_banco` y `reactiva_simulador`):
`reactiva_mensual`, `punto_total`, `origen_inductivo`, `factor_potencia_con_carga`, `perfil_banco`,
`simular_ahorro` y `hallazgos_reactiva`. Convenciones y supuestos de la regla de cobro: ver `reactiva_base`.

El exceso se cobra en el punto de facturación, que puede ser la suma de varios generales (`punto_total`): el
exceso de un medidor aislado, de un padre o de sus hijos no es el facturado y nunca se suman entre sí.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd

from agente_energia.formato import numero_es
from agente_energia.herramientas.reactiva_banco import PerfilBanco, perfil_banco
from agente_energia.herramientas.reactiva_base import (
    EXCESO_DESPRECIABLE_KVARH,
    FRACCION_CARGA_PROPIA,
    FRACCION_EXCESO_ALTA,
    FRACCION_EXCESO_MEDIA,
    NAN,
    TAN_PHI_OBJETIVO,
    TOLERANCIA_NEUTRO,
    Evidencia,
    ReactivaMensual,
    describir_regla,
    energias_mensuales,
    fallo,
    numero_valido,
    punto_total,
    reactiva_mensual,
    seleccionar,
    tan_y_factor,
    validar_kvar,
    validar_tan_phi,
)
from agente_energia.herramientas.reactiva_simulador import SimulacionReactiva, simular_ahorro
from agente_energia.modelos import Hallazgo, Severidad

__all__ = [
    "TAN_PHI_OBJETIVO",
    "AporteInductivo",
    "FactorPotenciaEquipo",
    "PerfilBanco",
    "ReactivaMensual",
    "SimulacionReactiva",
    "describir_regla",
    "factor_potencia_con_carga",
    "hallazgos_reactiva",
    "origen_inductivo",
    "perfil_banco",
    "punto_total",
    "reactiva_mensual",
    "simular_ahorro",
]


@dataclass(frozen=True)
class AporteInductivo:
    """Cuánta reactiva inductiva aporta un punto (o tablero) en todo el periodo medido y qué parte del total es."""

    grupo: str
    inductiva_kvarh: float
    activa_kwh: float
    pct_del_inductivo: float
    tan_phi: float
    meses: int


def _sumar_por_tablero(tabla: pd.DataFrame, tableros: pd.Series) -> pd.DataFrame:
    return tabla.T.groupby(tableros).sum(min_count=1).T


def origen_inductivo(
    df: pd.DataFrame,
    puntos: Sequence[str] | None = None,
    *,
    agrupar_por: Literal["punto", "tablero"] = "punto",
) -> tuple[AporteInductivo, ...]:
    """Quién aporta cuánta reactiva inductiva, de mayor a menor (los sin reactiva, al final).

    El porcentaje se reparte entre los puntos pasados: elegir puntos del mismo nivel (por ejemplo, los medidores
    generales) y no mezclar un padre con sus hijos, porque contaría dos veces la misma reactiva. Agrupar por
    tablero suma los puntos de cada tablero, con el mismo cuidado.
    """
    if agrupar_por not in ("punto", "tablero"):
        raise fallo(
            f"agrupar_por debe ser 'punto' o 'tablero' y llegó {agrupar_por!r}.",
            "no hay otra agrupación definida para repartir la reactiva.",
            "usar agrupar_por='punto' o agrupar_por='tablero'.",
        )
    sub = seleccionar(df, puntos)
    activa, inductiva, _ = energias_mensuales(sub)
    if agrupar_por == "tablero":
        tableros = sub.groupby("punto")["tablero"].first().fillna("(sin tablero)")
        activa, inductiva = _sumar_por_tablero(activa, tableros), _sumar_por_tablero(inductiva, tableros)
    ind_total, act_total = inductiva.sum(min_count=1), activa.sum(min_count=1)
    suma = float(ind_total.sum())
    aportes = []
    for grupo in inductiva.columns:
        ind, act = float(ind_total[grupo]), float(act_total[grupo])
        pct = 100 * ind / suma if suma > 0 and not math.isnan(ind) else NAN
        tan = ind / act if act > 0 and not math.isnan(ind) else NAN
        aportes.append(AporteInductivo(str(grupo), ind, act, pct, tan, int(inductiva[grupo].notna().sum())))
    return tuple(
        sorted(
            aportes,
            key=lambda a: (
                math.isnan(a.inductiva_kvarh),
                -(0.0 if math.isnan(a.inductiva_kvarh) else a.inductiva_kvarh),
            ),
        )
    )


# ---------- factor de potencia con carga propia ----------


@dataclass(frozen=True)
class FactorPotenciaEquipo:
    """Factor de potencia de un equipo mientras trabaja con carga propia (no con el equipo casi en vacío)."""

    punto: str
    tablero: str
    kw_max: float
    tan_phi_mediana: float
    factor_potencia: float
    caracter: Literal["inductivo", "capacitivo", "neutro", "no_determinable"]
    pct_tiempo_con_carga: float
    kvar_medio: float


def _caracter(tan_phi: float) -> Literal["inductivo", "capacitivo", "neutro"]:
    if tan_phi > TOLERANCIA_NEUTRO:
        return "inductivo"
    return "capacitivo" if tan_phi < -TOLERANCIA_NEUTRO else "neutro"


def _equipo(punto: str, grupo: pd.DataFrame, fraccion_carga: float) -> FactorPotenciaEquipo:
    kw, kvar = grupo["kw"], grupo["kvar"]
    validos = kw.notna() & kvar.notna()
    tablero = str(grupo["tablero"].dropna().iloc[0]) if grupo["tablero"].notna().any() else ""
    kw_max = float(kw[validos].max()) if validos.any() else NAN
    if not kw_max > 0:
        return FactorPotenciaEquipo(str(punto), tablero, kw_max, NAN, NAN, "no_determinable", NAN, NAN)
    con_carga = validos & (kw > fraccion_carga * kw_max)
    tan = float((kvar[con_carga] / kw[con_carga]).median())
    return FactorPotenciaEquipo(
        punto=str(punto),
        tablero=tablero,
        kw_max=kw_max,
        tan_phi_mediana=tan,
        factor_potencia=1 / math.sqrt(1 + tan**2),
        caracter=_caracter(tan),
        pct_tiempo_con_carga=100 * float(con_carga.sum()) / float(validos.sum()),
        kvar_medio=float(kvar[validos].mean()),
    )


def factor_potencia_con_carga(
    df: pd.DataFrame,
    puntos: Sequence[str] | None = None,
    *,
    fraccion_carga: float = FRACCION_CARGA_PROPIA,
) -> tuple[FactorPotenciaEquipo, ...]:
    """Mediana de tan φ (kvar/kW) de cada punto mientras su kW supera `fraccion_carga` de su máximo.

    Medir el factor de potencia con carga propia evita que un equipo casi en vacío (poca activa, reactiva de
    magnetización) distorsione el resultado. Sin reactiva o sin carga el punto es «no_determinable».
    """
    if not numero_valido(fraccion_carga) or not 0 < fraccion_carga < 1:
        raise fallo(
            f"fraccion_carga debe estar entre 0 y 1 (sin incluirlos) y llegó {fraccion_carga!r}.",
            "es la parte de la potencia máxima del equipo desde la cual se considera que trabaja con carga.",
            "usar un valor como 0,20 (el predeterminado).",
        )
    sub = seleccionar(df, puntos)
    return tuple(_equipo(p, g, fraccion_carga) for p, g in sub.groupby("punto"))


# ---------- hallazgos ----------


def _por_punto(filas: tuple[ReactivaMensual, ...]) -> dict[str, list[ReactivaMensual]]:
    agrupadas: dict[str, list[ReactivaMensual]] = {}
    for fila in filas:
        agrupadas.setdefault(fila.punto, []).append(fila)
    return agrupadas


def _severidad_exceso(pct_exceso: float) -> Severidad:
    if pct_exceso >= FRACCION_EXCESO_ALTA:
        return "alta"
    return "media" if pct_exceso >= FRACCION_EXCESO_MEDIA else "baja"


def _evidencia_de_simulacion(sim: SimulacionReactiva) -> Evidencia:
    if not sim.determinable:
        return {}
    evidencia: Evidencia = {"kvarh_evitables_mes": float(sim.kvarh_evitados_mes)}
    if math.isfinite(sim.kvar_libres_necesarios):
        evidencia["kvar_libres_necesarios"] = float(sim.kvar_libres_necesarios)
    if sim.kvar_libres is not None:
        evidencia["kvar_libres_supuestos"] = float(sim.kvar_libres)
    return evidencia


def _explicacion_exceso(punto: str, ev: Evidencia, tan_phi_objetivo: float) -> str:
    exceso_mes = numero_es(float(ev["exceso_kvarh_mes"]), 0)
    tan_medio = numero_es(float(ev["tan_phi_medio"]), 2)
    factor_medio = numero_es(float(ev["factor_potencia_medio"]), 2)
    texto = (
        f"En {ev['meses_con_exceso']} de {ev['meses_evaluados']} mes(es) la energía reactiva inductiva de {punto} "
        f"superó el {numero_es(100 * tan_phi_objetivo, 0)} % de su energía activa: el exceso medio es de "
        f"{exceso_mes} kvarh al mes (tan φ medio {tan_medio}, factor de potencia {factor_medio}). "
        f"Regla supuesta: {ev['regla']}."
    )
    if "kvar_libres_necesarios" in ev:
        texto += (
            f" Llevar la tan φ al objetivo exigiría hasta {numero_es(float(ev['kvar_libres_necesarios']), 0)} kvar "
            f"libres de compensación y evitaría unos {numero_es(float(ev['kvarh_evitables_mes']), 0)} kvarh al mes."
        )
    return texto + " Si es un submedidor, esta reactiva ya está en la de su padre: no sumar ambos."


def _hallazgo_exceso(
    punto: str,
    mensual: list[ReactivaMensual],
    sim: SimulacionReactiva,
    inicio: pd.Timestamp,
    fin: pd.Timestamp,
) -> Hallazgo | None:
    """Hallazgo de exceso de un punto, o None si ningún mes se pasó del objetivo."""
    medibles = [f for f in mensual if f.exceso_determinable]
    exceso_total = sum(f.exceso_kvarh for f in medibles)
    if exceso_total <= EXCESO_DESPRECIABLE_KVARH:
        return None
    completos = [f for f in medibles if f.completo]
    base = completos or medibles
    inductiva = sum(f.inductiva_kvarh for f in medibles)
    activa = sum(f.activa_kwh for f in medibles)
    tan_medio, factor_medio = tan_y_factor(activa, inductiva)
    tan_phi_objetivo = medibles[0].tan_phi_objetivo
    evidencia: Evidencia = {
        "tan_phi_objetivo": tan_phi_objetivo,
        "regla": describir_regla(tan_phi_objetivo, medibles[0].restando_capacitiva),
        "meses_evaluados": len(medibles),
        "meses_completos": len(completos),
        "meses_con_exceso": sum(f.exceso_kvarh > EXCESO_DESPRECIABLE_KVARH for f in medibles),
        "base_mensual": "meses_completos" if completos else "periodo_parcial_proyectado",
        "exceso_kvarh_periodo": float(exceso_total),
        "exceso_kvarh_mes": float(np.mean([f.exceso_kvarh_mes_equivalente for f in base])),
        "tan_phi_medio": float(tan_medio),
        "factor_potencia_medio": float(factor_medio),
        "pct_exceso_del_inductivo": float(100 * exceso_total / inductiva),
        **_evidencia_de_simulacion(sim),
    }
    return Hallazgo(
        tipo="exceso_reactiva",
        punto=punto,
        severidad=_severidad_exceso(exceso_total / inductiva),
        explicacion=_explicacion_exceso(punto, evidencia, tan_phi_objetivo),
        evidencia=evidencia,
        inicio=inicio,
        fin=fin,
    )


def _explicacion_banco(perfil: PerfilBanco, tan_phi_objetivo: float) -> str:
    objetivo = numero_es(tan_phi_objetivo, 2)
    return (
        f"El banco de condensadores aguas abajo de {perfil.padre} aporta ~{numero_es(perfil.meseta_kvar, 0)} kvar "
        f"(mediana {numero_es(perfil.aporte_mediano_kvar, 0)}, p99 {numero_es(perfil.aporte_p99_kvar, 0)}) de "
        f"{perfil.ventana_operacion}, el {numero_es(perfil.uso_pct, 0)} % de su capacidad de "
        f"{numero_es(float(perfil.capacidad_kvar or 0), 0)} kvar, mientras {perfil.padre} sigue con unos "
        f"{numero_es(perfil.pendiente_tipico_kvar, 0)} kvar sobre la tan φ objetivo de {objetivo}. "
        "Hipótesis a comprobar en campo: relé o controlador mal ajustado, contactores o capacitores degradados. "
        "El aporte es la diferencia entre la reactiva de los hijos y la del padre: incluye el error de medida de "
        "ambos y no ve las pérdidas de los transformadores."
    )


def _hallazgo_banco(
    perfil: PerfilBanco,
    sim: SimulacionReactiva,
    inicio: pd.Timestamp,
    fin: pd.Timestamp,
    tan_phi_objetivo: float,
    restar_capacitiva: bool,
) -> Hallazgo:
    evidencia: Evidencia = {
        "padre": perfil.padre,
        "hijos": ", ".join(perfil.hijos),
        "capacidad_kvar": float(perfil.capacidad_kvar or 0.0),
        "aporte_mediano_kvar": perfil.aporte_mediano_kvar,
        "aporte_p99_kvar": perfil.aporte_p99_kvar,
        "aporte_max_kvar": perfil.aporte_max_kvar,
        "meseta_kvar": perfil.meseta_kvar,
        "uso_pct_capacidad": perfil.uso_pct,
        "ventana_operacion": perfil.ventana_operacion,
        "pendiente_medio_kvar": perfil.pendiente_medio_kvar,
        "pendiente_tipico_kvar": perfil.pendiente_tipico_kvar,
        "kvar_libres": perfil.kvar_libres,
        "tan_phi_objetivo": tan_phi_objetivo,
        "regla": describir_regla(tan_phi_objetivo, restar_capacitiva),
        "punto_simulado": sim.punto,
    }
    if sim.determinable:
        evidencia |= _evidencia_de_simulacion(sim) | {
            "exceso_kvarh_mes": float(sim.exceso_kvarh_mes),
            "base_mensual": sim.base_mensual,
            "meses_completos": sim.meses_completos,
            "meses_con_exceso": sim.meses_con_exceso,
        }
    # alta si los kvar libres alcanzan para llevar el exceso a cero (lo que dice la simulación; si no se pudo
    # simular, lo que le falta al padre en un momento típico)
    necesarios = sim.kvar_libres_necesarios if sim.determinable else NAN
    necesarios = necesarios if math.isfinite(necesarios) else perfil.pendiente_tipico_kvar
    alcanza = perfil.kvar_libres >= necesarios
    return Hallazgo(
        tipo="banco_condensadores",
        punto=perfil.padre,
        severidad="alta" if alcanza else "media",
        explicacion=_explicacion_banco(perfil, tan_phi_objetivo),
        evidencia=evidencia,
        inicio=inicio,
        fin=fin,
    )


def _extremos(df: pd.DataFrame, punto: str) -> tuple[pd.Timestamp, pd.Timestamp]:
    ts = df.loc[df["punto"] == punto, "ts"]
    return ts.min(), ts.max()


def _hallazgos_de_banco(
    df: pd.DataFrame,
    hijos: Mapping[str, Sequence[str]],
    capacidades: Mapping[str, float],
    tan_phi_objetivo: float,
    restar_capacitiva: bool,
    punto_facturacion: str | None,
) -> list[Hallazgo]:
    hallazgos = []
    for padre, de_este_padre in hijos.items():
        perfil = perfil_banco(df, padre, de_este_padre, capacidades.get(padre), tan_phi_objetivo)
        if perfil.estado != "subutilizado":
            continue
        sim = simular_ahorro(
            df,
            punto_facturacion or padre,
            kvar_libres=perfil.kvar_libres,
            tan_phi_objetivo=tan_phi_objetivo,
            restar_capacitiva=restar_capacitiva,
        )
        inicio, fin = _extremos(df, padre)
        hallazgos.append(_hallazgo_banco(perfil, sim, inicio, fin, tan_phi_objetivo, restar_capacitiva))
    return hallazgos


def hallazgos_reactiva(
    df: pd.DataFrame,
    *,
    puntos: Sequence[str] | None = None,
    tan_phi_objetivo: float = TAN_PHI_OBJETIVO,
    restar_capacitiva: bool = False,
    hijos: Mapping[str, Sequence[str]] | None = None,
    capacidad_kvar: Mapping[str, float] | None = None,
    kvar_libres: float | None = None,
    punto_facturacion: str | None = None,
) -> list[Hallazgo]:
    """Hallazgos `exceso_reactiva` (por punto con exceso) y `banco_condensadores` (por padre con banco subutilizado).

    - `puntos`: limitar a los puntos de facturación; sin ello se evalúan todos y el exceso de un padre y el de sus
      hijos es la misma reactiva: no sumarlos. Si la factura mide la suma de varios generales, crear ese punto con
      `punto_total`, añadirlo al DataFrame y pasarlo aquí: el exceso de un general aislado no es el facturado.
    - `hijos` (padre -> sus hijos, del unifilar) y `capacidad_kvar` (padre -> kvar de su banco, dato externo): sin
      ambos no hay hallazgo de banco; el estado «no determinable» se lee con `perfil_banco`.
    - `kvar_libres`: tope de compensación adicional para los kvarh evitables (None = sin tope).
    - `punto_facturacion`: el punto cuyo exceso cobra la factura; el ahorro del banco se simula contra él (si no
      se da, contra el propio padre, que puede exagerar lo evitable si la factura mide un total mayor).
    La evidencia lleva los supuestos y las cifras que usa `ahorro.ahorro_de_hallazgo`.
    """
    tan_phi_objetivo = validar_tan_phi(tan_phi_objetivo)
    tope = None if kvar_libres is None else validar_kvar(kvar_libres, "kvar_libres", positivo=False)
    sub = seleccionar(df, puntos)
    mensual = _por_punto(reactiva_mensual(sub, tan_phi_objetivo=tan_phi_objetivo, restar_capacitiva=restar_capacitiva))
    hallazgos = []
    for punto, filas in mensual.items():
        if not any(f.exceso_determinable and f.exceso_kvarh > EXCESO_DESPRECIABLE_KVARH for f in filas):
            continue
        sim = simular_ahorro(
            sub, punto, kvar_libres=tope, tan_phi_objetivo=tan_phi_objetivo, restar_capacitiva=restar_capacitiva
        )
        inicio, fin = _extremos(sub, punto)
        hallazgo = _hallazgo_exceso(punto, filas, sim, inicio, fin)
        if hallazgo is not None:
            hallazgos.append(hallazgo)
    if hijos:
        hallazgos += _hallazgos_de_banco(
            df, hijos, capacidad_kvar or {}, tan_phi_objetivo, restar_capacitiva, punto_facturacion
        )
    return hallazgos
