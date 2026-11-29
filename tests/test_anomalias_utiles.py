"""Datos normalizados inventados para probar las anomalías (este archivo no tiene pruebas propias).

Construye puntos con la forma de la salida de `datos.carga.normalizar`: columnas `ts`, `punto`, `kw`, `kvar`,
`kwh_adelante`, tensiones y corrientes. Cada punto trae un perfil abierto/cerrado, ruido y cambios inyectados
(sumar kW, escalar, congelar el contador) con verdad conocida. Nada viene de datos de terceros.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

LUNES = "2026-05-04"  # lunes: con 28 días hay 20 laborables y 4 sábados y domingos


@dataclass(frozen=True)
class Cambio:
    """Una modificación de la potencia en la ventana [desde, hasta), quizá solo en ciertas horas del día."""

    desde: str
    hasta: str
    factor: float = 1.0
    sumar_kw: float = 0.0
    horas: tuple[float, float] | None = None  # (desde, hasta) en horas del día; admite cruzar medianoche


def _en_horas(hora: np.ndarray, horas: tuple[float, float]) -> np.ndarray:
    desde, hasta = horas
    return (hora >= desde) & (hora < hasta) if desde < hasta else (hora >= desde) | (hora < hasta)


def curva_kw(indice, kw_abierto, kw_cerrado, horario, factor_domingo, ruido, rng, cambios):
    hora = (indice.hour + indice.minute / 60).to_numpy()
    abierto = _en_horas(hora, horario)
    kw = np.where(abierto, kw_abierto, kw_cerrado).astype(float)
    kw = kw * np.where(indice.day_of_week.to_numpy() == 6, factor_domingo, 1.0)
    for c in cambios:
        ventana = (indice >= pd.Timestamp(c.desde)) & (indice < pd.Timestamp(c.hasta))
        if c.horas is not None:
            ventana = ventana & _en_horas(hora, c.horas)
        kw = np.where(ventana, kw * c.factor + c.sumar_kw, kw)
    return np.clip(kw + rng.normal(0, ruido, len(indice)), 0, None)


def punto(
    nombre,
    dias=28,
    inicio=LUNES,
    cadencia=1,
    kw_abierto=60.0,
    kw_cerrado=8.0,
    horario=(8.0, 22.0),
    factor_domingo=0.6,
    ruido=1.0,
    semilla=0,
    cambios=(),
    plano=(),
    kw_exacto=False,
):
    """Un punto normalizado. `plano` es una lista de (desde, hasta): el contador queda congelado con carga.

    Con `kw_exacto` no hay ruido y el kW de las horas cerradas es exactamente `kw_cerrado` (0 = carga nula).
    """
    indice = pd.date_range(inicio, periods=dias * 1440 // cadencia, freq=f"{cadencia}min")
    rng = np.random.default_rng(semilla)
    kw = curva_kw(indice, kw_abierto, kw_cerrado, horario, factor_domingo, 0.0 if kw_exacto else ruido, rng, cambios)
    kwh = 10_000.0 + np.cumsum(kw * cadencia / 60)
    for desde, hasta in plano:
        ventana = (indice >= pd.Timestamp(desde)) & (indice < pd.Timestamp(hasta))
        kwh = np.where(ventana, kwh[np.argmax(ventana)], kwh)
    corriente = kw * 1000 / (np.sqrt(3) * 380.0 * 0.95)
    return pd.DataFrame(
        {
            "ts": indice,
            "punto": nombre,
            "kw": kw,
            "kvar": 0.3 * kw,
            "kwh_adelante": kwh,
            "v_rs": 380.0,
            "v_st": 380.0,
            "v_rt": 380.0,
            "i_r": corriente,
            "i_s": corriente,
            "i_t": corriente,
        }
    )


def unir(*puntos: pd.DataFrame) -> pd.DataFrame:
    """Varios puntos en una sola tabla ordenada por punto y tiempo, como la deja el cargador."""
    return pd.concat(puntos, ignore_index=True).sort_values(["punto", "ts"]).reset_index(drop=True)


def local_sano(semilla=0, dias=28, cadencia=1, inicio=LUNES, **cambios_por_punto):
    """Tres puntos sanos: un aire acondicionado que se apaga de noche, alumbrado y una carga base casi constante.

    `cambios_por_punto` admite `aire`, `luces` y `base`: dict con `cambios` y/o `plano` de ese punto.
    """
    comunes = {"dias": dias, "cadencia": cadencia, "inicio": inicio}
    aire = punto(
        "Aire", kw_abierto=100.0, kw_cerrado=0.0, semilla=semilla, **comunes, **cambios_por_punto.get("aire", {})
    )
    luces = punto(
        "Luces",
        kw_abierto=60.0,
        kw_cerrado=8.0,
        semilla=semilla + 1000,
        **comunes,
        **cambios_por_punto.get("luces", {}),
    )
    base = punto(
        "Base",
        kw_abierto=30.0,
        kw_cerrado=22.0,
        horario=(8.0, 22.0),
        factor_domingo=1.0,
        semilla=semilla + 2000,
        **comunes,
        **cambios_por_punto.get("base", {}),
    )
    return unir(aire, luces, base)
