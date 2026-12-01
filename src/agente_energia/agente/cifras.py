"""Lectura de cifras con unidad dentro de un texto en español: «S/ 1 090,50», «36.160 kWh», «13 mil», «22 %».

Cada cifra sale con las lecturas posibles de su número (un `1.090` puede ser mil noventa o uno coma cero nueve),
la unidad normalizada a una familia (energía, potencia, soles...), la escala hacia la unidad base de esa familia y
la precisión con que se escribió: «17,4» se respalda con 17,4382 porque es ese número redondeado a un decimal,
no porque se parezca.
"""

import math
import re
import unicodedata
from dataclasses import dataclass, replace

SEPARADORES_DE_MILES = "   -   "
# {1,6} y no «+»: con un grupo de miles repetido sin fin («000 000 000 ...») el motor reintentaba desde cada grupo
# y el tiempo crecía con el cuadrado del tamaño del texto
_NUMERO = rf"(?:\d{{1,3}}(?:[{SEPARADORES_DE_MILES}.,]\d{{3}}){{1,6}}(?!\d)(?:[.,]\d+)?|\d+(?:[.,]\d+)?)"
_MULTIPLICADOR = r"(?:\s*(?P<mult>millones|millón|mil)(?![A-Za-zñÑ])(?:\s+de)?)?"
MULTIPLICADORES = {"mil": 1e3, "millones": 1e6, "millón": 1e6}
# (patrón de la unidad, familia, escala hacia la unidad base de la familia); el orden resuelve los prefijos comunes
UNIDADES = (
    (r"kWh|kilovatios?[ -]hora", "energia", 1.0),
    (r"MWh|megavatios?[ -]hora", "energia", 1e3),
    (r"GWh|gigavatios?[ -]hora", "energia", 1e6),
    (r"kvarh|kVArh", "reactiva", 1.0),
    (r"Mvarh|MVArh", "reactiva", 1e3),
    (r"kvar|kVAr", "potencia_reactiva", 1.0),
    (r"Mvar|MVAr", "potencia_reactiva", 1e3),
    (r"kVA", "aparente", 1.0),
    (r"MVA", "aparente", 1e3),
    (r"kW|kilovatios?", "potencia", 1.0),
    (r"MW|megavatios?", "potencia", 1e3),
    (r"%|por ciento", "porcentaje", 1.0),
    (r"(?:nuevos\s+)?(?:soles|sol)", "soles", 1.0),
    (r"d[óo]lares|USD", "dolares", 1.0),
    # el símbolo DETRÁS del número («103,85 US$/MWh»); si lo sigue otro número es el prefijo de esa cifra («07 S/ 45,6»)
    (r"US\$(?!\s*\d)", "dolares", 1.0),
    (r"S/\.?(?!\s*\d)", "soles", 1.0),
)
_GRUPOS_DE_UNIDAD = "|".join(f"(?P<u{i}>{patron})" for i, (patron, _, _) in enumerate(UNIDADES))
_FLAGS = re.IGNORECASE
_PATRON_DESPUES = re.compile(
    rf"(?<![\w.,])(?P<num>{_NUMERO}){_MULTIPLICADOR}\s*(?:{_GRUPOS_DE_UNIDAD})(?![A-Za-zñÑáéíóúÁÉÍÓÚ])", _FLAGS
)
_PATRON_ANTES = re.compile(rf"(?<![\w])(?P<pre>S/\.?|US\$|USD|PEN)\s*(?P<num>{_NUMERO}){_MULTIPLICADOR}", _FLAGS)
_PATRON_RANGO = re.compile(rf"(?<![\w.,])(?P<num>{_NUMERO})\s*(?:y|a|hasta|-|–|—)\s*$", _FLAGS)
_VENTANA_DE_RANGO = 40
_ANIO = r"(?:al\s+año|por\s+año|cada\s+año|/\s*año|anualmente|anual(?:es)?)"
_MES = r"(?:al\s+mes|por\s+mes|cada\s+mes|/\s*mes|mensualmente|mensual(?:es)?)"
# el total de un evento («en el evento», «del evento»): no es ni mensual ni anual. Un «periodo» suelto no cuenta: puede
# ser un mes completo y llamarlo «evento» sería inventar un alcance
_EVENTO = r"(?:(?:en|durante|para)\s+(?:el|ese|este|dicho)\s+evento|del\s+evento|por\s+evento)"
_ALCANCE_DESPUES = re.compile(
    rf"\s*(?:\([^)]{{0,40}}\)\s*)?(?:(?:sin|con)\s+IGV\s*)?(?:\(\s*)?"
    rf"(?:(?P<anio>{_ANIO})|(?P<mes>{_MES})|(?P<evento>{_EVENTO}))",
    re.IGNORECASE,
)
_ALCANCE_ANTES = re.compile(
    rf"(?:(?P<anio>{_ANIO})|(?P<mes>{_MES})|(?P<evento>{_EVENTO}))\s*(?::|(?:es\s+|será\s+|son\s+)?de)?\s*$",
    re.IGNORECASE,
)
_VENTANA_DE_ALCANCE = 40
_ESPACIOS = re.compile(f"[{SEPARADORES_DE_MILES}]")
_INVISIBLES = re.compile(r"[\u200b-\u200f\u2060\ufeff\u00ad]")
_PREFIJOS = {"s/": "soles", "pen": "soles", "us$": "dolares", "usd": "dolares"}


@dataclass(frozen=True)
class CifraExtraida:
    texto: str
    valor_texto: str
    unidad: str  # familia: energia, potencia, reactiva, potencia_reactiva, aparente, porcentaje, soles, dolares
    valores: tuple[float, ...]  # lecturas posibles del número, ya con el multiplicador («13 mil» = 13000)
    tolerancias: tuple[float, ...]  # medio paso del último dígito mostrado, en la unidad escrita
    escala: float  # factor de la unidad escrita a la unidad base de la familia (MWh -> kWh = 1000)
    alcance: str | None = None  # «anio», «mes» o «periodo» (evento) si el texto lo dice junto a la cifra


def valores_posibles(texto: str) -> tuple[float, ...]:
    """Lecturas posibles de un número escrito en español o en inglés (separadores ambiguos dan dos)."""
    try:
        lecturas = _lecturas(_ESPACIOS.sub("", texto.strip()))
    except ValueError:
        return ()
    if not all(math.isfinite(v) for v in lecturas):  # un número de cientos de dígitos no es un valor
        return ()
    vistos: list[float] = []
    for lectura in lecturas:
        if lectura not in vistos:
            vistos.append(lectura)
    return tuple(vistos)


def _lecturas(texto: str) -> list[float]:
    puntos, comas = texto.count("."), texto.count(",")
    if puntos and comas:
        decimal = "." if texto.rfind(".") > texto.rfind(",") else ","
        miles = "," if decimal == "." else "."
        entera, _, fraccion = texto.rpartition(decimal)
        _exigir_grupos_de_miles(entera, miles)
        return [float(f"{entera.replace(miles, '')}.{fraccion}")]
    separador = "." if puntos else "," if comas else ""
    if not separador:
        return [float(texto)]
    if texto.count(separador) > 1:
        _exigir_grupos_de_miles(texto, separador)
        return [float(texto.replace(separador, ""))]
    entera, fraccion = texto.split(separador)
    como_decimal = float(f"{entera}.{fraccion}")
    if len(fraccion) == 3 and 1 <= len(entera) <= 3 and entera != "0":
        return [float(entera + fraccion), como_decimal]
    return [como_decimal]


def _exigir_grupos_de_miles(texto: str, separador: str) -> None:
    """Un separador de miles repetido agrupa de a tres dígitos: `1.234567.8` no es un número."""
    grupos = texto.split(separador)
    if not (1 <= len(grupos[0]) <= 3 and all(len(g) == 3 for g in grupos[1:])):
        raise ValueError(f"separadores de miles mal puestos: {texto!r}")


def _decimales(texto: str, lectura: float) -> int:
    """Decimales que muestra el número según la lectura que se le dio."""
    sin_espacios = _ESPACIOS.sub("", texto)
    for separador in (",", "."):
        if separador in sin_espacios:
            fraccion = sin_espacios.rsplit(separador, 1)[1]
            if len(fraccion) == 3 and lectura >= 1000 and float(lectura).is_integer():
                return 0
            return len(fraccion)
    return 0


def _paso(texto: str, lectura: float) -> float:
    """Resolución con que se escribió el número: decimales mostrados o, en un entero, sus ceros finales.

    Un entero redondo («36.000») admite el redondeo de sus ceros pero conserva al menos dos cifras significativas:
    «1100» es 1090 redondeado a la centena, «1000» no es 1090 ni 1900.
    """
    decimales = _decimales(texto, lectura)
    if decimales:
        return 10.0**-decimales
    cifras = str(int(abs(lectura)))
    ceros = len(cifras) - len(cifras.rstrip("0")) if lectura else 0
    return 10.0 ** min(ceros, max(0, len(cifras) - 2))


def _armar(texto: str, numero: str, multiplicador: str | None, familia: str, escala: float) -> CifraExtraida:
    factor = MULTIPLICADORES.get((multiplicador or "").lower(), 1.0)
    lecturas = valores_posibles(numero)
    return CifraExtraida(
        texto=" ".join(texto.split()),
        valor_texto=numero,
        unidad=familia,
        valores=tuple(v * factor for v in lecturas),
        # un cero afirmado es exactamente cero: no coincide con cualquier valor pequeño que redondee a 0
        tolerancias=tuple(0.0 if v == 0 else _paso(numero, v) * factor / 2 for v in lecturas),
        escala=escala,
    )


def _unidad_del_grupo(m: re.Match) -> tuple[str, float]:
    for i, (_, familia, escala) in enumerate(UNIDADES):
        if m.group(f"u{i}"):
            return familia, escala
    raise ValueError("coincidencia sin unidad")  # imposible: el patrón exige una de las unidades


def _cifra_previa_de_un_rango(texto: str, inicio: int, unidad_escrita: str, familia: str, escala: float):
    """«entre 5 y 7 kW»: el 5 comparte la unidad del 7."""
    previo = texto[max(0, inicio - _VENTANA_DE_RANGO) : inicio]
    m = _PATRON_RANGO.search(previo)
    if m is None:
        return None
    return m.start("num") + max(0, inicio - _VENTANA_DE_RANGO), _armar(
        f"{m.group('num')} {unidad_escrita}", m.group("num"), None, familia, escala
    )


def _alcance(texto: str, inicio: int, fin: int) -> str | None:
    """«anio», «mes» o «periodo» (el total de un evento) si el texto que rodea a la cifra le da ese alcance temporal
    («al año», «mensual de», «en el evento»...)."""
    despues = _ALCANCE_DESPUES.match(texto, fin)
    antes = _ALCANCE_ANTES.search(texto[max(0, inicio - _VENTANA_DE_ALCANCE) : inicio])
    for coincidencia in (despues, antes):
        if coincidencia is not None:
            return "anio" if coincidencia.group("anio") else "mes" if coincidencia.group("mes") else "periodo"
    return None


def normalizar_texto(texto: str) -> str:
    """NFKC (dígitos de ancho completo, espacios raros) y sin invisibles que partan un número o una unidad."""
    return _INVISIBLES.sub("", unicodedata.normalize("NFKC", texto))


def extraer_cifras(texto: str) -> list[CifraExtraida]:
    """Cifras con unidad, en el orden en que aparecen en el texto (sin importar mayúsculas)."""
    texto = normalizar_texto(texto)
    encontradas: list[tuple[int, CifraExtraida]] = []
    for m in _PATRON_DESPUES.finditer(texto):
        familia, escala = _unidad_del_grupo(m)
        cifra = _armar(m.group(0), m.group("num"), m.group("mult"), familia, escala)
        encontradas.append((m.start(), replace(cifra, alcance=_alcance(texto, m.start(), m.end()))))
        unidad_escrita = m.group(0)[m.end("num") - m.start() :].strip().split()[-1]
        previa = _cifra_previa_de_un_rango(texto, m.start(), unidad_escrita, familia, escala)
        if previa is not None:
            encontradas.append(previa)
    for m in _PATRON_ANTES.finditer(texto):
        familia = _PREFIJOS[m.group("pre").lower().rstrip(".")]
        cifra = _armar(m.group(0).strip(), m.group("num"), m.group("mult"), familia, 1.0)
        encontradas.append((m.start(), replace(cifra, alcance=_alcance(texto, m.start(), m.end()))))
    return [cifra for _, cifra in sorted(encontradas, key=lambda par: par[0])]
