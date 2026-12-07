"""Almacén de un local en una base DuckDB: lecturas ya limpias, informes de carga y los ajustes del local.

El CSV es solo una forma de ingresar lecturas: se limpian una vez, se guardan y se pueden seguir agregando cargas
(una lectura repetida del mismo medidor y minuto reemplaza a la anterior, así que volver a cargar no duplica). El
agente lee siempre de la base. La base contiene datos del local: nunca va al repositorio.
"""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from agente_energia.datos.carga import ReporteCarga
from agente_energia.datos.unidades import UnidadesInferidas
from agente_energia.errores import ErrorDatos

COLUMNAS_DE_TEXTO = ("tablero", "punto", "dispositivo")
CONTEOS = ("filas_leidas", "duplicados_eliminados", "ceros_falsos", "valores_ilegibles", "valores_implausibles")
ESQUEMA = (
    "CREATE TABLE IF NOT EXISTS cargas (origen VARCHAR, reporte VARCHAR)",
    "CREATE TABLE IF NOT EXISTS ajustes (clave VARCHAR PRIMARY KEY, nombre VARCHAR, valor BLOB)",
)


@dataclass(frozen=True)
class Guardado:
    df: pd.DataFrame
    reporte: ReporteCarga
    configuracion: dict
    plano: tuple[str, bytes] | None  # (nombre del archivo, contenido)
    cargas: int


def _duckdb():
    try:
        import duckdb
    except ImportError as error:
        raise ErrorDatos(
            "ERROR: falta la biblioteca duckdb para usar la base de datos.\n"
            "WHY: es una dependencia opcional del proyecto.\n"
            'FIX: instalar con pip install "agente-energia[bd]" (o pip install duckdb).'
        ) from error
    return duckdb


@contextmanager
def _conexion(ruta: Path, solo_lectura: bool) -> Iterator:
    duckdb = _duckdb()
    if solo_lectura and not ruta.is_file():
        raise ErrorDatos(
            f"ERROR: no existe la base de datos {ruta}.\n"
            "WHY: sin lecturas guardadas no hay nada que analizar.\n"
            "FIX: crearla con python -m agente_energia.base_local ingerir --bd RUTA --csv ARCHIVO."
        )
    try:
        # sin acceso externo: una base que armó otro no puede leer archivos ni direcciones a través de una vista
        conexion = duckdb.connect(str(ruta), read_only=solo_lectura, config={"enable_external_access": False})
    except duckdb.Error as error:
        raise ErrorDatos(
            f"ERROR: no se pudo abrir la base de datos {ruta.name!r} ({type(error).__name__}).\n"
            "WHY: no es una base DuckDB, está dañada o la tiene abierta otro programa.\n"
            "FIX: cerrar quien la use, o volver a crearla ingresando los datos de nuevo."
        ) from None
    try:
        yield conexion
    finally:
        conexion.close()


# --- informe de carga <-> JSON ----------------------------------------------------------------------------------


def _reporte_a_json(reporte: ReporteCarga) -> str:
    datos = asdict(reporte)
    datos["desde"], datos["hasta"] = reporte.desde.isoformat(), reporte.hasta.isoformat()
    return json.dumps(datos, ensure_ascii=False, default=float)


def _reporte_de_json(texto: str) -> ReporteCarga:
    datos = json.loads(texto)
    datos["desde"], datos["hasta"] = pd.Timestamp(datos["desde"]), pd.Timestamp(datos["hasta"])
    for clave in ("puntos", "advertencias", "columnas_ignoradas"):
        datos[clave] = tuple(datos[clave])
    datos["unidades"] = {nombre: UnidadesInferidas(**u) for nombre, u in datos["unidades"].items()}
    return ReporteCarga(**datos)


def _combinar(reportes: list[ReporteCarga], df: pd.DataFrame) -> ReporteCarga:
    """Un solo informe para todo lo guardado. Una carga repetida (mismo tramo y filas) no suma dos veces."""
    distintos = list({(r.desde, r.hasta, r.filas_leidas): r for r in reportes}.values())
    ultimo = reportes[-1]
    unidades: dict = {}
    for reporte in reportes:
        unidades.update(reporte.unidades)
    datos = asdict(ultimo)
    datos.update({clave: sum(getattr(r, clave) for r in distintos) for clave in CONTEOS})
    datos.update(
        filas_utiles=len(df),
        desde=df["ts"].min(),
        hasta=df["ts"].max(),
        puntos=tuple(sorted(df["punto"].unique())),
        unidades=unidades,
        advertencias=tuple(dict.fromkeys(a for r in reportes for a in r.advertencias)),
    )
    return ReporteCarga(**datos)


# --- escritura y lectura ----------------------------------------------------------------------------------------


def _preparar_tabla(conexion, df: pd.DataFrame) -> None:
    conexion.execute("CREATE TABLE IF NOT EXISTS lecturas AS SELECT * FROM nuevas LIMIT 0")
    existentes = {fila[0] for fila in conexion.execute("DESCRIBE lecturas").fetchall()}
    for columna in df.columns:
        if columna not in existentes:
            tipo = "VARCHAR" if columna in COLUMNAS_DE_TEXTO else "DOUBLE"
            conexion.execute(f'ALTER TABLE lecturas ADD COLUMN "{columna.replace(chr(34), "")}" {tipo}')


def guardar(
    ruta: str | Path,
    df: pd.DataFrame,
    reporte: ReporteCarga,
    origen: str,
    configuracion: dict | None = None,
    plano: tuple[str, bytes] | None = None,
) -> None:
    """Agrega (o reemplaza) las lecturas de `df` y, si se dan, la configuración y el plano del local."""
    # una columna que llegó entera en una carga haría redondear los decimales de las siguientes
    df = df.astype(dict.fromkeys(df.select_dtypes("integer").columns, "float64"))
    with _conexion(Path(ruta), solo_lectura=False) as conexion:
        conexion.register("nuevas", df)
        conexion.execute("BEGIN TRANSACTION")
        try:
            for sentencia in ESQUEMA:
                conexion.execute(sentencia)
            _preparar_tabla(conexion, df)
            conexion.execute(
                "DELETE FROM lecturas USING nuevas WHERE lecturas.punto = nuevas.punto AND lecturas.ts = nuevas.ts"
            )
            conexion.execute("INSERT INTO lecturas BY NAME SELECT * FROM nuevas")
            conexion.execute("INSERT INTO cargas VALUES (?, ?)", [origen, _reporte_a_json(reporte)])
            if configuracion is not None:
                contenido = json.dumps(configuracion, ensure_ascii=False).encode("utf-8")
                conexion.execute("INSERT OR REPLACE INTO ajustes VALUES ('configuracion', '', ?)", [contenido])
            if plano is not None:
                conexion.execute("INSERT OR REPLACE INTO ajustes VALUES ('plano', ?, ?)", list(plano))
            conexion.execute("COMMIT")
        except BaseException:
            conexion.execute("ROLLBACK")
            raise


def _leer_lecturas(conexion) -> pd.DataFrame:
    """Las lecturas ordenadas por medidor y hora, con los textos compartidos entre filas.

    DuckDB crearía un objeto de texto por fila (millones para un puñado de nombres): se le pide un código por fila y
    los nombres se reparten después, que gasta mucha menos memoria.
    """
    columnas = [fila[0] for fila in conexion.execute("DESCRIBE lecturas").fetchall()]
    de_texto = [c for c in COLUMNAS_DE_TEXTO if c in columnas]
    seleccion = ", ".join(
        f'CAST(dense_rank() OVER (ORDER BY "{c}") - 1 AS INTEGER) AS "{c}"' if c in de_texto else f'"{c}"'
        for c in (nombre.replace('"', "") for nombre in columnas)
    )
    df = conexion.execute(f"SELECT {seleccion} FROM lecturas ORDER BY punto, ts").df()
    for columna in de_texto:
        valores = conexion.execute(f'SELECT DISTINCT "{columna}" FROM lecturas ORDER BY "{columna}"').fetchall()
        nombres = np.array([fila[0] for fila in valores], dtype=object)
        df[columna] = nombres[df[columna].to_numpy()]
    return df


def leer(ruta: str | Path) -> Guardado:
    ruta = Path(ruta)
    with _conexion(ruta, solo_lectura=True) as conexion:
        try:
            df = _leer_lecturas(conexion)
            reportes = [_reporte_de_json(f[0]) for f in conexion.execute("SELECT reporte FROM cargas").fetchall()]
            ajustes = {f[0]: (f[1], f[2]) for f in conexion.execute("SELECT * FROM ajustes").fetchall()}
        except _duckdb().Error as error:
            raise ErrorDatos(
                f"ERROR: la base {ruta.name!r} no tiene las tablas de este proyecto ({type(error).__name__}).\n"
                "WHY: no se puede saber qué lecturas guarda.\n"
                "FIX: crearla con python -m agente_energia.base_local ingerir."
            ) from None
    if df.empty or not reportes:
        raise ErrorDatos(
            f"ERROR: la base {ruta.name!r} no tiene lecturas.\n"
            "WHY: no hay nada que analizar.\n"
            "FIX: ingresar un CSV con python -m agente_energia.base_local ingerir."
        )
    df = df.assign(ts=df["ts"].astype("datetime64[ns]"))
    configuracion = json.loads(ajustes["configuracion"][1]) if "configuracion" in ajustes else {}
    plano = (ajustes["plano"][0], bytes(ajustes["plano"][1])) if "plano" in ajustes else None
    return Guardado(df, _combinar(reportes, df), configuracion, plano, len(reportes))
