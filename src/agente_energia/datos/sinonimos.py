"""Reconocimiento de encabezados de CSV de otros locales: sinónimos declarativos y unidades declaradas.

Un local distinto del de ejemplo puede llamar «Active Power [kW]», «P_kW» o «Total kW» a lo que aquí es la
«Potencia activa total». El reconocimiento es determinista y se ampara en dos tablas fáciles de ampliar:

- `EQUIVALENCIAS`: palabra (español o inglés, sin tildes) -> palabra canónica en español. «power» y «potencia» son
  la misma palabra; «imported», «import» y «adelante», también.
- `SINONIMOS`: para cada campo del contrato, las frases (conjuntos de palabras canónicas, sin importar el orden) que
  lo nombran, en tres rangos de evidencia: `fuertes` (bastan solas), `con_unidad` (solo valen si el encabezado
  declara una unidad de la familia del campo: «Total (kW)» o «kWh imported») y `genericas` (nombres sueltos y
  ambiguos como «Potencia»; valen si nada mejor compite, y el cargador avisa).

Las tensiones entre fases, las corrientes de fase y las distorsiones armónicas no se enumeran: se reconocen por su
estructura (magnitud + etiquetas de fase L1/L2/L3, R/S/T, A/B/C o U/V/W), porque las combinaciones son demasiadas.

La unidad declarada en el encabezado («(kW)», «[MWh]», «kWh imported») se interpreta aquí; qué se hace con ella
(un respaldo que la física puede refutar) se decide en `unidades_declaradas.py` y `carga.py`.
"""

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class UnidadDeclarada:
    texto: str  # cómo se muestra: «kW», «MWh», «kV»
    familia: str  # «potencia_activa», «energia_reactiva», «tension», «corriente», «distorsion»...
    factor: float  # multiplicar el valor por esto lleva a la unidad canónica del repo (kW, kvar, kWh, V, A)


@dataclass(frozen=True)
class Sinonimos:
    fuertes: tuple[str, ...] = ()
    con_unidad: tuple[str, ...] = ()  # la frase vacía significa «solo la unidad»
    genericas: tuple[str, ...] = ()


@dataclass(frozen=True)
class EncabezadoAnalizado:
    texto: str
    campo: str | None  # nombre canónico del contrato (o «marca_tiempo»), o None si no se reconoce
    rango: int = 0  # 0 fuerte, 1 con unidad, 2 genérico
    unidad: UnidadDeclarada | None = None
    nota: str = ""  # por qué no se reconoció, cuando hay algo útil que decir


_NOTA_FASE_NEUTRO = "tensión fase-neutro o de una sola fase: el contrato usa la tensión entre fases"

# --- unidades --------------------------------------------------------------------------------------------------------

UNIDADES = {
    "w": UnidadDeclarada("W", "potencia_activa", 1e-3),
    "kw": UnidadDeclarada("kW", "potencia_activa", 1.0),
    "mw": UnidadDeclarada("MW", "potencia_activa", 1e3),
    "var": UnidadDeclarada("var", "potencia_reactiva", 1e-3),
    "kvar": UnidadDeclarada("kvar", "potencia_reactiva", 1.0),
    "mvar": UnidadDeclarada("Mvar", "potencia_reactiva", 1e3),
    "wh": UnidadDeclarada("Wh", "energia_activa", 1e-3),
    "kwh": UnidadDeclarada("kWh", "energia_activa", 1.0),
    "mwh": UnidadDeclarada("MWh", "energia_activa", 1e3),
    "varh": UnidadDeclarada("varh", "energia_reactiva", 1e-3),
    "kvarh": UnidadDeclarada("kvarh", "energia_reactiva", 1.0),
    "mvarh": UnidadDeclarada("Mvarh", "energia_reactiva", 1e3),
    "v": UnidadDeclarada("V", "tension", 1.0),
    "kv": UnidadDeclarada("kV", "tension", 1e3),
    "a": UnidadDeclarada("A", "corriente", 1.0),
    "ka": UnidadDeclarada("kA", "corriente", 1e3),
    "ma": UnidadDeclarada("mA", "corriente", 1e-3),
    "%": UnidadDeclarada("%", "distorsion", 1.0),
}
# Fuera de paréntesis solo se reconocen las unidades que no se confunden con otra palabra: «V», «A» o «W» sueltas
# podrían ser una fase («fase A») y no una unidad.
UNIDADES_SUELTAS = frozenset(
    {"kw", "mw", "wh", "kwh", "mwh", "var", "kvar", "mvar", "varh", "kvarh", "mvarh", "kv", "ka"}
)

FAMILIA_POR_CAMPO = {
    "p_raw": "potencia_activa",
    "q_raw": "potencia_reactiva",
    "kwh_adelante": "energia_activa",
    "kwh_atras": "energia_activa",
    "kvarh_adelante": "energia_reactiva",
    "kvarh_atras": "energia_reactiva",
    "v_rs": "tension",
    "v_st": "tension",
    "v_rt": "tension",
    "i_r": "corriente",
    "i_s": "corriente",
    "i_t": "corriente",
    **dict.fromkeys(("thdv_a", "thdv_b", "thdv_c", "thdi_a", "thdi_b", "thdi_c"), "distorsion"),
}

# --- palabras y frases -----------------------------------------------------------------------------------------------

EQUIVALENCIAS = {
    **dict.fromkeys(("activo", "activas", "active", "real"), "activa"),
    **dict.fromkeys(("reactivo", "reactive"), "reactiva"),
    **dict.fromkeys(("power", "pot"), "potencia"),
    **dict.fromkeys(("energy", "consumo", "consumption", "consumido"), "energia"),
    **dict.fromkeys(
        ("forward", "import", "imported", "importada", "importado", "delivered", "entregada", "entregado"), "adelante"
    ),
    **dict.fromkeys(("consumida", "directa", "directo", "positiva", "positivo", "fwd", "imp"), "adelante"),
    **dict.fromkeys(("reverse", "backward", "export", "exported", "exportada", "exportado", "reversa"), "atras"),
    **dict.fromkeys(("received", "recibida", "recibido", "generada", "generado", "inversa", "inverso"), "atras"),
    **dict.fromkeys(("negativa", "negativo", "rev", "exp"), "atras"),
    **dict.fromkeys(("date", "dia", "day"), "fecha"),
    **dict.fromkeys(("time", "hour", "tiempo"), "hora"),
    **dict.fromkeys(("timestamp", "datetime", "fechahora"), "ts"),
    **dict.fromkeys(("stamp", "sello"), "marca"),
    **dict.fromkeys(("panel", "board", "switchboard", "cuadro", "tableros"), "tablero"),
    **dict.fromkeys(("point", "medicion", "medida", "measurement", "puntos"), "punto"),
    **dict.fromkeys(("circuito", "circuit", "alimentador", "feeder", "canal", "channel", "sensor"), "punto"),
    **dict.fromkeys(("meter", "medidores", "meters"), "medidor"),
    **dict.fromkeys(("device", "analizador", "analyzer", "modelo", "model"), "dispositivo"),
    "type": "tipo",
}
# Palabras que no distinguen un campo de otro («Potencia activa total» y «Potencia activa» son lo mismo).
PALABRAS_VACIAS = frozenset(
    {"de", "del", "la", "el", "los", "las", "en", "of", "the", "por", "y", "e", "and", "at", "hacia", "total"}
    | {"electrico", "electrica", "electrical", "lectura", "reading", "registro", "record", "log", "trifasica"}
    | {"trifasico", "3p", "3f", "3ph", "id", "nombre", "name", "codigo", "code", "numero", "number", "nro"}
    | {"acumulada", "acumulado", "accumulated", "cumulative", "acum"}
    | {"hh", "mm", "ss", "dd", "aaaa", "yyyy", "yy"}  # pistas de formato: «Hora (HH:MM)», «Fecha (dd/mm/aaaa)»
)

SINONIMOS = {
    "marca_tiempo": Sinonimos(fuertes=("ts", "fecha hora", "marca hora")),
    "fecha": Sinonimos(fuertes=("fecha",)),
    "hora": Sinonimos(fuertes=("hora",)),
    "tablero": Sinonimos(fuertes=("tablero",)),
    "punto": Sinonimos(fuertes=("punto", "medidor", "punto medidor")),
    "dispositivo": Sinonimos(fuertes=("dispositivo", "dispositivo tipo", "medidor tipo", "medidor dispositivo")),
    "p_raw": Sinonimos(
        fuertes=("potencia activa",), con_unidad=("potencia", "p", "activa", ""), genericas=("potencia", "p")
    ),
    "q_raw": Sinonimos(
        fuertes=("potencia reactiva",), con_unidad=("potencia", "q", "reactiva", ""), genericas=("q", "reactiva")
    ),
    "kwh_adelante": Sinonimos(
        fuertes=("energia activa adelante", "energia activa", "energia adelante"),
        con_unidad=("energia", "adelante", "activa adelante", "activa", ""),
    ),
    "kwh_atras": Sinonimos(
        fuertes=("energia activa atras", "energia atras"), con_unidad=("atras", "activa atras", "energia atras")
    ),
    "kvarh_adelante": Sinonimos(
        fuertes=("energia reactiva adelante", "energia reactiva"),
        con_unidad=("energia", "adelante", "reactiva adelante", "reactiva", ""),
    ),
    "kvarh_atras": Sinonimos(
        fuertes=("energia reactiva atras",), con_unidad=("atras", "reactiva atras", "energia atras")
    ),
}

# --- estructura de las magnitudes eléctricas por fase --------------------------------------------------------------

PALABRAS_TENSION = frozenset({"voltaje", "voltage", "tension", "volt", "volts", "voltajes", "tensiones"})
PALABRAS_CORRIENTE = frozenset(
    {"corriente", "current", "intensidad", "corrientes", "amp", "amps", "amperaje", "amperios", "amperes"}
)
PALABRAS_THD = frozenset({"thd", "distorsion", "armonica", "armonico", "harmonic", "distortion", "armonicas"})
PALABRAS_NEUTRO = frozenset({"n", "neutro", "neutral"})
RELLENO_ELECTRICO = (
    PALABRAS_VACIAS
    | {"entre", "between", "fase", "fases", "phase", "phases", "line", "lines"}
    | {
        "linea",
        "lineas",
        "ll",
        "to",
    }
)
_ETIQUETA = re.compile(r"(?:l|ph|p|f)?([123rstabcuvw])(?:(?:l|ph|p|f)?([123rstabcuvw]))?")
_FASES = {"1": (1, "123"), "2": (2, "123"), "3": (3, "123")}
for _familia in ("rst", "abc", "uvw"):
    _FASES.update({letra: (posicion, _familia) for posicion, letra in enumerate(_familia, start=1)})
_PAR_A_CAMPO = {frozenset({1, 2}): "v_rs", frozenset({2, 3}): "v_st", frozenset({1, 3}): "v_rt"}


def _sin_tildes_en_minusculas(texto: str) -> str:
    sin_tildes = "".join(c for c in unicodedata.normalize("NFKD", str(texto)) if not unicodedata.combining(c))
    return sin_tildes.lower()


def parsear_unidad(texto: str) -> UnidadDeclarada | None:
    """La unidad que nombra `texto` («kW», «kvarh», «kW·h», «%»), o None si no es una unidad conocida."""
    return UNIDADES.get(re.sub(r"[\s.\-·*_]", "", _sin_tildes_en_minusculas(texto)))


def familia_del_campo(campo: str) -> str | None:
    """Familia de unidades que corresponde al campo (None si el campo no es una magnitud)."""
    return FAMILIA_POR_CAMPO.get(campo)


def _separar_unidad_entre_parentesis(texto: str) -> tuple[str, UnidadDeclarada | None]:
    """Quita del texto lo que esté entre ( ), [ ] o { } si es una unidad; si no, lo deja como palabras."""
    unidades: list[UnidadDeclarada] = []

    def sustituir(coincidencia: re.Match) -> str:
        unidad = parsear_unidad(coincidencia.group(1))
        if unidad is None:
            return f" {coincidencia.group(1)} "
        unidades.append(unidad)
        return " "

    resto = re.sub(r"[(\[{]([^)\]}]*)[)\]}]", sustituir, texto)
    return resto, (unidades[-1] if unidades else None)


def _descomponer_etiquetas(token: str) -> list[tuple[int, str]] | None:
    """Etiquetas de fase de un token («l1», «rs», «ab», «l1l2») como (posición 1..3, familia), o None."""
    coincidencia = _ETIQUETA.fullmatch(token)
    if coincidencia is None:
        return None
    return [_FASES[letra] for letra in coincidencia.groups() if letra]


def _separar_compactos(tokens: list[str]) -> list[str]:
    """Abre las formas compactas: «vab» -> v, ab; «ir» -> i, r; «thdva» -> thd, v, a."""
    salida: list[str] = []
    for token in tokens:
        thd = re.fullmatch(r"thd([viu]?)(.*)", token)
        if thd and (not thd.group(2) or _descomponer_etiquetas(thd.group(2))):
            salida.extend(["thd", *(parte for parte in thd.groups() if parte)])
            continue
        compacto = re.fullmatch(r"([viu])(?:ll)?(.+)", token)
        if compacto and _descomponer_etiquetas(compacto.group(2)):
            salida.extend([compacto.group(1), compacto.group(2)])
            continue
        salida.append(token)
    return salida


def _magnitud(tokens: list[str]) -> tuple[str | None, list[str]]:
    """«tension» o «corriente» según las palabras (o la letra v/u/i inicial) y los tokens que quedan."""
    de_tension = [t for t in tokens if t in PALABRAS_TENSION]
    de_corriente = [t for t in tokens if t in PALABRAS_CORRIENTE]
    if de_tension and de_corriente:
        return None, tokens
    if de_tension or de_corriente:
        palabras = de_tension or de_corriente
        return ("tension" if de_tension else "corriente"), [t for t in tokens if t not in palabras]
    if tokens and tokens[0] in ("v", "u", "i"):
        return ("corriente" if tokens[0] == "i" else "tension"), tokens[1:]
    return None, tokens


def _etiquetas(tokens: list[str]) -> list[tuple[int, str]] | None:
    etiquetas: list[tuple[int, str]] = []
    for token in tokens:
        partes = _descomponer_etiquetas(token)
        if partes is None:
            return None
        etiquetas.extend(partes)
    familias = {familia for _, familia in etiquetas}
    return etiquetas if len(familias) <= 1 else None


def _campo_electrico(magnitud: str, es_thd: bool, etiquetas: list[tuple[int, str]]) -> str | None:
    posiciones = [posicion for posicion, _ in etiquetas]
    if magnitud == "tension" and not es_thd:  # entre fases: hacen falta dos fases distintas
        return _PAR_A_CAMPO.get(frozenset(posiciones)) if len(posiciones) == 2 else None
    if len(posiciones) != 1:  # corriente y distorsión son de UNA fase
        return None
    if es_thd:
        return f"thd{'v' if magnitud == 'tension' else 'i'}_{'abc'[posiciones[0] - 1]}"
    return f"i_{'rst'[posiciones[0] - 1]}"


def _reconocer_electrica(tokens: list[str]) -> tuple[str | None, str]:
    """(campo, nota) de una tensión entre fases, corriente de fase o distorsión armónica; (None, nota) si no."""
    tokens = _separar_compactos(tokens)
    es_thd = any(t in PALABRAS_THD for t in tokens)
    restantes = [t for t in tokens if t not in PALABRAS_THD and t not in RELLENO_ELECTRICO]
    magnitud, restantes = _magnitud(restantes)
    if magnitud is None:
        return None, ""
    etiquetas = _etiquetas(restantes)
    campo = _campo_electrico(magnitud, es_thd, etiquetas) if etiquetas else None
    if campo is not None:
        return campo, ""
    es_tension_simple = magnitud == "tension" and not es_thd
    de_neutro = any(t in PALABRAS_NEUTRO for t in restantes) or (etiquetas is not None and len(etiquetas) == 1)
    return None, (_NOTA_FASE_NEUTRO if es_tension_simple and de_neutro else "")


# --- frases ---------------------------------------------------------------------------------------------------------


def _indice_de_frases() -> dict[frozenset[str], list[tuple[str, int]]]:
    indice: dict[frozenset[str], list[tuple[str, int]]] = {}
    for campo, sinonimos in SINONIMOS.items():
        for rango, frases in enumerate((sinonimos.fuertes, sinonimos.con_unidad, sinonimos.genericas)):
            for frase in frases:
                indice.setdefault(frozenset(frase.split()), []).append((campo, rango))
    return indice


_INDICE = _indice_de_frases()


def _acepta(campo: str, rango: int, unidad: UnidadDeclarada | None) -> bool:
    """Un nombre fuerte vale siempre; uno con unidad exige la familia; uno genérico, que no la contradiga."""
    familia = familia_del_campo(campo)
    if rango == 0:
        return True
    if rango == 1:
        return unidad is not None and unidad.familia == familia
    return unidad is None or unidad.familia == familia


def _tokens_y_unidad(texto: str) -> tuple[list[str], UnidadDeclarada | None]:
    sin_parentesis, unidad = _separar_unidad_entre_parentesis(_sin_tildes_en_minusculas(texto))
    tokens = re.findall(r"[a-z0-9%]+", sin_parentesis)
    sueltas = [t for t in tokens if t in UNIDADES_SUELTAS]
    if unidad is None and sueltas:
        unidad = UNIDADES[sueltas[-1]]
    return [t for t in tokens if t not in UNIDADES_SUELTAS], unidad


def _palabras_canonicas(tokens: list[str]) -> frozenset[str]:
    return frozenset(EQUIVALENCIAS.get(t, t) for t in tokens if t not in PALABRAS_VACIAS)


def palabras_del_encabezado(texto: str) -> frozenset[str]:
    """Las palabras canónicas de un encabezado (sin unidad, sin relleno): sirve para comparar nombres."""
    return _palabras_canonicas(_tokens_y_unidad(texto)[0])


def analizar_encabezado(texto: str) -> EncabezadoAnalizado:
    """Qué campo del contrato nombra un encabezado y qué unidad declara (ver el docstring del módulo)."""
    tokens, unidad = _tokens_y_unidad(texto)
    campo, nota = _reconocer_electrica(tokens)
    if campo is not None:
        return EncabezadoAnalizado(texto, campo, 0, unidad)
    palabras = _palabras_canonicas(tokens)
    validos = sorted((rango, campo) for campo, rango in _INDICE.get(palabras, []) if _acepta(campo, rango, unidad))
    if validos:
        rango, campo = validos[0]
        return EncabezadoAnalizado(texto, campo, rango, unidad)
    return EncabezadoAnalizado(texto, None, 0, unidad, nota)
