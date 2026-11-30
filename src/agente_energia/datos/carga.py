"""Carga del CSV de consumo y limpieza de sus defectos conocidos.

Defectos observados en datos de un local real y cómo se tratan:
- Potencia con escala distinta según el aparato -> las unidades se INFIEREN de los datos con física
  (datos/unidades.py); las unidades declaradas en el encabezado (datos/unidades_declaradas.py) y la regla por nombre
  de aparato (esquema.REGLAS) solo son respaldos, por ese orden.
- Filas con la medición completa en cero y el contador de energía en cero: es un dato perdido
  codificado como cero (el contador vuelve a su valor a la fila siguiente). Se marcan como NaN.
- Dos lecturas casi iguales en el mismo minuto -> se unen (promedio de lo instantáneo, máximo del contador).

El CSV de otro local no tiene por qué parecerse al del ejemplo: `normalizar` reconoce los encabezados con sus variantes
y unidades (datos/sinonimos.py, datos/esquema.py), acepta la marca de tiempo en una columna o en dos
(datos/tiempo.py) y `cargar_csv` detecta separador, decimal y codificación (datos/lectura.py). Lo que no se puede
resolver sin adivinar (dos columnas para el mismo campo, fechas ambiguas, formato ancho) se rechaza con un error que
dice cómo arreglarlo; el tablero y el dispositivo, si faltan, valen el propio punto de medición.

Lo que NO se tolera (se falla con un error claro en vez de producir cifras dudosas): fechas que no se pueden leer,
números ilegibles en más del 1 % de las filas (p. ej. decimales con coma en un DataFrame ya leído), puntos sin nombre,
un mismo punto asociado a más de un tablero o dispositivo, y aparatos cuyas unidades no se pueden determinar.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
import pandas as pd

from agente_energia.cadencia import cadencia_del_conjunto, cadencias_por_punto
from agente_energia.datos.esquema import (
    ENCABEZADOS,
    ORIGEN_POR_NOMBRE,
    DispositivoDesconocido,
    ErrorEsquema,
    EsquemaResuelto,
    ReglaUnidad,
    regla_unidad,
    resolver_columnas,
)
from agente_energia.datos.lectura import FormatoArchivo, leer_csv
from agente_energia.datos.tiempo import ResultadoTiempo, parsear_marca_de_tiempo
from agente_energia.datos.unidades import (
    VENTANA_TAN_PHI,
    UnidadesInferidas,
    UnidadesNoDeterminables,
    con_reactiva_de_regla,
    inferir_unidades,
)
from agente_energia.datos.unidades_declaradas import (
    FUENTE,
    UnidadesDeclaradas,
    aviso_si_discrepa_de_la_regla,
    convertir_referencias,
    declaradas_de,
    reconciliar_contadores,
    regla_efectiva,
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
COLUMNAS_DE_TIEMPO = ("fecha", "hora", "marca_tiempo")
FRACCION_ILEGIBLE_MAXIMA = 0.01
FRACCION_TENSION_IMPLAUSIBLE = 0.25  # una tensión >25 % fuera de la mediana del punto es un valor copiado o corrupto
COLUMNAS_TENSION = ("v_rs", "v_st", "v_rt")
VARIABLE_DATOS = "AGENTE_DATOS_DIR"
RAZON_CADENCIAS_DISTINTAS = 2.0  # un punto 2 veces más lento que el más rápido ya cuenta como «cadencia distinta»
FRACCION_SOLO_FECHA_REPETIDA = (
    0.05  # con solo fecha, más de 5 % de lecturas repetidas en (punto, día) delata una hora perdida
)
MIN_FILAS_CONTADOR_REACTIVO = 10  # mismas filas que pide la inferencia de unidades para verificar un contador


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
    # Qué se entendió del archivo (todo se informa para que nada se adivine en silencio):
    mapeo: dict[str, str] = field(default_factory=dict)  # campo canónico -> encabezado del archivo del que salió
    columnas_ignoradas: tuple[str, ...] = ()  # columnas del archivo sin equivalente en el contrato
    unidades_declaradas: dict[str, str] = field(default_factory=dict)  # campo -> unidad del encabezado («kW»...)
    formato_tiempo: str = ""  # cómo se leyó la marca de tiempo, p. ej. «dd/mm/aaaa HH:MM:SS»
    formato_archivo: dict[str, str] = field(default_factory=dict)  # separador, decimal y codificación (solo cargar_csv)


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


def cargar_csv(
    ruta: str | Path,
    *,
    mapeo: Mapping[str, str] | None = None,
    dayfirst: bool | None = None,
    separador: str | None = None,
    decimal: str | None = None,
    codificacion: str | None = None,
    punto_unico: str | None = None,
) -> tuple[pd.DataFrame, ReporteCarga]:
    """Lee un CSV de consumo y lo normaliza (ver `normalizar`). Los parámetros opcionales fuerzan lo que se detecta.

    `separador`, `decimal` y `codificacion` fijan el formato del archivo cuando la muestra engaña; `mapeo`,
    `dayfirst` y `punto_unico` se pasan a `normalizar`.
    """
    ruta = Path(ruta)
    if not ruta.is_file():
        raise FileNotFoundError(
            f"ERROR: no existe el archivo {ruta}.\n"
            "WHY: los datos del cliente no viajan en el repositorio.\n"
            f"FIX: pasar la ruta completa del CSV, o definir {VARIABLE_DATOS} y usar carpeta_datos()."
        )
    crudo, formato = leer_csv(ruta, separador=separador, decimal=decimal, codificacion=codificacion)
    salida, reporte = normalizar(crudo, mapeo=mapeo, dayfirst=dayfirst, punto_unico=punto_unico)
    return salida, _con_formato_de_archivo(reporte, formato)


def _con_formato_de_archivo(reporte: ReporteCarga, formato: FormatoArchivo) -> ReporteCarga:
    descripcion = {"codificacion": formato.codificacion, "separador": formato.separador, "decimal": formato.decimal}
    if formato.miles:
        descripcion["miles"] = formato.miles
    avisos = reporte.advertencias
    if not formato.es_estandar:
        avisos = (f"El archivo se leyó con {formato.describir()} (distinto del formato del local de ejemplo).", *avisos)
    return replace(reporte, formato_archivo=descripcion, advertencias=avisos)


def normalizar(
    crudo: pd.DataFrame,
    *,
    mapeo: Mapping[str, str] | None = None,
    dayfirst: bool | None = None,
    punto_unico: str | None = None,
) -> tuple[pd.DataFrame, ReporteCarga]:
    """Convierte el CSV crudo en una tabla limpia (kW, kvar, kWh) sin modificar la entrada.

    Orden: columnas y marca de tiempo, números, tensión y corriente en V y A, máscaras de datos corruptos, unión de
    duplicados (todo en unidades crudas) y, al final, inferencia de unidades y conversión.

    `mapeo` fuerza campos concretos (campo canónico -> encabezado del archivo) y resuelve las competencias entre
    columnas; `dayfirst` fija el orden de las fechas ambiguas; `punto_unico` da nombre al punto de un archivo de un
    solo medidor sin columna de punto. Ver `resolver_columnas` y `parsear_marca_de_tiempo`.
    """
    esquema = resolver_columnas(crudo, mapeo, punto_unico=punto_unico)
    df, tiempo, avisos_de_identificacion = _preparar_identificacion_y_tiempo(esquema, dayfirst)
    df, ilegibles = _convertir_a_numeros(df, esquema.mapeo)
    df, unidades_validas, avisos_de_referencias = convertir_referencias(df, esquema.unidades, esquema.mapeo)
    df, implausibles = _enmascarar_tensiones_implausibles(df)
    df, ceros_falsos = _marcar_ceros_falsos(df)
    df, duplicados = _unir_duplicados(df)
    unidades, avisos_de_unidades = _resolver_unidades(df, declaradas_de(unidades_validas))
    avisos = (avisos_de_identificacion, avisos_de_referencias, avisos_de_unidades)
    advertencias = _advertencias(esquema, tiempo, df, *avisos)
    df = _aplicar_unidades(df, unidades).sort_values(["punto", "ts"]).reset_index(drop=True)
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
        advertencias=advertencias,
        cadencia_min=cadencia_del_conjunto(df),
        mapeo=dict(esquema.mapeo),
        columnas_ignoradas=esquema.ignoradas,
        unidades_declaradas={campo: unidad.texto for campo, unidad in unidades_validas.items()},
        formato_tiempo=tiempo.descripcion,
    )
    return df, reporte


def _preparar_identificacion_y_tiempo(
    esquema: EsquemaResuelto, dayfirst: bool | None
) -> tuple[pd.DataFrame, ResultadoTiempo, list[str]]:
    """Tabla con la identificación completa y validada, los identificadores como texto y la marca `ts`."""
    df = esquema.tabla
    if df.empty:
        raise ErrorEsquema(
            "ERROR: el archivo no tiene filas de datos (sin filas).\n"
            "WHY: no hay nada que analizar.\n"
            "FIX: verificar que sea el CSV completo y no solo el encabezado."
        )
    df, avisos = _completar_identificacion(df, esquema.mapeo)
    _exigir_identificacion(df, esquema.mapeo)
    tiempo = _marca_de_tiempo(df, dayfirst)
    df = _con_identificadores_de_texto(df).assign(ts=tiempo.ts).drop(columns=[c for c in COLUMNAS_DE_TIEMPO if c in df])
    _exigir_hora_si_solo_hay_fecha(df, tiempo)
    return df, tiempo, avisos


def _completar_identificacion(df: pd.DataFrame, mapeo: Mapping[str, str]) -> tuple[pd.DataFrame, list[str]]:
    """Si el archivo no trae tablero o dispositivo, cada punto es su propio tablero y su propio tipo de aparato."""
    nuevas, avisos = {}, []
    if "tablero" not in mapeo:
        nuevas["tablero"] = df["punto"]
        avisos.append("El archivo no trae columna de tablero: se usó el propio punto de medición como tablero.")
    if "dispositivo" not in mapeo:
        nuevas["dispositivo"] = df["punto"]
        avisos.append(
            "El archivo no trae columna de dispositivo: se usó el propio punto de medición como dispositivo, así que "
            "las unidades se infieren punto por punto."
        )
    return df.assign(**nuevas), avisos


def _exigir_identificacion(df: pd.DataFrame, nombres: Mapping[str, str]) -> None:
    for columna in ("punto", "dispositivo", "tablero"):
        vacias = int(df[columna].isna().sum())
        if vacias:
            raise ErrorEsquema(
                f"ERROR: {vacias} filas sin '{nombres.get(columna, ENCABEZADOS[columna])}'.\n"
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


def _con_identificadores_de_texto(df: pd.DataFrame) -> pd.DataFrame:
    # los nombres son claves: si llegan numéricos (p. ej. un id de medidor), str() y el valor crudo no coincidirían
    return df.assign(
        punto=df["punto"].astype(str), tablero=df["tablero"].astype(str), dispositivo=df["dispositivo"].astype(str)
    )


def _marca_de_tiempo(df: pd.DataFrame, dayfirst: bool | None) -> ResultadoTiempo:
    if "marca_tiempo" in df.columns:
        return parsear_marca_de_tiempo(
            df["marca_tiempo"], dayfirst=dayfirst, grupos=df["punto"], nombre="marca de tiempo"
        )
    fecha = df["fecha"]
    if pd.api.types.is_datetime64_any_dtype(fecha):
        fecha = fecha.dt.strftime("%Y-%m-%d")
    texto = fecha.astype("string").str.strip() + " " + df["hora"].astype("string").str.strip()
    return parsear_marca_de_tiempo(texto, dayfirst=dayfirst, grupos=df["punto"], nombre="Fecha u Hora")


def _exigir_hora_si_solo_hay_fecha(df: pd.DataFrame, tiempo: ResultadoTiempo) -> None:
    """Con solo fecha, varias lecturas por punto y día delatan una columna de hora que no se encontró."""
    if not tiempo.solo_fecha:
        return
    repetidas = int(df.duplicated(["punto", "ts"]).sum())
    if repetidas > FRACCION_SOLO_FECHA_REPETIDA * len(df):
        raise ErrorEsquema(
            f"ERROR: la marca de tiempo solo trae la fecha y {repetidas} lecturas repiten punto y día.\n"
            "WHY: sin la hora se fundirían en una sola lectura por día y se perdería casi toda la información.\n"
            "FIX: usar una columna con fecha y hora, o dar la columna de la hora con mapeo={'hora': ...}."
        )


def _advertencias(
    esquema: EsquemaResuelto,
    tiempo: ResultadoTiempo,
    df: pd.DataFrame,
    avisos_de_identificacion: list[str],
    avisos_de_referencias: list[str],
    avisos_de_unidades: list[str],
) -> tuple[str, ...]:
    """Todo lo que se decidió o no se pudo verificar, en el orden en que ocurre en la carga."""
    avisos = [*esquema.avisos, *tiempo.avisos]
    if tiempo.solo_fecha:
        avisos.append("La marca de tiempo solo trae la fecha: las lecturas quedan a medianoche (una por día y punto).")
    avisos += [*avisos_de_identificacion, *avisos_de_referencias]
    if not df["kwh_adelante"].notna().any():
        avisos.append(
            "El archivo no trae contador de energía activa: no se pueden detectar los ceros falsos (un cero de "
            "potencia se toma como consumo nulo) ni calcular la energía por incrementos."
        )
    return (*avisos, *avisos_de_unidades, *_avisos_de_cadencia(df))


def _numerico(serie: pd.Series, nombre: str) -> tuple[pd.Series, int]:
    numero = pd.to_numeric(serie, errors="coerce")
    ilegibles = int((serie.notna() & numero.isna()).sum())
    if ilegibles > FRACCION_ILEGIBLE_MAXIMA * len(serie):
        raise ErrorEsquema(
            f"ERROR: {ilegibles} de {len(serie)} valores de '{nombre}' no son números.\n"
            "WHY: convertirlos en faltantes produciría totales de energía falsos (por ejemplo, 0 kWh).\n"
            "FIX: revisar el archivo; el separador decimal debe ser el punto (¿vienen con coma?). Al leerlo con "
            "cargar_csv el decimal con coma se detecta solo."
        )
    return numero, ilegibles


def _convertir_a_numeros(df: pd.DataFrame, nombres: Mapping[str, str]) -> tuple[pd.DataFrame, int]:
    """Pasa a número todas las columnas de medición (aún en las unidades crudas del aparato)."""
    numeros, ilegibles = {}, 0
    for canonico in (*INSTANTANEAS_CRUDAS, *CONTADORES):
        numeros[canonico], malos = _numerico(df[canonico], nombres.get(canonico, ENCABEZADOS[canonico]))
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


def _resolver_unidades(
    df: pd.DataFrame, declaradas: UnidadesDeclaradas
) -> tuple[dict[str, UnidadesInferidas], list[str]]:
    """Unidades de cada tipo de aparato: manda la física; lo declarado en el encabezado y el nombre respaldan."""
    resueltas: dict[str, UnidadesInferidas] = {}
    avisos: list[str] = []
    for dispositivo, grupo in df.groupby("dispositivo"):
        nombre = str(dispositivo)
        por_nombre = _regla_o_ninguna(nombre)
        resuelta, avisos_del_aparato = _resolver_un_aparato(
            nombre, grupo, regla_efectiva(por_nombre, declaradas), por_nombre, declaradas
        )
        resueltas[nombre] = resuelta
        avisos.extend(avisos_del_aparato)
    return resueltas, avisos


def _resolver_un_aparato(
    nombre: str,
    grupo: pd.DataFrame,
    regla: ReglaUnidad | None,
    por_nombre: ReglaUnidad | None,
    declaradas: UnidadesDeclaradas,
) -> tuple[UnidadesInferidas, list[str]]:
    try:
        inferidas = inferir_unidades(grupo)
    except UnidadesNoDeterminables as error:
        return _unidades_de_respaldo(nombre, grupo, regla, por_nombre, declaradas, error)
    final, avisos = _reconciliar_con_regla(nombre, inferidas, regla)
    hay_contador_reactivo = any(grupo[c].notna().sum() > MIN_FILAS_CONTADOR_REACTIVO for c in CONTADORES[2:])
    final, avisos_de_contadores = reconciliar_contadores(nombre, final, declaradas, hay_contador_reactivo)
    return final, [*avisos, *avisos_de_contadores]


def _unidades_de_respaldo(
    nombre: str,
    grupo: pd.DataFrame,
    regla: ReglaUnidad | None,
    por_nombre: ReglaUnidad | None,
    declaradas: UnidadesDeclaradas,
    error: UnidadesNoDeterminables,
) -> tuple[UnidadesInferidas, list[str]]:
    """La física no pudo decidir: se usa lo declarado en el encabezado o, si no, la regla por nombre («baja»)."""
    sin_potencia = not bool(grupo["p_raw"].notna().any())
    if regla is None and not sin_potencia:
        raise DispositivoDesconocido(
            f"ERROR: no se conocen las unidades del dispositivo {nombre!r} y no se pudieron inferir de los datos.\n"
            "WHY: la potencia viene en escalas distintas según el aparato; sin ellas se mezclarían MW con kW.\n"
            "FIX: declarar las unidades en el encabezado de las columnas (p. ej. «Potencia activa (kW)» y "
            "«Energía activa (kWh)»), agregar una regla en datos/esquema.py (REGLAS) o aportar más lecturas con carga "
            f"y las columnas de tensión y corriente. Detalle: {str(error).splitlines()[0]}"
        ) from error
    avisos = []
    if sin_potencia:
        avisos.append(
            f"{nombre!r} no trae potencia activa: la escala de sus contadores no se pudo verificar con los datos."
        )
    if regla is None:
        return _unidades_sin_potencia(declaradas), avisos
    inferidas = UnidadesInferidas(
        regla.p_a_kw,
        regla.q_a_kvar,
        regla.contador_a_kwh,
        "baja",
        {"fuente": f"{regla.origen.removeprefix('la ')} ({regla.familia})"},
        regla.contador_reactivo_a_kvarh,
    )
    avisos.append(
        f"Unidades de {nombre!r} tomadas de {regla.origen} ({regla.nota}); no se pudieron verificar con los datos."
    )
    if not regla.con_reactiva and grupo["q_raw"].notna().any():
        avisos.append(f"La reactiva de {nombre!r} no declara unidad en el encabezado: se asumió kvar.")
    discrepancia = aviso_si_discrepa_de_la_regla(nombre, por_nombre, regla)
    return inferidas, avisos + ([discrepancia] if discrepancia else [])


def _unidades_sin_potencia(declaradas: UnidadesDeclaradas) -> UnidadesInferidas:
    """Aparato sin potencia activa ni regla: la potencia no importa y los contadores valen lo declarado (o kWh)."""
    return UnidadesInferidas(
        1.0,
        declaradas.q_a_kvar or 1.0,
        declaradas.contador_a_kwh or 1.0,
        "baja",
        {"fuente": FUENTE if declaradas.contador_a_kwh else "se asume kWh (sin potencia ni unidad declarada)"},
        declaradas.contador_reactivo_a_kvarh or 1.0,
    )


def _regla_de_reactiva_creible(inferidas: UnidadesInferidas, regla: ReglaUnidad) -> tuple[bool, str]:
    """La regla solo vale para la reactiva si los datos no la refutan ya ni la vuelven inverosímil.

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
    """Decide qué escala usar cuando hay inferencia y, quizá, una regla (por nombre o declarada); devuelve los avisos.

    La potencia activa se verifica siempre con V·I. La reactiva solo si `q_decision` es «fisica»: si la física
    no la distingue de una reactiva despreciable y hay una regla con reactiva, se usa únicamente si es creíble
    (`_regla_de_reactiva_creible`); si no, se conserva lo inferido y se avisa.
    """
    avisos: list[str] = []
    final = inferidas
    reactiva_avisada = False
    con_reactiva = regla is not None and regla.con_reactiva
    if regla is not None and con_reactiva and inferidas.q_decision != "fisica":
        reactiva_avisada = True
        creible, motivo = _regla_de_reactiva_creible(inferidas, regla)
        if creible:
            final = _con_reactiva_de_regla(inferidas, regla)
            avisos.append(
                f"La escala de la reactiva de {nombre!r} no se pudo verificar con los datos ({inferidas.q_decision}); "
                f"se usó {regla.origen} ({regla.nota})."
            )
        else:
            avisos.append(
                f"La escala de la reactiva de {nombre!r} no se pudo verificar con los datos ({inferidas.q_decision}) "
                f"y {regla.origen} no es creíble ({motivo}); se conservó la inferida (x{inferidas.q_a_kvar:g} "
                "a kvar): confirmar las unidades."
            )
    elif regla is not None and con_reactiva and regla.q_a_kvar != inferidas.q_a_kvar:
        avisos.append(
            f"La reactiva de {nombre!r} difiere de {regla.origen} ({regla.nota}): los datos indican "
            f"x{inferidas.q_a_kvar:g} a kvar; se usó lo inferido."
        )
    if regla is not None and regla.p_a_kw != inferidas.p_a_kw:
        avisos.append(
            f"La potencia de {nombre!r} difiere de {regla.origen} ({regla.nota}): los datos indican "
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


def _con_reactiva_de_regla(inferidas: UnidadesInferidas, regla: ReglaUnidad) -> UnidadesInferidas:
    """La reactiva de la regla, dejando constancia de si salió del nombre del aparato o del encabezado."""
    con_regla = con_reactiva_de_regla(inferidas, regla.q_a_kvar)
    if regla.origen == ORIGEN_POR_NOMBRE:
        return con_regla
    return replace(con_regla, evidencia=con_regla.evidencia | {"fuente_reactiva": FUENTE})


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
