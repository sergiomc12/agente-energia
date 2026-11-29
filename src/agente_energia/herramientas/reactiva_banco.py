"""Banco de condensadores: su aporte se estima como la reactiva de los hijos menos la del padre.

Incluye el error de medida de ambos medidores y no ve las pérdidas de los transformadores. Sin jerarquía (hijos
del padre, del unifilar) o sin capacidad instalada (dato externo) el estado es «no_determinable»: no se adivina.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import pandas as pd

from agente_energia.formato import numero_es
from agente_energia.herramientas.reactiva_base import (
    FRACCION_MESETA,
    FRACCION_PENDIENTE_MINIMA,
    MIN_DIAS_BANCO,
    MIN_LECTURAS_BANCO,
    NAN,
    TAN_PHI_OBJETIVO,
    UMBRAL_BANCO_ACTIVO_KVAR,
    USO_BAJO_PCT,
    como_lista,
    fallo,
    seleccionar,
    validar_kvar,
    validar_tan_phi,
)

EstadoBanco = Literal["subutilizado", "adecuado", "sin_banco_detectado", "no_determinable"]


@dataclass(frozen=True)
class PerfilBanco:
    """Lo que se puede decir del banco de condensadores aguas abajo de un padre, o por qué no se puede decir.

    El aporte es la reactiva de los hijos menos la del padre (kvar): incluye el error de medida de ambos y no ve
    las pérdidas de los transformadores. `meseta_kvar` es la mediana del aporte cuando el banco opera (filas con
    al menos la mitad de su p99); `horas_operacion`, las horas del día cuya mediana llega a la mitad de la meseta.
    """

    padre: str
    hijos: tuple[str, ...]
    estado: EstadoBanco
    motivo: str
    n_lecturas: int = 0
    aporte_mediano_kvar: float = NAN
    aporte_p99_kvar: float = NAN
    aporte_max_kvar: float = NAN
    meseta_kvar: float = NAN
    horas_operacion: tuple[int, ...] = ()
    capacidad_kvar: float | None = None
    uso_pct: float = NAN
    pendiente_medio_kvar: float = NAN
    pendiente_tipico_kvar: float = NAN
    kvar_libres: float = NAN

    @property
    def ventana_operacion(self) -> str:
        tramos, inicio, previa = [], None, None
        for hora in (*self.horas_operacion, None):
            if inicio is not None and (hora is None or hora != previa + 1):
                tramos.append(f"{inicio:02d}:00 a {previa + 1:02d}:00")
                inicio = None
            if hora is not None and inicio is None:
                inicio = hora
            previa = hora
        return "; ".join(tramos)


def _validar_jerarquia(padre: str, hijos: tuple[str, ...]) -> None:
    if len(set(hijos)) != len(hijos):
        raise fallo(
            f"hay hijos repetidos en {list(hijos)}.",
            "contar dos veces un hijo inflaría la reactiva que se atribuye al banco.",
            "pasar cada hijo una sola vez.",
        )
    if padre in hijos:
        raise fallo(
            f"el padre {padre!r} figura entre sus propios hijos.",
            "la diferencia hijos-padre con el padre dentro de la suma daría un aporte de banco sin sentido.",
            "quitar el padre de la lista de hijos.",
        )


def _sin_perfil(padre: str, hijos: tuple[str, ...], capacidad: float | None, motivo: str) -> PerfilBanco:
    return PerfilBanco(padre, hijos, "no_determinable", motivo, capacidad_kvar=capacidad)


def _series_banco(sub: pd.DataFrame, padre: str, hijos: tuple[str, ...]) -> tuple[pd.DataFrame | None, str]:
    """Aporte del banco y reactiva y activa del padre, solo en los instantes con todos los puntos presentes."""
    todos = [padre, *hijos]
    sin_reactiva = [p for p in todos if not sub.loc[sub["punto"] == p, "kvar"].notna().any()]
    if sin_reactiva:
        return None, f"no hay lecturas de reactiva (kvar) en {sin_reactiva}: no se puede estimar el aporte del banco."
    q = sub.pivot_table(index="ts", columns="punto", values="kvar", aggfunc="mean")[todos].dropna()
    kw_padre = sub.loc[sub["punto"] == padre].groupby("ts")["kw"].mean()
    tabla = pd.DataFrame(
        {
            "aporte": q[list(hijos)].sum(axis=1) - q[padre],
            "q_padre": q[padre],
            "p_padre": kw_padre.reindex(q.index),
        }
    )
    dias = int(tabla.index.normalize().nunique())
    if len(tabla) < MIN_LECTURAS_BANCO or dias < MIN_DIAS_BANCO:
        return None, (
            f"hay solo {len(tabla)} lecturas simultáneas del padre y sus hijos en {dias} día(s): se necesitan al menos "
            f"{MIN_LECTURAS_BANCO} en {MIN_DIAS_BANCO} días para describir el perfil del banco."
        )
    return tabla, ""


def _estadisticas_aporte(aporte: pd.Series) -> dict:
    p99 = float(aporte.quantile(0.99))
    resumen = {
        "mediana": float(aporte.median()),
        "p99": p99,
        "maximo": float(aporte.max()),
        "meseta": NAN,
        "horas": (),
    }
    if p99 > 0:
        meseta = float(aporte[aporte >= FRACCION_MESETA * p99].median())
        por_hora = aporte.groupby(aporte.index.hour).median()
        resumen["meseta"] = meseta
        resumen["horas"] = tuple(int(h) for h in por_hora.index[por_hora >= FRACCION_MESETA * meseta])
    return resumen


def _pendiente_del_padre(tabla: pd.DataFrame, tan_phi_objetivo: float) -> tuple[float, float]:
    """Reactiva del padre por encima del objetivo: promedio de todo el periodo y mediana de los momentos con sobra."""
    validas = tabla.dropna(subset=["q_padre", "p_padre"])
    if validas.empty:
        return NAN, NAN
    sobra = (validas["q_padre"] - tan_phi_objetivo * validas["p_padre"].clip(lower=0)).clip(lower=0)
    positiva = sobra[sobra > 0]
    return float(sobra.mean()), float(positiva.median()) if len(positiva) else 0.0


def _clasificar_banco(estadisticas: dict, capacidad: float | None, pendiente: float) -> tuple[EstadoBanco, str, float]:
    """Estado del banco, su motivo en palabras y el uso de su capacidad en %."""
    if estadisticas["p99"] < UMBRAL_BANCO_ACTIVO_KVAR:
        return (
            "sin_banco_detectado",
            f"la diferencia entre la reactiva de los hijos y la del padre no pasa de {UMBRAL_BANCO_ACTIVO_KVAR:g} "
            "kvar: no se ve un banco (o el padre mide más reactiva que sus hijos por pérdidas de transformadores "
            "o cargas sin submedidor).",
            NAN,
        )
    if capacidad is None:
        return (
            "no_determinable",
            "falta la capacidad instalada del banco (dato externo, como la placa o el unifilar): sin ella no se "
            "puede decir si opera por debajo de lo que puede dar.",
            NAN,
        )
    if math.isnan(pendiente):
        return "no_determinable", "faltan los kW del padre para saber cuánta reactiva le queda sin compensar.", NAN
    uso = 100 * estadisticas["meseta"] / capacidad
    sobra_minima = max(UMBRAL_BANCO_ACTIVO_KVAR, FRACCION_PENDIENTE_MINIMA * capacidad)
    resumen = f"opera con ~{numero_es(estadisticas['meseta'], 0)} kvar, el {numero_es(uso, 0)} % de su capacidad"
    if uso > USO_BAJO_PCT:
        return "adecuado", f"{resumen} de {numero_es(capacidad, 0)} kvar: está bien aprovechado.", uso
    if pendiente < sobra_minima:
        return (
            "adecuado",
            f"{resumen} de {numero_es(capacidad, 0)} kvar, pero el padre no tiene reactiva por compensar: no hay "
            "pérdida que corregir.",
            uso,
        )
    return (
        "subutilizado",
        f"{resumen} de {numero_es(capacidad, 0)} kvar de capacidad mientras el padre sigue con "
        f"{numero_es(pendiente, 0)} kvar de reactiva promedio sin compensar.",
        uso,
    )


def perfil_banco(
    df: pd.DataFrame,
    padre: str,
    hijos: Sequence[str] | None = None,
    capacidad_kvar: float | None = None,
    tan_phi_objetivo: float = TAN_PHI_OBJETIVO,
) -> PerfilBanco:
    """Perfil del banco de condensadores aguas abajo de `padre`, estimado con la diferencia hijos - padre.

    `hijos` es la jerarquía (viene del unifilar, F15) y `capacidad_kvar` un dato externo: sin ellos el estado es
    «no_determinable» en lugar de adivinar. Estados: «subutilizado» (opera a menos de la mitad de su capacidad y el
    padre aún tiene reactiva sobre el objetivo), «adecuado», «sin_banco_detectado» y «no_determinable».
    """
    tan_phi_objetivo = validar_tan_phi(tan_phi_objetivo)
    capacidad = None if capacidad_kvar is None else validar_kvar(capacidad_kvar, "capacidad_kvar", positivo=True)
    hijos_t = tuple(como_lista(hijos)) if hijos else ()
    if not hijos_t:
        return _sin_perfil(
            padre,
            hijos_t,
            capacidad,
            "no se dio la jerarquía (hijos del padre): sin ella no se puede separar el aporte del banco.",
        )
    _validar_jerarquia(padre, hijos_t)
    sub = seleccionar(df, [padre, *hijos_t])
    tabla, motivo = _series_banco(sub, padre, hijos_t)
    if tabla is None:
        return _sin_perfil(padre, hijos_t, capacidad, motivo)
    estadisticas = _estadisticas_aporte(tabla["aporte"])
    medio, tipico = _pendiente_del_padre(tabla, tan_phi_objetivo)
    estado, motivo, uso = _clasificar_banco(estadisticas, capacidad, medio)
    libres = max(0.0, capacidad - estadisticas["meseta"]) if capacidad is not None and estadisticas["horas"] else NAN
    return PerfilBanco(
        padre=padre,
        hijos=hijos_t,
        estado=estado,
        motivo=motivo,
        n_lecturas=len(tabla),
        aporte_mediano_kvar=estadisticas["mediana"],
        aporte_p99_kvar=estadisticas["p99"],
        aporte_max_kvar=estadisticas["maximo"],
        meseta_kvar=estadisticas["meseta"],
        horas_operacion=estadisticas["horas"],
        capacidad_kvar=capacidad,
        uso_pct=uso,
        pendiente_medio_kvar=medio,
        pendiente_tipico_kvar=tipico,
        kvar_libres=libres,
    )
