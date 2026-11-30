"""Contrato del CSV de consumo: encabezados canónicos, unidades por familia de aparato y resolución de columnas.

Las reglas de unidad se INFIEREN de datos de un local real (proporciones entre potencia, tensión y
corriente, y cruce con la potencia instalada del unifilar). Falta que el cliente las confirme:
por eso viven aquí, en un único lugar fácil de cambiar.

`ENCABEZADOS` es el contrato del CSV del local de ejemplo, pero el CSV de OTRO local puede nombrar las mismas
magnitudes de otra manera: `resolver_columnas` reconoce los encabezados con sus variantes (ver `sinonimos.py`),
ignora e informa las columnas que no son del contrato, exige solo lo imprescindible (marca de tiempo, punto de
medición y potencia activa o contador de energía) y, si dos columnas compiten por el mismo campo o el archivo está
en formato ancho, falla con un error accionable en lugar de adivinar.
"""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, replace
from difflib import SequenceMatcher

import pandas as pd

from agente_energia.datos.sinonimos import (
    SINONIMOS,
    EncabezadoAnalizado,
    UnidadDeclarada,
    analizar_encabezado,
    familia_del_campo,
    palabras_del_encabezado,
)
from agente_energia.errores import ErrorDatos


class ErrorEsquema(ErrorDatos):
    """El archivo no tiene la forma esperada."""


class DispositivoDesconocido(ErrorDatos):
    """No hay regla de unidad para este tipo de aparato."""


# nombre canónico -> encabezado esperado en el CSV (en el orden del archivo real)
ENCABEZADOS = {
    "fecha": "Fecha",
    "hora": "Hora",
    "tablero": "Tablero",
    "punto": "Punto de Medicion",
    "dispositivo": "Dispositivo",
    "p_raw": "Potencia activa total",
    "q_raw": "Potencia reactiva total",
    "kwh_adelante": "Consumo de energía activa hacia adelante",
    "kwh_atras": "Consumo de energía activa hacia atras",
    "kvarh_adelante": "Consumo de energía reactiva hacia adelante",
    "kvarh_atras": "Consumo de energía reactiva hacia atras",
    "v_rs": "Voltaje entre RS",
    "v_st": "Voltaje entre ST",
    "v_rt": "Voltaje entre RT",
    "i_r": "Corriente de la fase R",
    "i_s": "Corriente de la fase S",
    "i_t": "Corriente de la fase T",
    "thdv_a": "Distorsión armónica total en voltaje de la fase A",
    "thdv_b": "Distorsión armónica total en voltaje de la fase B",
    "thdv_c": "Distorsión armónica total en voltaje de la fase C",
    "thdi_a": "Distorsión armónica total en corriente de la fase A",
    "thdi_b": "Distorsión armónica total en corriente de la fase B",
    "thdi_c": "Distorsión armónica total en corriente de la fase C",
}
# Además de los campos del contrato, la marca de tiempo puede venir en UNA sola columna.
CAMPOS_MAPEABLES = (*ENCABEZADOS, "marca_tiempo")
ETIQUETA_FAMILIA = {
    "potencia_activa": "potencia activa",
    "potencia_reactiva": "potencia reactiva",
    "energia_activa": "energía activa",
    "energia_reactiva": "energía reactiva",
    "tension": "tensión",
    "corriente": "corriente",
    "distorsion": "distorsión armónica",
}
ORIGEN_POR_NOMBRE = "la regla por nombre"
MAX_NOMBRES_EN_AVISO = 8
MIN_COLUMNAS_NUMERICAS_ANCHO = (
    2  # sin punto de medición, 2 o más columnas numéricas sin reconocer: un medidor por columna
)
FRACCION_NUMERICA = 0.8
PARECIDO_MINIMO = 0.6


@dataclass(frozen=True)
class ReglaUnidad:
    familia: str
    patron: str
    p_a_kw: float  # factor para llevar la potencia activa cruda a kW
    q_a_kvar: float  # factor para llevar la potencia reactiva cruda a kvar
    nota: str
    # Lo que sigue lo usan las reglas que salen del encabezado del archivo (unidades declaradas); las de nombre de
    # aparato no saben nada de los contadores y dejan los valores por defecto.
    contador_a_kwh: float = 1.0
    contador_reactivo_a_kvarh: float = 1.0
    con_reactiva: bool = True  # False: la escala de la reactiva es desconocida y no debe usarse como respaldo
    origen: str = ORIGEN_POR_NOMBRE  # cómo se nombra la fuente en los avisos


REGLAS = (
    ReglaUnidad("4000A", r"\b4000\s*a\b", 1000.0, 1.0, "potencia activa en MW, reactiva en kvar"),
    ReglaUnidad("600A", r"\b600\s*a\b", 1.0, 0.001, "potencia activa en kW, reactiva en var"),
)


@dataclass(frozen=True)
class EsquemaResuelto:
    """Resultado de `resolver_columnas`: la tabla canónica y todo lo que se decidió para armarla."""

    tabla: pd.DataFrame  # columnas de ENCABEZADOS (las ausentes en NaN) y, si hace falta, «marca_tiempo»
    mapeo: dict[str, str]  # campo canónico -> encabezado original del que salió
    ignoradas: tuple[str, ...]  # columnas del archivo que no se usaron
    unidades: dict[str, UnidadDeclarada]  # campo canónico -> unidad declarada en su encabezado (solo las válidas)
    avisos: tuple[str, ...] = ()


def normalizar_nombre(texto: str) -> str:
    """Minúsculas, sin tildes y con espacios simples: para comparar encabezados."""
    sin_tildes = "".join(c for c in unicodedata.normalize("NFKD", str(texto)) if not unicodedata.combining(c))
    return " ".join(sin_tildes.lower().split())


def _error_esquema(que: str, por_que: str, arreglo: str) -> ErrorEsquema:
    return ErrorEsquema(f"ERROR: {que}\nWHY: {por_que}\nFIX: {arreglo}")


def _entre_comillas(nombres) -> str:
    return ", ".join(f"«{n}»" for n in nombres)


# --- análisis de las columnas -----------------------------------------------------------------------------------------


def _analizar_columnas(nombres: list[str]) -> list[EncabezadoAnalizado]:
    """Qué campo nombra cada columna. El encabezado exacto del contrato manda; pandas repite «x» como «x.1»."""
    canonicos = {normalizar_nombre(h): campo for campo, h in ENCABEZADOS.items()}
    existentes = set(nombres)
    salida = []
    for nombre in nombres:
        base = re.sub(r"\.\d+$", "", nombre)
        texto = base if base != nombre and base in existentes else nombre
        analizado = analizar_encabezado(texto)
        exacto = canonicos.get(normalizar_nombre(texto))
        if exacto is not None:
            analizado = replace(analizado, campo=exacto, rango=0)
        salida.append(replace(analizado, texto=nombre))
    return salida


def _posicion_de(columna, nombres: list[str]) -> int | None:
    """Posición de la columna con ese nombre (exacto o, si no, sin importar mayúsculas, tildes ni espacios)."""
    texto = str(columna)
    if texto in nombres:
        return nombres.index(texto)
    normalizados = [normalizar_nombre(n) for n in nombres]
    return normalizados.index(normalizar_nombre(texto)) if normalizar_nombre(texto) in normalizados else None


def _resolver_mapeo(mapeo: Mapping[str, str], nombres: list[str]) -> dict[str, int]:
    """Campo -> posición de la columna que el usuario fuerza con `mapeo`."""
    desconocidos = [campo for campo in mapeo if campo not in CAMPOS_MAPEABLES]
    if desconocidos:
        raise _error_esquema(
            f"mapeo menciona campos que no existen: {desconocidos}.",
            "un campo mal escrito se ignoraría en silencio y la columna no se usaría.",
            f"usar solo estos campos: {', '.join(CAMPOS_MAPEABLES)}.",
        )
    forzadas: dict[str, int] = {}
    for campo, columna in mapeo.items():
        posicion = _posicion_de(columna, nombres)
        if posicion is None:
            raise _error_esquema(
                f"mapeo asigna {campo!r} a la columna {columna!r}, que no existe en el archivo.",
                "sin esa columna no hay de dónde leer el campo.",
                f"usar uno de los encabezados del archivo: {_entre_comillas(nombres)}.",
            )
        forzadas[campo] = posicion
    if len(set(forzadas.values())) < len(forzadas):
        raise _error_esquema(
            "mapeo usa la misma columna para dos campos distintos.",
            "una columna no puede ser dos magnitudes a la vez.",
            "asignar cada campo a una columna diferente.",
        )
    return forzadas


def _asignar_por_nombre(
    analisis: list[EncabezadoAnalizado], forzadas: dict[str, int]
) -> tuple[dict[str, int], dict[str, int], dict[str, list[int]]]:
    """(asignación campo -> posición, rango con que se eligió, conflictos campo -> posiciones que empatan).

    Gana el nombre de mayor evidencia (rango menor); si dos columnas empatan en el mejor rango, es un conflicto.
    """
    candidatas: dict[str, list[tuple[int, int]]] = {}
    for posicion, analizado in enumerate(analisis):
        if posicion in forzadas.values() or analizado.campo is None or analizado.campo in forzadas:
            continue
        candidatas.setdefault(analizado.campo, []).append((analizado.rango, posicion))
    asignacion, rangos, conflictos = dict(forzadas), dict.fromkeys(forzadas, 0), {}
    for campo, lista in candidatas.items():
        mejor = min(rango for rango, _ in lista)
        empatadas = [posicion for rango, posicion in lista if rango == mejor]
        if len(empatadas) > 1:
            conflictos[campo] = empatadas
        else:
            asignacion[campo], rangos[campo] = empatadas[0], mejor
    return asignacion, rangos, conflictos


def _exigir_sin_conflictos(conflictos: dict[str, list[int]], nombres: list[str]) -> None:
    if not conflictos:
        return
    lineas = [
        f"«{ENCABEZADOS.get(campo, campo)}» ({campo}): {_entre_comillas(nombres[p] for p in posiciones)}"
        for campo, posiciones in conflictos.items()
    ]
    campo, posiciones = next(iter(conflictos.items()))
    raise _error_esquema(
        "varias columnas compiten por el mismo campo: " + "; ".join(lineas) + ".",
        "elegir una al azar podría tomar la medición equivocada (otra fase, otra unidad u otro medidor).",
        f"indicar cuál usar con el parámetro mapeo, por ejemplo mapeo={{{campo!r}: {nombres[posiciones[0]]!r}}}, "
        "o quitar la columna que sobra.",
    )


def _resolver_tiempo(
    asignacion: dict[str, int], forzadas: dict[str, int], nombres: list[str]
) -> tuple[dict[str, int], list[int]]:
    """Deja el tiempo en UNA forma: «marca_tiempo» sola, o «fecha» y «hora». Devuelve también lo descartado."""
    nueva = dict(asignacion)
    separadas = [c for c in ("fecha", "hora") if c in nueva]
    if "marca_tiempo" in nueva and separadas:
        forzada_marca = "marca_tiempo" in forzadas
        if forzada_marca == any(c in forzadas for c in separadas):
            doble = _entre_comillas(nombres[nueva[c]] for c in ["marca_tiempo", *separadas])
            raise _error_esquema(
                f"el tiempo viene de dos maneras: {doble}.",
                "no se sabe cuál es la buena y usar la equivocada desordenaría todas las lecturas.",
                "elegir con mapeo: mapeo={'marca_tiempo': ...} para una sola columna, o mapeo={'fecha': ..., "
                "'hora': ...} para dos.",
            )
        return nueva, [nueva.pop(c) for c in (separadas if forzada_marca else ["marca_tiempo"])]
    if len(separadas) == 1:  # una sola columna de tiempo: se interpreta por su contenido (fecha y hora juntas)
        nueva["marca_tiempo"] = nueva.pop(separadas[0])
    return nueva, []


def _unidades_validas(
    asignacion: dict[str, int], analisis: list[EncabezadoAnalizado]
) -> tuple[dict[str, UnidadDeclarada], list[str]]:
    """Unidades declaradas que son de la familia de su campo; las demás se descartan con un aviso."""
    unidades, avisos = {}, []
    for campo, posicion in asignacion.items():
        familia, unidad = familia_del_campo(campo), analisis[posicion].unidad
        if unidad is None or familia is None or familia == "distorsion":
            continue
        if unidad.familia != familia:
            avisos.append(
                f"La columna «{analisis[posicion].texto}» declara la unidad {unidad.texto}, que no es de "
                f"{ETIQUETA_FAMILIA[familia]}; se ignoró la unidad (la escala se infiere de los datos)."
            )
            continue
        unidades[campo] = unidad
    return unidades, avisos


# --- lo imprescindible, el formato ancho y los mensajes ---------------------------------------------------------------


def _es_numerica(serie: pd.Series) -> bool:
    if pd.api.types.is_numeric_dtype(serie):
        return len(serie) > 0
    muestra = serie.dropna().head(200)
    return len(muestra) > 0 and float(pd.to_numeric(muestra, errors="coerce").notna().mean()) >= FRACCION_NUMERICA


def _parece_ancho(df: pd.DataFrame, libres: list[int]) -> list[str]:
    """Nombres de las columnas numéricas sin reconocer si parecen ser un medidor por columna (si no, lista vacía)."""
    numericas = [str(df.columns[p]) for p in libres if _es_numerica(df.iloc[:, p])]
    return numericas if len(numericas) >= MIN_COLUMNAS_NUMERICAS_ANCHO else []


def _parecido(nombre: str, campo: str) -> float:
    palabras = palabras_del_encabezado(nombre)
    frases = SINONIMOS[campo].fuertes if campo in SINONIMOS else ()
    if any(frozenset(frase.split()) <= palabras for frase in frases):
        return 0.9
    return SequenceMatcher(None, normalizar_nombre(nombre), normalizar_nombre(ENCABEZADOS.get(campo, campo))).ratio()


def _sugerencias(libres: list[str], objetivos: list[str]) -> list[str]:
    """Por cada campo que falta, la columna libre que más se parece, con el mapeo listo para copiar."""
    sugerencias = []
    for campo in objetivos:
        puntajes = [(_parecido(nombre, campo), nombre) for nombre in libres]
        mejor = max(puntajes, default=(0.0, ""))
        if mejor[0] >= PARECIDO_MINIMO:
            sugerencias.append(f"«{mejor[1]}» podría ser {campo} (mapeo={{{campo!r}: {mejor[1]!r}}})")
    return sugerencias


def _faltantes(asignacion: dict[str, int], punto_unico: str | None) -> list[str]:
    faltan = []
    if "marca_tiempo" not in asignacion and not ("fecha" in asignacion and "hora" in asignacion):
        faltan.append("marca de tiempo (una columna «Fecha y hora» o las columnas «Fecha» y «Hora»)")
    if "punto" not in asignacion and punto_unico is None:
        faltan.append(f"punto de medición (encabezado esperado: '{ENCABEZADOS['punto']}')")
    if "p_raw" not in asignacion and "kwh_adelante" not in asignacion:
        faltan.append(
            f"potencia activa ('{ENCABEZADOS['p_raw']}') o contador de energía activa ('{ENCABEZADOS['kwh_adelante']}')"
        )
    return faltan


def _objetivos_de(faltan: list[str]) -> list[str]:
    objetivos = []
    for texto in faltan:
        if texto.startswith("marca"):
            objetivos.append("marca_tiempo")
        elif texto.startswith("punto"):
            objetivos.append("punto")
        else:
            objetivos.extend(["p_raw", "kwh_adelante"])
    return objetivos


def _error_formato_ancho(numericas: list[str]) -> ErrorEsquema:
    return _error_esquema(
        f"el archivo parece estar en formato ancho (una columna por medidor: {_entre_comillas(numericas[:6])}...) "
        "y no trae una columna con el punto de medición.",
        "este cargador espera una fila por lectura con el medidor en una columna; convertir el formato ancho "
        "adivinando qué columna es qué medidor y qué magnitud daría cifras dudosas.",
        "pasar el archivo a formato largo (una fila por lectura: marca de tiempo, punto de medición y la potencia "
        "activa o el contador de energía), por ejemplo con pandas.melt, y volver a cargarlo.",
    )


def _error_faltan(faltan: list[str], nombres: list[str], asignacion: dict[str, int], libres: list[int]) -> ErrorEsquema:
    reconocidas = [f"{nombres[p]} -> {campo}" for campo, p in asignacion.items()]
    sugerencias = _sugerencias([nombres[p] for p in libres], _objetivos_de(faltan))
    detalle = f"columnas del archivo: {_entre_comillas(nombres)}; reconocidas: {', '.join(reconocidas) or 'ninguna'}."
    if sugerencias:
        detalle += " Lo más parecido: " + "; ".join(sugerencias) + "."
    return _error_esquema(
        f"faltan datos imprescindibles: {'; '.join(faltan)}.",
        "sin ellos no se puede ubicar la medición ni calcular energía.",
        f"revisar que sea el CSV de consumo (¿se leyó con el separador y la codificación correctos?). {detalle} "
        "Si el archivo es de un solo medidor, pasar punto_unico='nombre'.",
    )


def _exigir_imprescindibles(
    df: pd.DataFrame, nombres: list[str], asignacion: dict[str, int], punto_unico: str | None
) -> None:
    faltan = _faltantes(asignacion, punto_unico)
    if not faltan:
        return
    libres = [p for p in range(len(nombres)) if p not in asignacion.values()]
    if "punto" not in asignacion and punto_unico is None:
        numericas = _parece_ancho(df, libres)
        if numericas:
            raise _error_formato_ancho(numericas)
    raise _error_faltan(faltan, nombres, asignacion, libres)


def _avisos_de_nombres(
    nombres: list[str], asignacion: dict[str, int], rangos: dict[str, int], analisis: list[EncabezadoAnalizado]
) -> list[str]:
    avisos = [
        f"La columna «{nombres[p]}» se tomó como «{ENCABEZADOS.get(campo, campo)}» solo por su nombre genérico; "
        f"si no es correcto, indicarlo con mapeo."
        for campo, p in asignacion.items()
        if rangos.get(campo) == 2
    ]
    libres = [p for p in range(len(nombres)) if p not in asignacion.values()]
    avisos += [f"La columna «{nombres[p]}» no se usó: {analisis[p].nota}." for p in libres if analisis[p].nota]
    if libres:
        mostradas = _entre_comillas(nombres[p] for p in libres[:MAX_NOMBRES_EN_AVISO])
        resto = "…" if len(libres) > MAX_NOMBRES_EN_AVISO else ""
        avisos.append(f"Se ignoraron {len(libres)} columnas sin equivalente en el contrato: {mostradas}{resto}.")
    return avisos


def _construir_tabla(df: pd.DataFrame, asignacion: dict[str, int], punto_unico: str | None) -> pd.DataFrame:
    columnas: dict[str, pd.Series] = {}
    for campo in CAMPOS_MAPEABLES:
        if campo in asignacion:
            columnas[campo] = df.iloc[:, asignacion[campo]]
        elif campo == "punto" and punto_unico is not None:
            columnas[campo] = pd.Series(str(punto_unico), index=df.index, dtype=object)
        elif campo != "marca_tiempo":
            columnas[campo] = pd.Series(float("nan"), index=df.index, dtype=float)
    return pd.DataFrame(columnas, index=df.index)


def resolver_columnas(
    df: pd.DataFrame, mapeo: Mapping[str, str] | None = None, punto_unico: str | None = None
) -> EsquemaResuelto:
    """Reconoce las columnas de un CSV crudo y las deja con los nombres canónicos, sin modificar la entrada.

    `mapeo` fuerza campos concretos (campo canónico -> encabezado del archivo) y resuelve las competencias;
    `punto_unico` da nombre al punto de medición de un archivo de UN solo medidor que no trae esa columna.
    Lo imprescindible es la marca de tiempo, el punto de medición y la potencia activa o el contador de energía;
    el tablero, el dispositivo, la reactiva, la tensión y la corriente son opcionales (en NaN si faltan).
    """
    nombres = [str(c) for c in df.columns]
    analisis = _analizar_columnas(nombres)
    forzadas = _resolver_mapeo(mapeo or {}, nombres)
    asignacion, rangos, conflictos = _asignar_por_nombre(analisis, forzadas)
    _exigir_sin_conflictos(conflictos, nombres)
    asignacion, _ = _resolver_tiempo(asignacion, forzadas, nombres)
    _exigir_imprescindibles(df, nombres, asignacion, punto_unico)
    unidades, avisos_de_unidades = _unidades_validas(asignacion, analisis)
    usadas = set(asignacion.values())
    return EsquemaResuelto(
        tabla=_construir_tabla(df, asignacion, punto_unico),
        mapeo={campo: nombres[p] for campo, p in asignacion.items()},
        ignoradas=tuple(nombres[p] for p in range(len(nombres)) if p not in usadas),
        unidades=unidades,
        avisos=tuple(_avisos_de_nombres(nombres, asignacion, rangos, analisis) + avisos_de_unidades),
    )


def renombrar_columnas(df: pd.DataFrame) -> pd.DataFrame:
    """Copia con nombres canónicos y todas las columnas del contrato (las opcionales ausentes, en NaN)."""
    return resolver_columnas(df).tabla


def regla_unidad(dispositivo: str) -> ReglaUnidad:
    for regla in REGLAS:
        if re.search(regla.patron, dispositivo, flags=re.IGNORECASE):
            return regla
    raise DispositivoDesconocido(
        f"ERROR: no hay regla de unidad para el dispositivo {dispositivo!r}.\n"
        "WHY: la potencia viene en escalas distintas según el aparato; sin regla se mezclarían MW con kW.\n"
        "FIX: agregar una ReglaUnidad en datos/esquema.py (REGLAS) tras confirmar la unidad con el cliente."
    )
