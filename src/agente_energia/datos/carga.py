"""Carga del CSV de consumo y limpieza de sus defectos conocidos.

Defectos observados en los datos del cliente y cómo se tratan:
- Potencia con escala distinta según el aparato -> se lleva todo a kW y kvar (ver esquema.REGLAS).
- Filas con la medición completa en cero y el contador de energía en cero: es un dato perdido
  codificado como cero (el contador vuelve a su valor a la fila siguiente). Se marcan como NaN.
- Dos lecturas casi iguales en el mismo minuto -> se unen (promedio de lo instantáneo, máximo del contador).

Lo que NO se tolera (se falla con un error claro en vez de producir cifras dudosas): fechas que no son
AAAA-MM-DD HH:MM, números ilegibles en más del 1 % de las filas (p. ej. decimales con coma), puntos sin
nombre y un mismo punto asociado a más de un tablero o dispositivo.
"""

import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from agente_energia.datos.esquema import ENCABEZADOS, ErrorEsquema, regla_unidad, renombrar_columnas

INSTANTANEAS = (
    "kw",
    "kvar",
    "v_rs",
    "v_st",
    "v_rt",
    "i_r",
    "i_s",
    "i_t",
    "thdv_a",
    "thdv_b",
    "thdv_c",
    "thdi_a",
    "thdi_b",
    "thdi_c",
)
CONTADORES = ("kwh_adelante", "kwh_atras", "kvarh_adelante", "kvarh_atras")
FORMATO_TIEMPO = "%Y-%m-%d %H:%M"
FRACCION_ILEGIBLE_MAXIMA = 0.01
FRACCION_TENSION_IMPLAUSIBLE = (
    0.25  # una tensión >25 % fuera de la mediana del punto es un valor copiado o corrupto
)
COLUMNAS_TENSION = ("v_rs", "v_st", "v_rt")
VARIABLE_DATOS = "AGENTE_DATOS_DIR"


@dataclass(frozen=True)
class ReporteCarga:
    filas_leidas: int
    filas_utiles: int
    duplicados_eliminados: int
    ceros_falsos: int
    valores_ilegibles: int
    desde: pd.Timestamp
    hasta: pd.Timestamp
    puntos: tuple[str, ...]
    valores_implausibles: int = 0


def carpeta_datos() -> Path:
    """Carpeta local con los datos del cliente, indicada en la variable de entorno AGENTE_DATOS_DIR."""
    valor = os.environ.get(VARIABLE_DATOS)
    if not valor:
        raise FileNotFoundError(
            f"ERROR: la variable de entorno {VARIABLE_DATOS} no está definida.\n"
            "WHY: los datos del cliente no viajan en el repositorio.\n"
            f"FIX: definir {VARIABLE_DATOS} con la carpeta local donde están el CSV y los recibos."
        )
    carpeta = Path(valor)
    if not carpeta.is_dir():
        raise FileNotFoundError(
            f"ERROR: {VARIABLE_DATOS} apunta a {carpeta}, que no es una carpeta existente.\n"
            "WHY: sin ella no se encuentran los datos.\n"
            f"FIX: corregir la ruta de {VARIABLE_DATOS}."
        )
    return carpeta


def cargar_csv(ruta: str | Path) -> tuple[pd.DataFrame, ReporteCarga]:
    ruta = Path(ruta)
    if not ruta.is_file():
        raise FileNotFoundError(
            f"ERROR: no existe el archivo {ruta}.\n"
            "WHY: los datos del cliente no viajan en el repositorio.\n"
            f"FIX: pasar la ruta completa del CSV, o definir {VARIABLE_DATOS} y usar carpeta_datos()."
        )
    return normalizar(pd.read_csv(ruta, encoding="utf-8-sig", low_memory=False))


def normalizar(crudo: pd.DataFrame) -> tuple[pd.DataFrame, ReporteCarga]:
    """Convierte el CSV crudo en una tabla limpia (kW, kvar, contadores) sin modificar la entrada."""
    df = renombrar_columnas(crudo)
    if df.empty:
        raise ErrorEsquema(
            "ERROR: el archivo no tiene filas de datos (sin filas).\n"
            "WHY: no hay nada que analizar.\n"
            "FIX: verificar que sea el CSV completo y no solo el encabezado."
        )
    _exigir_identificacion(df)
    df = df.assign(ts=_parsear_tiempo(df))
    df, ilegibles = _llevar_a_unidades_fisicas(df)
    df = df.drop(columns=["fecha", "hora", "p_raw", "q_raw"])
    df, implausibles = _enmascarar_tensiones_implausibles(df)
    df, ceros_falsos = _marcar_ceros_falsos(df)
    df, duplicados = _unir_duplicados(df)
    df = df.sort_values(["punto", "ts"]).reset_index(drop=True)
    reporte = ReporteCarga(
        filas_leidas=len(crudo),
        filas_utiles=len(df),
        duplicados_eliminados=duplicados,
        ceros_falsos=ceros_falsos,
        valores_ilegibles=ilegibles,
        valores_implausibles=implausibles,
        desde=df["ts"].min(),
        hasta=df["ts"].max(),
        puntos=tuple(sorted(df["punto"].unique())),
    )
    return df, reporte


def _exigir_identificacion(df: pd.DataFrame) -> None:
    for columna in ("punto", "dispositivo", "tablero"):
        vacias = int(df[columna].isna().sum())
        if vacias:
            raise ErrorEsquema(
                f"ERROR: {vacias} filas sin '{ENCABEZADOS[columna]}'.\n"
                "WHY: sin saber de qué aparato es la lectura no se puede convertir su unidad ni agruparla.\n"
                f"FIX: completar o eliminar esas filas en el archivo de origen."
            )
    asociaciones = df.groupby("punto")[["tablero", "dispositivo"]].nunique().max(axis=1)
    ambiguos = sorted(asociaciones[asociaciones > 1].index)
    if ambiguos:
        raise ErrorEsquema(
            f"ERROR: los puntos {ambiguos} aparecen con más de un tablero o dispositivo.\n"
            "WHY: se fundirían lecturas de aparatos distintos (con unidades distintas) en una sola serie.\n"
            "FIX: dar nombres de punto únicos en el archivo de origen."
        )


def _parsear_tiempo(df: pd.DataFrame) -> pd.Series:
    texto = df["fecha"].astype("string").str.strip() + " " + df["hora"].astype("string").str.strip()
    ts = pd.to_datetime(texto, format=FORMATO_TIEMPO, errors="coerce")
    invalidas = int(ts.isna().sum())
    if invalidas:
        ejemplos = texto[ts.isna()].dropna().head(3).tolist()
        plural = "filas" if invalidas > 1 else "fila"
        raise ErrorEsquema(
            f"ERROR: {invalidas} {plural} con Fecha u Hora inválida (ejemplos: {ejemplos or 'vacías'}).\n"
            "WHY: sin marca de tiempo no se pueden ordenar ni agrupar las lecturas, y un formato "
            "distinto (p. ej. 01/04/2026) podría leerse con el mes y el día invertidos.\n"
            "FIX: Fecha debe ser AAAA-MM-DD y Hora HH:MM."
        )
    return ts


def _numerico(serie: pd.Series, canonico: str) -> tuple[pd.Series, int]:
    numero = pd.to_numeric(serie, errors="coerce")
    ilegibles = int((serie.notna() & numero.isna()).sum())
    if ilegibles > FRACCION_ILEGIBLE_MAXIMA * len(serie):
        raise ErrorEsquema(
            f"ERROR: {ilegibles} de {len(serie)} valores de '{ENCABEZADOS[canonico]}' no son números.\n"
            "WHY: convertirlos en faltantes produciría totales de energía falsos (por ejemplo, 0 kWh).\n"
            "FIX: revisar el archivo; el separador decimal debe ser el punto (¿vienen con coma?)."
        )
    return numero, ilegibles


def _llevar_a_unidades_fisicas(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    reglas = {d: regla_unidad(d) for d in df["dispositivo"].unique()}
    p_a_kw = df["dispositivo"].map(lambda d: reglas[d].p_a_kw)
    q_a_kvar = df["dispositivo"].map(lambda d: reglas[d].q_a_kvar)
    numeros, ilegibles = {}, 0
    for canonico in ("p_raw", "q_raw", *CONTADORES, *INSTANTANEAS[2:]):
        numeros[canonico], malos = _numerico(df[canonico], canonico)
        ilegibles += malos
    p_raw, q_raw = numeros.pop("p_raw"), numeros.pop("q_raw")
    return df.assign(kw=p_raw * p_a_kw, kvar=q_raw * q_a_kvar, **numeros), ilegibles


def _enmascarar_tensiones_implausibles(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Marca como faltante una tensión >25 % fuera de la mediana de su punto (valor copiado de otra columna).

    Solo se tocan valores positivos: un cero es otro defecto (fila de relleno) y se trata aparte.
    """
    salida = df.copy()
    total = 0
    for columna in COLUMNAS_TENSION:
        mediana = df.groupby("punto")[columna].transform(lambda s: s[s > 0].median())
        fuera = (df[columna] > (1 + FRACCION_TENSION_IMPLAUSIBLE) * mediana) | (
            (df[columna] > 0) & (df[columna] < (1 - FRACCION_TENSION_IMPLAUSIBLE) * mediana)
        )
        total += int(fuera.sum())
        salida.loc[fuera, columna] = np.nan
    return salida, total


def _marcar_ceros_falsos(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    mediana = df.groupby("punto")["kwh_adelante"].transform("median")
    falsa = (df["kwh_adelante"] == 0) & (mediana > 0)
    salida = df.copy()
    salida.loc[falsa, [*CONTADORES, *INSTANTANEAS]] = np.nan
    return salida, int(falsa.sum())


def _unir_duplicados(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    claves = ["punto", "ts"]
    repetida = df.duplicated(claves, keep=False)
    if not repetida.any():
        return df, 0
    agregacion = {c: "mean" for c in INSTANTANEAS} | {c: "max" for c in CONTADORES}
    agregacion |= {"tablero": "first", "dispositivo": "first"}
    unidas = df[repetida].groupby(claves, as_index=False, sort=False).agg(agregacion)
    combinada = pd.concat([df[~repetida], unidas[df.columns]], ignore_index=True)
    return combinada, int(df.duplicated(claves).sum())
