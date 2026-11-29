"""Lectura del archivo CSV: detecta separador, decimal con coma y codificación sin romper el caso del local de ejemplo.

El CSV del local de ejemplo es UTF-8, separado por comas y con punto decimal; el de otro local puede venir de Excel en
español (punto y coma, decimal con coma, a veces con miles: `1.234,56`) y en cp1252 o latin-1. Todo se decide con una
muestra del principio del archivo (no se lee entero dos veces) y se informa en `FormatoArchivo`; los parámetros
`separador`, `decimal` y `codificacion` fuerzan lo detectado cuando la muestra engaña.

Lo que no se puede leer se rechaza con un error accionable: archivo vacío, binario (o un Excel renombrado), una sola
columna o filas con distinto número de columnas.
"""

import codecs
import csv
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from agente_energia.datos.esquema import ErrorEsquema

TAMANO_MUESTRA = 256 * 1024
MAX_LINEAS_MUESTRA = 200
SEPARADORES = (",", ";", "\t", "|")
CONSISTENCIA_MINIMA = 0.8  # fracción de líneas de la muestra con el mismo número de campos
FRACCION_CONTROLES_BINARIO = 0.02
CODIFICACIONES_DE_RESPALDO = ("cp1252", "latin-1")
CODIFICACION_ESTANDAR = "utf-8-sig"  # UTF-8 con o sin BOM
_BOM_UTF16 = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
_COMA_DECIMAL = re.compile(r"[+-]?\d+(?:\.\d{3})*,\d+")
_PUNTO_DECIMAL = re.compile(r"[+-]?\d+(?:,\d{3})*\.\d+")
_MILES_CON_PUNTO = re.compile(r"[+-]?\d{1,3}(?:\.\d{3})+,\d+")
_MILES_CON_COMA = re.compile(r"[+-]?\d{1,3}(?:,\d{3})+\.\d+")


@dataclass(frozen=True)
class FormatoArchivo:
    codificacion: str  # la que se usó para leer: «utf-8-sig» (UTF-8 con o sin BOM), «utf-16», «cp1252», «latin-1»
    separador: str
    decimal: str
    miles: str | None = None  # separador de miles detectado («.» o «,»)

    @property
    def es_estandar(self) -> bool:
        """El formato del local de ejemplo: UTF-8, comas, punto decimal y sin miles."""
        return (self.codificacion, self.separador, self.decimal, self.miles) == (CODIFICACION_ESTANDAR, ",", ".", None)

    def describir(self) -> str:
        miles = f", miles {self.miles!r}" if self.miles else ""
        return f"codificación {self.codificacion}, separador {self.separador!r}, decimal {self.decimal!r}{miles}"


def _error_lectura(que: str, por_que: str, arreglo: str) -> ErrorEsquema:
    return ErrorEsquema(f"ERROR: {que}\nWHY: {por_que}\nFIX: {arreglo}")


def _error_vacio(ruta: Path) -> ErrorEsquema:
    return _error_lectura(
        f"el archivo {ruta.name} está vacío (no tiene ni encabezado ni filas).",
        "no hay nada que analizar.",
        "verificar que sea el CSV completo y no un archivo recién creado o truncado.",
    )


def _es_utf16_o_utf32(codificacion: str | None) -> bool:
    return codificacion is not None and codificacion.lower().replace("_", "-").startswith(("utf-16", "utf-32", "utf16"))


def _exigir_texto(muestra: bytes, ruta: Path, esperado_con_nulos: bool) -> None:
    """Falla con un error claro si la muestra está vacía o no es texto (binario, Excel o zip renombrado).

    `esperado_con_nulos`: el usuario fijó una codificación de 16 o 32 bits, donde los bytes nulos son normales.
    """
    if not muestra.strip(codecs.BOM_UTF8 + b" \t\r\n"):
        raise _error_vacio(ruta)
    if esperado_con_nulos or muestra.startswith(_BOM_UTF16):
        return
    if muestra.startswith(b"PK\x03\x04"):
        raise _error_lectura(
            f"{ruta.name} parece un archivo de Excel o un zip, no un CSV.",
            "un libro de Excel (.xlsx) no es texto y leerlo como CSV daría basura.",
            "abrirlo en Excel y guardarlo como «CSV (delimitado por comas)» o «CSV UTF-8».",
        )
    controles = len(muestra.translate(None, bytes(range(32, 256)) + b"\t\n\r\f"))
    if b"\x00" in muestra or controles > FRACCION_CONTROLES_BINARIO * len(muestra):
        raise _error_lectura(
            f"{ruta.name} es un archivo binario, no un CSV de texto (o está en UTF-16 sin marca de orden de bytes).",
            "no se puede interpretar como tabla.",
            "exportar los datos como CSV de texto (UTF-8) y volver a cargarlos; si es UTF-16 sin marca, indicarlo con "
            "codificacion='utf-16-le' (o 'utf-16-be').",
        )


def _detectar_codificacion(muestra: bytes) -> str:
    if muestra.startswith(codecs.BOM_UTF8):
        return CODIFICACION_ESTANDAR
    if muestra.startswith(_BOM_UTF16):
        return "utf-16"
    try:  # el decodificador incremental tolera que la muestra corte un carácter por la mitad
        codecs.getincrementaldecoder("utf-8")().decode(muestra, final=False)
        return CODIFICACION_ESTANDAR
    except UnicodeDecodeError:
        pass
    for codificacion in CODIFICACIONES_DE_RESPALDO[:-1]:
        try:
            muestra.decode(codificacion)
            return codificacion
        except UnicodeDecodeError:
            continue
    return CODIFICACIONES_DE_RESPALDO[-1]  # latin-1 decodifica cualquier byte


def _validar_codificacion(codificacion: str) -> str:
    try:
        codecs.lookup(codificacion)
    except LookupError as error:
        raise _error_lectura(
            f"la codificación {codificacion!r} no existe.",
            "sin ella no se puede decodificar el texto.",
            "usar 'utf-8', 'cp1252', 'latin-1' u otra codificación de Python.",
        ) from error
    return codificacion


def _lineas_de_muestra(muestra: bytes, codificacion: str, truncada: bool) -> list[str]:
    texto = codecs.getincrementaldecoder(codificacion)(errors="replace").decode(muestra, final=not truncada)
    lineas = texto.lstrip("﻿").splitlines()
    if truncada and len(lineas) > 1:
        lineas = lineas[:-1]  # la última puede estar cortada
    return [linea for linea in lineas if linea.strip()][:MAX_LINEAS_MUESTRA]


def _campos_por_linea(lineas: list[str], separador: str) -> list[int] | None:
    try:
        return [len(fila) for fila in csv.reader(lineas, delimiter=separador)]
    except csv.Error:
        return None


def _detectar_separador(lineas: list[str]) -> str | None:
    """El separador que da el mismo número de campos (al menos 2) en casi todas las líneas de la muestra."""
    mejor, mejor_puntaje = None, (0.0, 0)
    for separador in SEPARADORES:
        conteos = _campos_por_linea(lineas, separador)
        if not conteos:
            continue
        modal, repeticiones = Counter(conteos).most_common(1)[0]
        consistencia = repeticiones / len(conteos) * (1.0 if conteos[0] == modal else 0.5)
        if modal >= 2 and consistencia >= CONSISTENCIA_MINIMA and (consistencia, modal) > mejor_puntaje:
            mejor, mejor_puntaje = separador, (consistencia, modal)
    return mejor


def _detectar_decimal(lineas: list[str], separador: str) -> tuple[str, str | None]:
    """(decimal, miles): por evidencia en las celdas de la muestra (el encabezado no cuenta)."""
    celdas = [c.strip() for fila in csv.reader(lineas[1:], delimiter=separador) for c in fila]
    con_coma = sum(1 for c in celdas if _COMA_DECIMAL.fullmatch(c))
    con_punto = sum(1 for c in celdas if _PUNTO_DECIMAL.fullmatch(c))
    decimal = "," if con_coma > con_punto else "."
    if decimal == "," and any(_MILES_CON_PUNTO.fullmatch(c) for c in celdas):
        return decimal, "."
    if decimal == "." and any(_MILES_CON_COMA.fullmatch(c) for c in celdas):
        return decimal, ","
    return decimal, None


def _error_una_columna(lineas: list[str]) -> ErrorEsquema:
    return _error_lectura(
        f"el archivo tiene una sola columna (primera línea: {lineas[0][:60]!r}).",
        "ningún separador conocido (coma, punto y coma, tabulador o barra vertical) reparte las líneas en columnas "
        "de forma consistente, así que no hay tabla que leer.",
        "revisar que sea el CSV de consumo; si usa otro separador, indicarlo con el parámetro separador.",
    )


def _validar_opciones(separador: str | None, decimal: str | None) -> None:
    if separador is not None and len(separador) != 1:
        raise _error_lectura(
            f"el separador {separador!r} no es un solo carácter.",
            "el separador de columnas debe ser un carácter (coma, punto y coma, tabulador...).",
            "usar separador=',' , ';' , '\\t' o '|'.",
        )
    if decimal is not None and decimal not in (".", ","):
        raise _error_lectura(
            f"el decimal {decimal!r} no es '.' ni ','.",
            "solo se conocen esos dos separadores decimales.",
            "usar decimal='.' o decimal=','.",
        )


def _es_numero_con_miles(serie: pd.Series, decimal: str, miles: str) -> bool:
    """Todas las celdas con valor son números escritos con ese separador de miles y ese decimal."""
    presentes = serie.dropna().str.strip()
    if presentes.empty:
        return False
    d, m = re.escape(decimal), re.escape(miles)
    patron = rf"[+-]?\d{{1,3}}(?:{m}\d{{3}})*(?:{d}\d+)?|[+-]?\d+(?:{d}\d+)?"
    return bool(presentes.str.fullmatch(patron).all())


def _convertir_con_miles(crudo: pd.DataFrame, decimal: str, miles: str) -> pd.DataFrame:
    """Pasa a número solo las columnas que son números con miles; las demás (fechas con puntos) quedan como texto."""
    columnas = {}
    for nombre in crudo.columns:
        serie = crudo[nombre]
        if _es_numero_con_miles(serie, decimal, miles):
            limpio = serie.str.strip().str.replace(miles, "", regex=False).str.replace(decimal, ".", regex=False)
            columnas[nombre] = pd.to_numeric(limpio)
        else:
            columnas[nombre] = serie
    return pd.DataFrame(columnas)


def _leer_con_pandas(ruta: Path, formato: FormatoArchivo) -> pd.DataFrame:
    try:
        if formato.miles is None:
            return pd.read_csv(
                ruta, sep=formato.separador, decimal=formato.decimal, encoding=formato.codificacion, low_memory=False
            )
        crudo = pd.read_csv(ruta, sep=formato.separador, encoding=formato.codificacion, dtype=str, low_memory=False)
        return _convertir_con_miles(crudo, formato.decimal, formato.miles)
    except pd.errors.EmptyDataError as error:
        raise _error_vacio(ruta) from error
    except pd.errors.ParserError as error:
        raise _error_lectura(
            f"el archivo tiene filas con distinto número de columnas que el encabezado ({str(error)[:120]}).",
            "con ese separador y esas comillas las columnas no coinciden y los valores se correrían de lugar.",
            f"revisar el separador (se usó {formato.separador!r}) y las comillas; forzarlo con el parámetro separador.",
        ) from error


def _leer_con_respaldos(ruta: Path, formato: FormatoArchivo, forzada: bool) -> tuple[pd.DataFrame, FormatoArchivo]:
    """Lee con la codificación detectada; si pasada la muestra hay bytes ajenos a ella, prueba cp1252 y latin-1."""
    candidatas = [formato.codificacion] if forzada else [formato.codificacion, *CODIFICACIONES_DE_RESPALDO]
    for codificacion in dict.fromkeys(candidatas):
        intento = FormatoArchivo(codificacion, formato.separador, formato.decimal, formato.miles)
        try:
            return _leer_con_pandas(ruta, intento), intento
        except UnicodeDecodeError:
            continue
    raise _error_lectura(
        f"no se pudo decodificar el archivo con la codificación {formato.codificacion!r}.",
        "hay bytes que no pertenecen a esa codificación y los textos saldrían corruptos.",
        "indicar la codificación correcta con el parámetro codificacion (p. ej. 'cp1252' o 'latin-1').",
    )


def leer_csv(
    ruta: str | Path, *, separador: str | None = None, decimal: str | None = None, codificacion: str | None = None
) -> tuple[pd.DataFrame, FormatoArchivo]:
    """Lee un CSV detectando (o tomando de los parámetros) codificación, separador y decimal.

    Devuelve la tabla cruda y el `FormatoArchivo` usado. Con el formato del local de ejemplo equivale a
    `pd.read_csv(ruta, encoding="utf-8-sig", low_memory=False)`.
    """
    ruta = Path(ruta)
    if not ruta.is_file():
        raise FileNotFoundError(
            f"ERROR: no existe el archivo {ruta}.\nWHY: sin archivo no hay datos que leer.\n"
            "FIX: pasar la ruta completa de un CSV existente."
        )
    _validar_opciones(separador, decimal)
    with ruta.open("rb") as archivo:
        muestra = archivo.read(TAMANO_MUESTRA + 1)
    truncada, muestra = len(muestra) > TAMANO_MUESTRA, muestra[:TAMANO_MUESTRA]
    _exigir_texto(muestra, ruta, _es_utf16_o_utf32(codificacion))
    elegida = _validar_codificacion(codificacion) if codificacion else _detectar_codificacion(muestra)
    lineas = _lineas_de_muestra(muestra, elegida, truncada)
    if not lineas:  # p. ej. un archivo UTF-16 con solo la marca de orden de bytes
        raise _error_vacio(ruta)
    sep = separador or _detectar_separador(lineas)
    if sep is None:
        raise _error_una_columna(lineas)
    dec, miles = _detectar_decimal(lineas, sep)
    formato = FormatoArchivo(elegida, sep, decimal or dec, miles if (decimal or dec) == dec else None)
    tabla, formato = _leer_con_respaldos(ruta, formato, forzada=codificacion is not None)
    if tabla.shape[1] < 2:
        raise _error_una_columna(lineas)
    return tabla, formato
