"""Proyección del consumo de un mes con su error medido en los meses anteriores.

Dos reglas sencillas compiten y gana la que menos se equivocó prediciendo meses ya conocidos (sin mirar el mes que
predice):
- «perfil_semanal»: cada día del mes consume la mediana de ese día de la semana en las últimas ocho semanas;
- «promedio_del_mes_anterior»: cada día consume el promedio de los últimos 30 días.
No considera clima, ventas ni cambios de equipos: eso se declara junto al resultado.
"""

from dataclasses import dataclass

import pandas as pd

SEMANAS_DE_PERFIL = 8
DIAS_DEL_PROMEDIO = 30
DIAS_MINIMOS_DE_HISTORIA = 28
DIAS_MINIMOS_DEL_MES_DE_PRUEBA = 20
MESES_DE_PRUEBA = 3


@dataclass(frozen=True)
class Proyeccion:
    kwh: float
    metodo: str
    error_medio_pct: float | None  # None si no hubo ningún mes anterior con el que probar
    meses_de_prueba: tuple[str, ...]
    dias_de_historia: int


def _dias_del_mes(mes: pd.Period) -> pd.DatetimeIndex:
    return pd.date_range(mes.start_time, periods=mes.days_in_month, freq="D")


def _por_perfil_semanal(historia: pd.Series, mes: pd.Period) -> float:
    reciente = historia.iloc[-SEMANAS_DE_PERFIL * 7 :]
    por_dia = reciente.groupby(reciente.index.dayofweek).median()
    general = float(reciente.median())
    return float(sum(por_dia.get(dia, general) for dia in _dias_del_mes(mes).dayofweek))


def _por_promedio_anterior(historia: pd.Series, mes: pd.Period) -> float:
    return float(historia.iloc[-DIAS_DEL_PROMEDIO:].mean()) * mes.days_in_month


METODOS = {"perfil_semanal": _por_perfil_semanal, "promedio_del_mes_anterior": _por_promedio_anterior}


def _antes_de(diaria: pd.Series, mes: pd.Period) -> pd.Series:
    return diaria[diaria.index < mes.start_time]


def _pruebas(diaria: pd.Series, mes: pd.Period) -> dict[str, dict[str, float]]:
    """Para cada método, su error (%) al predecir cada uno de los últimos meses ya conocidos antes de `mes`."""
    errores: dict[str, dict[str, float]] = {nombre: {} for nombre in METODOS}
    for atras in range(1, MESES_DE_PRUEBA + 1):
        prueba = mes - atras
        historia = _antes_de(diaria, prueba)
        del_mes = diaria[diaria.index.to_period("M") == prueba]
        if len(historia) < DIAS_MINIMOS_DE_HISTORIA or len(del_mes) < DIAS_MINIMOS_DEL_MES_DE_PRUEBA:
            continue
        real = float(del_mes.mean()) * prueba.days_in_month  # un día sin datos no cuenta como consumo cero
        if real <= 0:
            continue
        for nombre, metodo in METODOS.items():
            errores[nombre][str(prueba)] = 100 * abs(metodo(historia, prueba) - real) / real
    return errores


def proyectar(diaria: pd.Series, mes: pd.Period) -> Proyeccion | None:
    """Proyecta `mes` usando solo los días anteriores a él. `diaria`: kWh de los días completos, índice de fechas.

    Devuelve None si no hay al menos 28 días de historia."""
    serie = diaria.dropna().sort_index()
    historia = _antes_de(serie, mes)
    if len(historia) < DIAS_MINIMOS_DE_HISTORIA:
        return None
    errores = _pruebas(serie, mes)
    medios = {nombre: sum(e.values()) / len(e) for nombre, e in errores.items() if e}
    metodo = min(medios, key=medios.get) if medios else "perfil_semanal"
    return Proyeccion(
        kwh=METODOS[metodo](historia, mes),
        metodo=metodo,
        error_medio_pct=medios.get(metodo),
        meses_de_prueba=tuple(sorted(errores[metodo])),
        dias_de_historia=len(historia),
    )
