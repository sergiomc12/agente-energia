"""Carga del CSV de consumo y limpieza de sus defectos conocidos.

Defectos observados en los datos del cliente y cómo se tratan:
- Potencia con escala distinta según el aparato -> las unidades se INFIEREN de los datos con física
  (datos/unidades.py); la regla por nombre de aparato (esquema.REGLAS) solo es un respaldo.
- Filas con la medición completa en cero y el contador de energía en cero: es un dato perdido
  codificado como cero (el contador vuelve a su valor a la fila siguiente). Se marcan como NaN.
- Dos lecturas casi iguales en el mismo minuto -> se unen (promedio de lo instantáneo, máximo del contador).

Lo que NO se tolera (se falla con un error claro en vez de producir cifras dudosas): fechas que no son
AAAA-MM-DD HH:MM, números ilegibles en más del 1 % de las filas (p. ej. decimales con coma), puntos sin
nombre, un mismo punto asociado a más de un tablero o dispositivo, y aparatos cuyas unidades no se pueden
determinar.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from agente_energia.cadencia import cadencia_del_conjunto, cadencias_por_punto
from agente_energia.datos.esquema import (
    ENCABEZADOS,
    DispositivoDesconocido,
    ErrorEsquema,
    ReglaUnidad,
    regla_unidad,
    renombrar_columnas,
)
from agente_energia.datos.unidades import (
    VENTANA_TAN_PHI,
    UnidadesInferidas,
    UnidadesNoDeterminables,
    con_reactiva_de_regla,
    inferir_unidades,
)

INSTANTANEAS_CRUDAS = (
    "p_raw",
    "q_raw",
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
FRACCION_TENSION_IMPLAUSIBLE = 0.25  # una tensión >25 % fuera de la mediana del punto es un valor copiado o corrupto
COLUMNAS_TENSION = ("v_rs", "v_st", "v_rt")
VARIABLE_DATOS = "AGENTE_DATOS_DIR"
RAZON_CADENCIAS_DISTINTAS = 2.0  # un punto 2 veces más lento que el más rápido ya cuenta como «cadencia distinta»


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
    unidades: dict[str, UnidadesInferidas] = field(default_factory=dict)
    advertencias: tuple[str, ...] = ()
    cadencia_min: float = 1.0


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
    """Convierte el CSV crudo en una tabla limpia (kW, kvar, kWh) sin modificar la entrada.

    Orden: números, máscaras de datos corruptos, unión de duplicados (todo en unidades crudas) y, al final,
    inferencia de unidades y conversión.
    """
    df = renombrar_columnas(crudo)
    if df.empty:
        raise ErrorEsquema(
            "ERROR: el archivo no tiene filas de datos (sin filas).\n"
            "WHY: no hay nada que analizar.\n"
            "FIX: verificar que sea el CSV completo y no solo el encabezado."
        )
    _exigir_identificacion(df)
    # el nombre del dispositivo es una clave: si llega numérico, str() y el valor crudo no coincidirían al buscar
    df = df.assign(dispositivo=df["dispositivo"].astype(str), ts=_parsear_tiempo(df)).drop(columns=["fecha", "hora"])
    df, ilegibles = _convertir_a_numeros(df)
    df, implausibles = _enmascarar_tensiones_implausibles(df)
    df, ceros_falsos = _marcar_ceros_falsos(df)
    df, duplicados = _unir_duplicados(df)
    unidades, advertencias = _resolver_unidades(df)
    advertencias += _avisos_de_cadencia(df)
    df = _aplicar_unidades(df, unidades)
    df = df.sort_values(["punto", "ts"]).reset_index(drop=True)
    reporte = ReporteCarga(
        filas_leidas=len(crudo),
        filas_utiles=len(df),
        duplicados_eliminados=duplicados,
        ceros_falsos=ceros_falsos,
        valores_ilegibles=ilegibles,
        desde=df["ts"].min(),
        hasta=df["ts"].max(),
        puntos=tuple(sorted(df["punto"].unique())),
        valores_implausibles=implausibles,
        unidades=unidades,
        advertencias=tuple(advertencias),
        cadencia_min=cadencia_del_conjunto(df),
    )
    return df, reporte


def _exigir_identificacion(df: pd.DataFrame) -> None:
    for columna in ("punto", "dispositivo", "tablero"):
        vacias = int(df[columna].isna().sum())
        if vacias:
            raise ErrorEsquema(
                f"ERROR: {vacias} filas sin '{ENCABEZADOS[columna]}'.\n"
                "WHY: sin saber de qué aparato es la lectura no se puede convertir su unidad ni agruparla.\n"
                "FIX: completar o eliminar esas filas en el archivo de origen."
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


def _convertir_a_numeros(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Pasa a número todas las columnas de medición (aún en las unidades crudas del aparato)."""
    numeros, ilegibles = {}, 0
    for canonico in (*INSTANTANEAS_CRUDAS, *CONTADORES):
        numeros[canonico], malos = _numerico(df[canonico], canonico)
        ilegibles += malos
    return df.assign(**numeros), ilegibles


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
    salida.loc[falsa, [*CONTADORES, *INSTANTANEAS_CRUDAS]] = np.nan
    return salida, int(falsa.sum())


def _unir_duplicados(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    claves = ["punto", "ts"]
    repetida = df.duplicated(claves, keep=False)
    if not repetida.any():
        return df, 0
    agregacion = {c: "mean" for c in INSTANTANEAS_CRUDAS} | {c: "max" for c in CONTADORES}
    agregacion |= {"tablero": "first", "dispositivo": "first"}
    unidas = df[repetida].groupby(claves, as_index=False, sort=False).agg(agregacion)
    combinada = pd.concat([df[~repetida], unidas[df.columns]], ignore_index=True)
    return combinada, int(df.duplicated(claves).sum())


def _avisos_de_cadencia(df: pd.DataFrame) -> list[str]:
    """Avisa si los puntos miden con cadencias muy distintas: `cadencia_min` del reporte es solo la más frecuente."""
    cadencias = cadencias_por_punto(df)
    if len(cadencias) < 2 or max(cadencias.values()) <= RAZON_CADENCIAS_DISTINTAS * min(cadencias.values()):
        return []
    lentos = sorted(str(p) for p, c in cadencias.items() if c > RAZON_CADENCIAS_DISTINTAS * min(cadencias.values()))
    return [
        f"Los puntos miden con cadencias distintas ({min(cadencias.values()):g} a {max(cadencias.values()):g} min; "
        f"más lentos: {', '.join(lentos[:5])}). `cadencia_min` es la más frecuente; las herramientas de calidad "
        "usan la de cada punto, pero sumar o comparar puntos de cadencias distintas exige cuidado."
    ]


def _regla_o_ninguna(dispositivo: str) -> ReglaUnidad | None:
    try:
        return regla_unidad(dispositivo)
    except DispositivoDesconocido:
        return None


def _resolver_unidades(df: pd.DataFrame) -> tuple[dict[str, UnidadesInferidas], list[str]]:
    """Unidades de cada tipo de aparato: manda la física; la regla por nombre es un respaldo con aviso."""
    resueltas: dict[str, UnidadesInferidas] = {}
    avisos: list[str] = []
    for dispositivo, grupo in df.groupby("dispositivo"):
        regla = _regla_o_ninguna(str(dispositivo))
        try:
            inferidas = inferir_unidades(grupo)
        except UnidadesNoDeterminables as error:
            if regla is None:
                raise DispositivoDesconocido(
                    f"ERROR: no se conocen las unidades del dispositivo {dispositivo!r} y no se pudieron "
                    f"inferir de los datos.\n"
                    "WHY: la potencia viene en escalas distintas según el aparato; "
                    "sin ellas se mezclarían MW con kW.\n"
                    f"FIX: declarar las unidades en datos/esquema.py (REGLAS) o aportar más lecturas con carga. "
                    f"Detalle: {str(error).splitlines()[0]}"
                ) from error
            resueltas[str(dispositivo)] = UnidadesInferidas(
                regla.p_a_kw, regla.q_a_kvar, 1.0, "baja", {"fuente": f"regla por nombre ({regla.familia})"}
            )
            avisos.append(
                f"Unidades de {dispositivo!r} tomadas de la regla por nombre ({regla.nota}); "
                "no se pudieron verificar con los datos."
            )
            continue
        final, avisos_del_aparato = _reconciliar_con_regla(str(dispositivo), inferidas, regla)
        resueltas[str(dispositivo)] = final
        avisos.extend(avisos_del_aparato)
    return resueltas, avisos


def _regla_de_reactiva_creible(inferidas: UnidadesInferidas, regla: ReglaUnidad) -> tuple[bool, str]:
    """La regla por nombre solo vale para la reactiva si los datos no la refutan ya ni la vuelven inverosímil.

    - Si la regla de potencia del mismo aparato ya fue refutada, la regla entera es sospechosa.
    - Si la física propuso una escala con tan φ plausible, la de la regla debe dar también una tan φ plausible: con
      una tan φ de 1e-4 la regla dejaría la reactiva mil veces más chica sin indicio alguno (riesgo no acotado),
      mientras que ceder a lo inferido solo se equivoca por una tan φ de ~0,02 a 0,05 (riesgo acotado).
    """
    if regla.p_a_kw != inferidas.p_a_kw:
        return False, "su escala de potencia ya fue refutada por los datos"
    tan_inferida = inferidas.evidencia.get("tan_phi_mediana")
    if tan_inferida is not None:
        tan_regla = float(tan_inferida) * regla.q_a_kvar / inferidas.q_a_kvar
        if not VENTANA_TAN_PHI[0] <= tan_regla <= VENTANA_TAN_PHI[1]:
            return False, f"con ella la tan φ sería {tan_regla:.2g}, fuera de lo plausible"
    return True, ""


def _reconciliar_con_regla(
    nombre: str, inferidas: UnidadesInferidas, regla: ReglaUnidad | None
) -> tuple[UnidadesInferidas, list[str]]:
    """Decide qué escala usar cuando hay inferencia y, quizá, una regla por nombre; devuelve los avisos.

    La potencia activa se verifica siempre con V·I. La reactiva solo si `q_decision` es «fisica»: si la física
    no la distingue de una reactiva despreciable y hay regla por nombre, se usa la regla únicamente si es creíble
    (`_regla_de_reactiva_creible`); si no, se conserva lo inferido y se avisa.
    """
    avisos: list[str] = []
    final = inferidas
    reactiva_avisada = False
    if regla is not None and inferidas.q_decision != "fisica":
        reactiva_avisada = True
        creible, motivo = _regla_de_reactiva_creible(inferidas, regla)
        if creible:
            final = con_reactiva_de_regla(inferidas, regla.q_a_kvar)
            avisos.append(
                f"La escala de la reactiva de {nombre!r} no se pudo verificar con los datos ({inferidas.q_decision}); "
                f"se usó la regla por nombre ({regla.nota})."
            )
        else:
            avisos.append(
                f"La escala de la reactiva de {nombre!r} no se pudo verificar con los datos ({inferidas.q_decision}) "
                f"y la regla por nombre no es creíble ({motivo}); se conservó la inferida (x{inferidas.q_a_kvar:g} "
                "a kvar): confirmar las unidades."
            )
    elif regla is not None and regla.q_a_kvar != inferidas.q_a_kvar:
        avisos.append(
            f"La reactiva de {nombre!r} difiere de la regla por nombre ({regla.nota}): los datos indican "
            f"x{inferidas.q_a_kvar:g} a kvar; se usó lo inferido."
        )
    if regla is not None and regla.p_a_kw != inferidas.p_a_kw:
        avisos.append(
            f"La potencia de {nombre!r} difiere de la regla por nombre ({regla.nota}): los datos indican "
            f"x{inferidas.p_a_kw:g} a kW; se usó lo inferido."
        )
    if final.confianza != "alta":
        claves = ("puntos_discrepantes", "contador", "contador_reactivo") + (() if reactiva_avisada else ("reactiva",))
        motivos = "; ".join(str(final.evidencia[k]) for k in claves if k in final.evidencia)
        if motivos or not reactiva_avisada:
            avisos.append(
                f"Unidades de {nombre!r} con confianza {final.confianza}: {motivos or 'verificación parcial'}."
            )
    return final, avisos


def _aplicar_unidades(df: pd.DataFrame, unidades: dict[str, UnidadesInferidas]) -> pd.DataFrame:
    p_a_kw = df["dispositivo"].map(lambda d: unidades[d].p_a_kw)
    q_a_kvar = df["dispositivo"].map(lambda d: unidades[d].q_a_kvar)
    contador_activo = df["dispositivo"].map(lambda d: unidades[d].contador_a_kwh)
    contador_reactivo = df["dispositivo"].map(lambda d: unidades[d].contador_reactivo_a_kvarh)
    convertidos = {
        columna: df[columna] * (contador_activo if columna.startswith("kwh") else contador_reactivo)
        for columna in CONTADORES
    }
    return df.assign(kw=df["p_raw"] * p_a_kw, kvar=df["q_raw"] * q_a_kvar, **convertidos).drop(
        columns=["p_raw", "q_raw"]
    )
