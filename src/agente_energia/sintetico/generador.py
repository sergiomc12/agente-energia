"""Datos sintéticos con la misma forma y los mismos defectos que el CSV real del cliente.

Sirve para probar y evaluar sin datos de terceros: cada sede trae un medidor general, un chiller y dos
tableros de alumbrado, más una carga base SIN submedidor (el general consume más que la suma de sus hijos).
Se inyectan cuatro anomalías de verdad conocida y tres defectos de calidad que el cargador debe resolver.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from agente_energia.datos.esquema import ENCABEZADOS

DISPOSITIVO_4000A = "Analizador de red Trifásico - 4000A"
DISPOSITIVO_600A = "Analizador de red Trifasico - 600A - Pinza {k}"
TENSION_4000A = 457.0
TENSION_600A = 389.0
FACTOR_LECTURA_IMPOSIBLE = 1.5
TANGENTE = {"chiller": 0.8, "luz": -0.15, "otros": 0.4}  # alumbrado LED: capacitivo
DIAS_MINIMOS = 3


@dataclass(frozen=True)
class ConfigSintetica:
    sedes: int = 2
    dias: int = 7
    inicio: str = "2026-04-01"
    semilla: int = 7
    fraccion_huecos: float = 0.04
    duplicados_por_dia: int = 4
    ceros_falsos_por_dia: int = 2


@dataclass(frozen=True)
class AnomaliaInyectada:
    tipo: str
    sede: str
    punto: str
    inicio: pd.Timestamp
    fin: pd.Timestamp
    detalle: str


@dataclass(frozen=True)
class InfoSintetica:
    duplicados: int
    ceros_falsos: int
    minutos_faltantes: int


def generar(config: ConfigSintetica) -> tuple[pd.DataFrame, list[AnomaliaInyectada], InfoSintetica]:
    if config.dias < DIAS_MINIMOS:
        raise ValueError(
            f"ERROR: se piden {config.dias} días y el mínimo es {DIAS_MINIMOS}.\n"
            "WHY: las anomalías inyectadas necesitan días distintos para no solaparse.\n"
            f"FIX: usar dias >= {DIAS_MINIMOS}."
        )
    indice = pd.date_range(config.inicio, periods=config.dias * 1440, freq="min")
    bloques, anomalias = [], []
    duplicados = ceros = faltantes = 0
    for s in range(config.sedes):
        sede = f"S{s + 1}"
        curvas = _curvas_base(indice, np.random.default_rng([config.semilla, s]))
        curvas, nuevas = _inyectar_anomalias(curvas, indice, s, config.dias, sede)
        anomalias += nuevas
        for k, (punto, tablero, dispositivo, medida, real, kvar) in enumerate(_puntos(sede, curvas)):
            rng = np.random.default_rng([config.semilla, s, k + 100])
            es_4000a = "4000A" in dispositivo
            crudo = _punto_crudo(
                indice,
                punto,
                tablero,
                dispositivo,
                medida,
                real,
                kvar,
                rng,
                es_4000a,
                congelar=_ventana_plano(indice, punto, s, config.dias),
            )
            crudo, quitadas = _quitar_huecos(crudo, rng, config.fraccion_huecos)
            faltantes += quitadas
            if not es_4000a:
                crudo, n_ceros = _inyectar_ceros(crudo, rng, config.ceros_falsos_por_dia * config.dias)
                crudo, n_dup = _inyectar_duplicados(crudo, rng, config.duplicados_por_dia * config.dias)
                ceros += n_ceros
                duplicados += n_dup
            bloques.append(crudo)
    resultado = pd.concat(bloques, ignore_index=True)[list(ENCABEZADOS.values())]
    return resultado, anomalias, InfoSintetica(duplicados, ceros, faltantes)


def _curvas_base(indice: pd.DatetimeIndex, rng: np.random.Generator) -> dict[str, np.ndarray]:
    n = len(indice)
    hora = indice.hour.to_numpy() + indice.minute.to_numpy() / 60
    abierto = (hora >= 8) & (hora < 22)
    festivo = np.where(indice.day_of_week.to_numpy() == 6, 0.6, 1.0)
    ciclo = (np.arange(n) % 90) < 60
    tarde = (hora >= 13) & (hora < 18)
    return {
        "luz1": np.clip(80 * (0.15 + 0.7 * abierto) * festivo + rng.normal(0, 1.5, n), 0, None),
        "luz2": np.clip(60 * (0.15 + 0.7 * abierto) * festivo + rng.normal(0, 1.2, n), 0, None),
        "chiller": np.where(abierto & ciclo, 120 + 40 * tarde + rng.normal(0, 5, n), 0.0) * festivo,
        "otros": np.clip(25 + 10 * abierto + rng.normal(0, 1, n), 0, None),
    }


def _inyectar_anomalias(curvas, indice, s, dias, sede):
    """Devuelve curvas nuevas (sin tocar las originales) y la lista de anomalías con su verdad conocida."""
    curvas = {k: v.copy() for k, v in curvas.items()}
    origen = indice[0].normalize()

    def ventana(dia, h0, h1):
        inicio = origen + pd.Timedelta(days=dia % dias, hours=h0)
        fin = origen + pd.Timedelta(days=dia % dias, hours=h1)
        return inicio, fin, (indice >= inicio) & (indice < fin)

    ini, fin, m = ventana(1 + s, 1, 4)
    curvas["chiller"][m] = 110.0
    anomalias = [
        AnomaliaInyectada(
            "consumo_nocturno", sede, f"{sede} Chiller", ini, fin, "chiller encendido de madrugada"
        )
    ]
    dia_pico = 2 + s
    while (origen + pd.Timedelta(days=dia_pico % dias)).day_of_week == 6:  # nunca en domingo
        dia_pico += 1
    ini, fin, m = ventana(dia_pico, 19, 19.5)
    curvas["chiller"][m] += 80.0
    anomalias.append(
        AnomaliaInyectada(
            "pico_hora_punta", sede, f"{sede} Chiller", ini, fin, "salto de +80 kW en hora punta"
        )
    )
    ini, fin, _ = ventana(s, 0, 24)
    anomalias.append(
        AnomaliaInyectada(
            "lectura_imposible", sede, f"{sede} Alumbrado 1", ini, fin, "kW inflado x1.5 frente a V e I"
        )
    )
    ini, fin, _ = ventana(2 + s, 10, 13)
    anomalias.append(
        AnomaliaInyectada(
            "contador_plano", sede, f"{sede} Alumbrado 2", ini, fin, "contador congelado con carga"
        )
    )
    curvas["_dia_lectura_imposible"] = ventana(s, 0, 24)[2]
    return curvas, anomalias


def _ventana_plano(indice, punto, s, dias):
    if not punto.endswith("Alumbrado 2"):
        return None
    inicio = indice[0].normalize() + pd.Timedelta(days=(2 + s) % dias, hours=10)
    return (indice >= inicio) & (indice < inicio + pd.Timedelta(hours=3))


def _puntos(sede, c):
    """Cada punto: nombre, tablero, dispositivo, kW medido, kW real, kvar. El general suma lo real."""
    luz1_medida = np.where(c["_dia_lectura_imposible"], c["luz1"] * FACTOR_LECTURA_IMPOSIBLE, c["luz1"])
    general = c["chiller"] + c["luz1"] + c["luz2"] + c["otros"]
    kvar_general = (
        TANGENTE["chiller"] * c["chiller"]
        + TANGENTE["luz"] * (c["luz1"] + c["luz2"])
        + TANGENTE["otros"] * c["otros"]
    )
    tablero = f"{sede} Tablero"
    return [
        (f"{sede} General", tablero, DISPOSITIVO_4000A, general, general, kvar_general),
        (
            f"{sede} Chiller",
            tablero,
            DISPOSITIVO_4000A,
            c["chiller"],
            c["chiller"],
            TANGENTE["chiller"] * c["chiller"],
        ),
        (
            f"{sede} Alumbrado 1",
            f"{sede} Alumbrado",
            DISPOSITIVO_600A.format(k=1),
            luz1_medida,
            c["luz1"],
            TANGENTE["luz"] * luz1_medida,
        ),
        (
            f"{sede} Alumbrado 2",
            f"{sede} Alumbrado",
            DISPOSITIVO_600A.format(k=2),
            c["luz2"],
            c["luz2"],
            TANGENTE["luz"] * c["luz2"],
        ),
    ]


def _punto_crudo(indice, punto, tablero, dispositivo, medida, real, kvar, rng, es_4000a, congelar):
    n = len(indice)
    tension = (TENSION_4000A if es_4000a else TENSION_600A) + rng.normal(0, 1.0, n)
    pf = np.clip(real / np.sqrt(real**2 + kvar**2 + 1e-9), 0.3, 1.0)
    corriente = np.where(real > 0, real * 1000 / (np.sqrt(3) * tension * pf), 0.0)
    kwh = rng.uniform(10_000, 60_000) + np.cumsum(medida / 60)
    if congelar is not None:
        kwh = np.where(congelar, kwh[np.argmax(congelar)], kwh)
    kvarh_f = rng.uniform(1_000, 9_000) + np.cumsum(np.clip(kvar, 0, None) / 60)
    kvarh_b = rng.uniform(100, 900) + np.cumsum(np.clip(-kvar, 0, None) / 60)
    datos = dict.fromkeys(ENCABEZADOS.values(), np.nan)
    datos.update(
        {
            ENCABEZADOS["fecha"]: indice.strftime("%Y-%m-%d"),
            ENCABEZADOS["hora"]: indice.strftime("%H:%M"),
            ENCABEZADOS["tablero"]: tablero,
            ENCABEZADOS["punto"]: punto,
            ENCABEZADOS["dispositivo"]: dispositivo,
            ENCABEZADOS["p_raw"]: medida / 1000 if es_4000a else medida,
            ENCABEZADOS["q_raw"]: kvar if es_4000a else kvar * 1000,
            ENCABEZADOS["kwh_adelante"]: kwh,
            ENCABEZADOS["kwh_atras"]: 5.0,
            ENCABEZADOS["kvarh_adelante"]: kvarh_f,
            ENCABEZADOS["kvarh_atras"]: kvarh_b,
            ENCABEZADOS["v_rs"]: tension,
            ENCABEZADOS["v_st"]: tension + 0.3,
            ENCABEZADOS["v_rt"]: tension - 0.2,
            ENCABEZADOS["i_r"]: corriente,
            ENCABEZADOS["i_s"]: corriente * 1.01,
            ENCABEZADOS["i_t"]: corriente * 0.99,
        }
    )
    return pd.DataFrame(datos)


def _quitar_huecos(df, rng, fraccion):
    """Quita corridas de 1 a 3 minutos (sin tocar la primera ni la última fila)."""
    n = len(df)
    inicios = rng.choice(np.arange(1, n - 3), size=max(int(n * fraccion) // 2, 1), replace=False)
    largos = rng.choice([1, 2, 3], size=len(inicios), p=[0.6, 0.3, 0.1])
    quitar = np.zeros(n, dtype=bool)
    for i, largo in zip(inicios, largos, strict=True):
        quitar[i : i + largo] = True
    return df[~quitar].reset_index(drop=True), int(quitar.sum())


def _inyectar_ceros(df, rng, cantidad):
    """Filas con toda la medición en cero (dato perdido codificado como cero)."""
    posiciones = rng.choice(np.arange(1, len(df)), size=cantidad, replace=False)
    medidas = [
        c
        for k, c in ENCABEZADOS.items()
        if k not in ("fecha", "hora", "tablero", "punto", "dispositivo") and not k.startswith("thd")
    ]
    salida = df.copy()
    salida.loc[salida.index[posiciones], medidas] = 0.0
    return salida, cantidad


def _inyectar_duplicados(df, rng, cantidad):
    """Una segunda lectura casi igual en el mismo minuto (solo filas que no sean ceros falsos)."""
    sin_cero = df.index[df[ENCABEZADOS["kwh_adelante"]] > 0].to_numpy()
    elegidas = rng.choice(sin_cero[1:], size=cantidad, replace=False)
    copias = df.loc[elegidas].copy()
    copias[ENCABEZADOS["p_raw"]] *= 1 + 0.01 * rng.standard_normal(cantidad)
    copias[ENCABEZADOS["kwh_adelante"]] += 0.05
    return pd.concat([df, copias], ignore_index=True), cantidad
