"""Marca de tiempo de CSV de otros locales: formatos ISO y de calendario, segundos, zona y fechas ambiguas.

Formatos aceptados (todas las filas de la columna deben compartir uno): `AAAA-MM-DD HH:MM[:SS]` (también con `T`,
con `/` o `.` y con fracción de segundo), `dd/mm/aaaa HH:MM[:SS]` y `mm/dd/aaaa HH:MM[:SS]` (también con `-` o `.`),
con o sin zona horaria. El año de dos dígitos, los meses en letras y las horas con AM/PM no se aceptan: dar error es
mejor que leer un año o un mes equivocado.

Decisiones que se documentan aquí:

- **Segundos:** se TRUNCAN al minuto (00:05:59 -> 00:05), igual que la marca `HH:MM` del archivo de ejemplo, donde el
  minuto es aquel en que cae la lectura. Las lecturas que caen en el mismo minuto las une después el cargador como
  duplicados (promedio de lo instantáneo, máximo del contador), así que no se pierde esa unión.
- **Zona horaria:** se conserva la hora escrita y se descarta la zona (la hora punta se cobra por el reloj local). Si
  las marcas vienen en UTC (`Z`), las horas saldrían corridas: el aviso lo dice.
- **Fechas ambiguas** (día y mes ≤ 12 en TODAS las filas, de modo que `dd/mm` y `mm/dd` parsean sin error): se decide
  con los propios datos. Se leen los dos órdenes y gana el que deja la serie de cada punto ordenada (sin retrocesos)
  o claramente menos irregular (su mayor salto, medido en pasos medianos, al menos 3 veces menor): leer al revés una
  serie continua de unos días mete un salto de semanas entre un día y el siguiente. Si los datos no deciden (un solo
  día, o lecturas espaciadas como una por mes que se ven regulares de las dos maneras), se falla pidiendo el
  parámetro `dayfirst`; nunca se adivina en silencio.
"""

import re
from collections import Counter
from dataclasses import dataclass

import numpy as np
import pandas as pd

from agente_energia.datos.esquema import ErrorEsquema

FORMATO_EJEMPLO = "%Y-%m-%d %H:%M"
DESCRIPCION_EJEMPLO = "aaaa-mm-dd HH:MM"
TAMANO_MUESTRA = 1000
RETROCESO_TOLERADO = 0.001  # fracción de pasos hacia atrás que aún cuenta como «serie ordenada»
RETROCESO_CLARO = 0.01  # fracción de pasos hacia atrás que ya cuenta como «serie desordenada»
RAZON_IRREGULARIDAD = 3.0  # un orden gana si deja la serie al menos 3 veces menos irregular que el otro
FORMATOS_VALIDOS = (
    "AAAA-MM-DD HH:MM[:SS], AAAA-MM-DDTHH:MM:SS (con o sin zona), dd/mm/aaaa HH:MM[:SS] o mm/dd/aaaa HH:MM[:SS]"
)
_ESTRUCTURA = re.compile(
    r"(?P<a>\d{1,4})(?P<sep>[-/.])(?P<b>\d{1,2})(?P=sep)(?P<c>\d{1,4})"
    r"(?:(?P<sepT>[ Tt])(?P<hora>\d{1,2}:\d{2})(?::(?P<seg>\d{2})(?P<frac>[.,]\d+)?)?"
    r"(?:\s*(?P<zona>Z|z|[+-]\d{2}(?::?\d{2})?))?)?"
)
_SEPARADOR_T = r"(?<=\d)[Tt](?=\d)"
_FRACCION_Y_ZONA = r"(?<=:\d\d)(?:[.,]\d+)?\s*(?:Z|z|[+-]\d{2}(?::?\d{2})?)?$"
_ZONAS_UTC = {"Z", "z", "+00", "+00:00", "+0000", "-00", "-00:00", "-0000"}
_PIEZAS_LEGIBLES = {"%Y": "aaaa", "%m": "mm", "%d": "dd", "%H": "HH", "%M": "MM", "%S": "SS"}


@dataclass(frozen=True)
class ResultadoTiempo:
    ts: pd.Series  # datetime64, sin zona y truncado al minuto
    descripcion: str  # formato en que se leyó, p. ej. «dd/mm/aaaa HH:MM:SS»
    avisos: tuple[str, ...] = ()
    solo_fecha: bool = False  # las marcas no traían hora (quedan a medianoche)


@dataclass(frozen=True)
class _Firma:
    """La forma de una marca de texto: lo que hay que saber para elegir el formato de lectura."""

    orden: str  # «ymd» (año primero) o «dmy» (año al final; día y mes por decidir)
    separador: str
    con_hora: bool
    con_segundos: bool
    con_t: bool
    con_fraccion: bool
    con_zona: bool


def _firma_de(valor: str) -> tuple[_Firma, str | None] | None:
    """(firma, zona escrita) de una marca de texto, o None si no tiene una forma aceptada."""
    coincidencia = _ESTRUCTURA.fullmatch(valor)
    if coincidencia is None:
        return None
    anio_primero = len(coincidencia["a"]) == 4 and len(coincidencia["c"]) <= 2
    anio_al_final = len(coincidencia["c"]) == 4 and len(coincidencia["a"]) <= 2
    if not (anio_primero or anio_al_final):
        return None
    firma = _Firma(
        "ymd" if anio_primero else "dmy",
        coincidencia["sep"],
        coincidencia["hora"] is not None,
        coincidencia["seg"] is not None,
        (coincidencia["sepT"] or " ") in "Tt",
        coincidencia["frac"] is not None,
        coincidencia["zona"] is not None,
    )
    return firma, coincidencia["zona"]


def _muestra(texto: pd.Series) -> list[str]:
    presentes = texto.dropna()
    paso = max(1, len(presentes) // TAMANO_MUESTRA)
    return [str(v) for v in pd.concat([presentes.head(TAMANO_MUESTRA // 5), presentes.iloc[::paso]])]


def _firma_mayoritaria(texto: pd.Series) -> tuple[_Firma | None, set[str]]:
    firmas: Counter = Counter()
    zonas: set[str] = set()
    for valor in _muestra(texto):
        analizada = _firma_de(valor)
        if analizada is not None:
            firmas[analizada[0]] += 1
            if analizada[1]:
                zonas.add(analizada[1])
    return (firmas.most_common(1)[0][0] if firmas else None), zonas


def _limpiar(texto: pd.Series, firma: _Firma) -> pd.Series:
    """Deja el texto con un solo formato: sin `T`, sin fracción de segundo y sin zona."""
    limpio = texto
    if firma.con_t:
        limpio = limpio.str.replace(_SEPARADOR_T, " ", regex=True)
    if firma.con_zona or firma.con_fraccion:
        limpio = limpio.str.replace(_FRACCION_Y_ZONA, "", regex=True)
    return limpio


def _formatos(firma: _Firma, dayfirst: bool | None) -> list[str]:
    s = firma.separador
    if firma.orden == "ymd":
        fechas = [f"%Y{s}%m{s}%d"]
    else:
        fechas = [f"%d{s}%m{s}%Y", f"%m{s}%d{s}%Y"]
        if dayfirst is not None:
            fechas = fechas[:1] if dayfirst else fechas[1:]
    hora = (" %H:%M" + (":%S" if firma.con_segundos else "")) if firma.con_hora else ""
    return [fecha + hora for fecha in fechas]


def _legible(formato: str) -> str:
    for pieza, texto in _PIEZAS_LEGIBLES.items():
        formato = formato.replace(pieza, texto)
    return formato


def _error_invalidas(texto: pd.Series, ts: pd.Series, nombre: str) -> ErrorEsquema:
    invalidas = int(ts.isna().sum())
    ejemplos = texto[ts.isna()].dropna().head(3).tolist()
    plural = "filas" if invalidas > 1 else "fila"
    return ErrorEsquema(
        f"ERROR: {invalidas} {plural} con {nombre} inválida (ejemplos: {ejemplos or 'vacías'}).\n"
        "WHY: sin marca de tiempo no se pueden ordenar ni agrupar las lecturas, y un formato distinto o mezclado "
        "(p. ej. 01/04/2026 junto a 2026-04-01) podría leerse con el mes y el día invertidos.\n"
        f"FIX: todas las filas deben usar el mismo formato ({FORMATOS_VALIDOS}) y estar completas; "
        "el año va con cuatro dígitos y los meses en números. Una columna con solo la hora no basta: falta la fecha."
    )


def _error_ambiguo(texto: pd.Series) -> ErrorEsquema:
    ejemplo = str(texto.dropna().iloc[0])
    return ErrorEsquema(
        f"ERROR: las fechas son ambiguas: todas se pueden leer como dd/mm/aaaa y como mm/dd/aaaa y los datos "
        f"no permiten decidir (ejemplo: {ejemplo!r}).\n"
        "WHY: leerlas al revés cambiaría el mes y el día de todas las lecturas "
        "(energía por mes, hora punta, feriados).\n"
        "FIX: indicar el orden con el parámetro dayfirst: True para dd/mm/aaaa y False para mm/dd/aaaa."
    )


def _estadistica(ts: pd.Series, claves: np.ndarray | None) -> tuple[float, float]:
    """(fracción de pasos hacia atrás, irregularidad), con los pasos dentro de cada grupo y en el orden del archivo.

    La irregularidad es el mayor paso hacia adelante dividido entre el paso mediano: una serie continua da un valor
    chico (los huecos son pocos) y la misma serie con día y mes cambiados da un salto de semanas entre un día y el
    siguiente, miles de veces el paso mediano.
    """
    grupo = claves if claves is not None else np.zeros(len(ts), dtype=int)
    pasos = ts.groupby(grupo, sort=False).diff().dt.total_seconds().dropna()
    retroceso = float((pasos < 0).mean()) if len(pasos) else 0.0
    adelante = pasos[pasos > 0]
    return retroceso, float(adelante.max() / adelante.median()) if len(adelante) else 1.0


def _mejor_orden(a: tuple[float, float], b: tuple[float, float]) -> int | None:
    """0 si gana el primer orden, 1 si gana el segundo, None si los datos no deciden."""
    if a[0] <= RETROCESO_TOLERADO and b[0] >= RETROCESO_CLARO:
        return 0
    if b[0] <= RETROCESO_TOLERADO and a[0] >= RETROCESO_CLARO:
        return 1
    if max(a[1], b[1]) >= RAZON_IRREGULARIDAD * min(a[1], b[1]):
        return 0 if a[1] < b[1] else 1
    return None


def _elegir_formato(
    candidatos: list[tuple[str, pd.Series]], texto: pd.Series, claves: np.ndarray | None, nombre: str
) -> tuple[str, pd.Series, bool]:
    """(formato, marcas, se_decidio_con_los_datos)."""
    validos = [(formato, ts) for formato, ts in candidatos if ts.notna().all()]
    if not validos:
        peor = min(candidatos, key=lambda c: int(c[1].isna().sum()))
        raise _error_invalidas(texto, peor[1], nombre)
    if len(validos) == 1:
        return (*validos[0], False)
    decision = _mejor_orden(*(_estadistica(ts, claves) for _, ts in validos))
    if decision is None:
        raise _error_ambiguo(texto)
    return (*validos[decision], True)


def _aviso_ambiguo(formato: str) -> str:
    dia_primero = formato.startswith("%d")
    return (
        f"Las fechas eran ambiguas (día y mes ≤ 12): se leyeron como {'dd/mm/aaaa' if dia_primero else 'mm/dd/aaaa'} "
        "porque con ese orden las lecturas forman una serie creciente sin saltos absurdos. "
        f"Si no es lo correcto, pasar dayfirst={not dia_primero}."
    )


def _aviso_zona(zonas: set[str]) -> str:
    if zonas & _ZONAS_UTC:
        detalle = "vienen en UTC: las horas (y la hora punta) saldrían corridas respecto de la hora local"
    else:
        detalle = "se conservó la hora local tal como está escrita"
    return f"Las marcas de tiempo traen zona horaria ({', '.join(sorted(zonas))}); se descartó la zona y {detalle}."


def _aviso_segundos(truncadas: int) -> str:
    return (
        f"Las marcas de tiempo traen segundos: se truncaron al minuto ({truncadas} marcas cambiaron); las "
        "lecturas que caen en el mismo minuto se unen como duplicados."
    )


def _truncar(ts: pd.Series) -> tuple[pd.Series, int]:
    """Las marcas al minuto y cuántas cambiaron al quitarles los segundos."""
    truncado = ts.dt.floor("min")
    return truncado, int((ts != truncado).sum())


def _desde_datetime(serie: pd.Series, nombre: str) -> ResultadoTiempo:
    ts = serie.dt.tz_localize(None) if getattr(serie.dt, "tz", None) is not None else serie
    if ts.isna().any():
        raise _error_invalidas(serie, ts, nombre)
    truncado, truncadas = _truncar(ts)
    avisos = (_aviso_segundos(truncadas),) if truncadas else ()
    return ResultadoTiempo(truncado, "fecha y hora (datetime)", avisos)


def _parsear_flexible(
    texto: pd.Series, dayfirst: bool | None, claves: np.ndarray | None, nombre: str
) -> ResultadoTiempo:
    firma, zonas = _firma_mayoritaria(texto)
    if firma is None:
        raise _error_invalidas(texto, pd.Series(pd.NaT, index=texto.index), nombre)
    limpio = _limpiar(texto, firma)
    candidatos = [(f, pd.to_datetime(limpio, format=f, errors="coerce")) for f in _formatos(firma, dayfirst)]
    formato, ts, decidido = _elegir_formato(candidatos, texto, claves, nombre)
    truncado, truncadas = _truncar(ts)
    avisos = [
        *([_aviso_ambiguo(formato)] if decidido else []),
        *([_aviso_zona(zonas)] if zonas else []),
        *([_aviso_segundos(truncadas)] if truncadas else []),
    ]
    return ResultadoTiempo(truncado, _legible(formato), tuple(avisos), solo_fecha=not firma.con_hora)


def parsear_marca_de_tiempo(
    texto: pd.Series, *, dayfirst: bool | None = None, grupos: pd.Series | None = None, nombre: str = "Fecha u Hora"
) -> ResultadoTiempo:
    """Convierte una columna de marcas de tiempo (texto o datetime) en `datetime64` al minuto, sin zona.

    `dayfirst` fija el orden de las fechas ambiguas (True: dd/mm/aaaa, False: mm/dd/aaaa); sin él se decide con
    los datos o se falla. `grupos` (p. ej. el punto de medición de cada fila) afina esa decisión: el orden correcto
    deja ordenada la serie de CADA punto. No modifica la entrada.
    """
    if pd.api.types.is_datetime64_any_dtype(texto):
        return _desde_datetime(texto, nombre)
    texto = texto.astype("string").str.strip()
    ts = pd.to_datetime(texto, format=FORMATO_EJEMPLO, errors="coerce")
    if ts.notna().all():  # el formato del archivo de ejemplo: camino rápido y sin avisos
        return ResultadoTiempo(ts, DESCRIPCION_EJEMPLO)
    claves = grupos.to_numpy() if grupos is not None and len(grupos) == len(texto) else None
    return _parsear_flexible(texto, dayfirst, claves, nombre)
