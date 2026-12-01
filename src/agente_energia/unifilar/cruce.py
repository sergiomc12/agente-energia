"""Cruce de los nombres del plano con los puntos de medición: tolerante a erratas, sin adivinar.

Un plano llama «TD-Q1» a lo que el medidor llama «Tablero TD-Q1 (Alumbrado Primer Piso)», y escribe «CHILLER1» donde
el medidor dice «Chiller 1». Se reconoce por tres niveles, de más a menos seguro: igual al escribirlo sin signos,
contenido como palabras completas dentro del nombre largo, y una sola letra confundida de las que de verdad se
confunden en un plano (I por 1, O por 0...). Una palabra genérica («ALUMBRADO») o el prefijo de un código («TGQ» dentro
de «TGQ-X1») no se emparejan por contenido: hace falta un código (con cifra o guion) que encaje entero. Si un nombre
del plano encaja con varios puntos no se elige: se informa como ambiguo; y si varios nombres reclaman el mismo punto
gana el de nivel más seguro, y si empatan se descartan todos.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from agente_energia.unifilar.texto import normalizar

MIN_COMPACTO = 3  # un nombre más corto («A1», «T») encajaría en demasiados puntos por contenido
MIN_APROXIMADO = 5  # y con una letra distinta, en todavía más
MAX_NOMBRES = 1000  # un plano real trae decenas; cruzar más sería ruido (o un plano hecho para colgar el análisis)
CONFUSIONES = frozenset(
    {
        ("I", "1"),
        ("1", "I"),
        ("L", "1"),
        ("1", "L"),
        ("O", "0"),
        ("0", "O"),
        ("S", "5"),
        ("5", "S"),
        ("B", "8"),
        ("8", "B"),
        ("Z", "2"),
        ("2", "Z"),
    }
)
NIVELES = ("exacto", "contenido", "aproximado")
_PALABRA = re.compile(r"[A-Z0-9]+(?:[-_][A-Z0-9]+)*")  # «TGQ-X1» es UNA palabra: un código no se parte por el guion


@dataclass(frozen=True)
class Cruce:
    pares: Mapping[str, str]  # nombre del plano -> punto de medición
    metodo: Mapping[str, str]  # nombre del plano -> «exacto», «contenido» o «aproximado»
    sin_pareja_plano: tuple[str, ...]
    sin_pareja_puntos: tuple[str, ...]
    ambiguos: tuple[str, ...]


@dataclass(frozen=True)
class _Punto:
    nombre: str
    compacto: str
    ventanas: frozenset[str]  # las palabras contiguas del nombre, pegadas: «Chiller 1» da «CHILLER», «1», «CHILLER1»
    palabras: tuple[str, ...] = ()


def _compacto(texto: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", normalizar(texto))


def _indexar(punto: str) -> _Punto:
    palabras = [_compacto(p) for p in _PALABRA.findall(normalizar(punto))]
    ventanas = frozenset("".join(palabras[i:j]) for i in range(len(palabras)) for j in range(i + 1, len(palabras) + 1))
    return _Punto(punto, _compacto(punto), ventanas, tuple(palabras))


def _posicion(compacto: str, punto: _Punto) -> tuple[int, int]:
    """(dónde empieza, cuántas palabras sobran) de la mejor ventana del punto que es igual al nombre."""
    mejores = [
        (i, len(punto.palabras) - (j - i))
        for i in range(len(punto.palabras))
        for j in range(i + 1, len(punto.palabras) + 1)
        if "".join(punto.palabras[i:j]) == compacto
    ]
    return min(mejores, default=(len(punto.palabras), len(punto.palabras)))


def _una_confusion(a: str, b: str) -> bool:
    """Mismo largo y una sola letra distinta, de las que se confunden en un plano."""
    if len(a) != len(b):
        return False
    distintas = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
    return len(distintas) == 1 and distintas[0] in CONFUSIONES


def _es_un_codigo(nombre: str) -> bool:
    """Con cifra o guion: «TD-Q1», «CHILLER1». Una palabra suelta («ALUMBRADO», «TGQ») es demasiado genérica."""
    return any(c.isdigit() or c in "-_" for c in normalizar(nombre))


def _nivel(nombre: str, compacto: str, punto: _Punto) -> str | None:
    if compacto == punto.compacto:
        return "exacto"
    if len(compacto) >= MIN_COMPACTO and compacto in punto.ventanas and _es_un_codigo(nombre):
        return "contenido"
    if len(compacto) >= MIN_APROXIMADO and any(_una_confusion(compacto, v) for v in punto.ventanas):
        return "aproximado"
    return None


def _candidatos(nombre: str, puntos: list[_Punto]) -> tuple[list[str], str | None]:
    """Los puntos que encajan con el nombre en el nivel más seguro que encuentre alguno."""
    compacto = _compacto(nombre)
    por_nivel: dict[str, list[_Punto]] = {n: [] for n in NIVELES}
    for punto in puntos:
        nivel = _nivel(nombre, compacto, punto)
        if nivel is not None:
            por_nivel[nivel].append(punto)
    for nivel in NIVELES:
        encajan = por_nivel[nivel]
        if encajan and nivel == "contenido":
            # «TG-X2» está dentro de «TG-X2 (TF-ZZ)» y de «SUBTD TG-X2 (TF-ZZ1)»: es el general el que EMPIEZA con él
            mejor = min(_posicion(compacto, p) for p in encajan)
            encajan = [p for p in encajan if _posicion(compacto, p) == mejor]
        if encajan:
            return [p.nombre for p in encajan], nivel
    return [], None


def _resolver_reclamos(elegidos: dict[str, tuple[str, str]]) -> tuple[dict[str, tuple[str, str]], list[str], list[str]]:
    """Cuando varios nombres reclaman el mismo punto gana el de nivel más seguro; si empatan, todos quedan ambiguos."""
    reclamados: dict[str, list[str]] = {}
    for nombre, (punto, _) in elegidos.items():
        reclamados.setdefault(punto, []).append(nombre)
    ganadores = dict(elegidos)
    perdedores: list[str] = []
    ambiguos: list[str] = []
    for nombres in reclamados.values():
        if len(nombres) == 1:
            continue
        mejor = min(NIVELES.index(elegidos[n][1]) for n in nombres)
        de_los_mejores = [n for n in nombres if NIVELES.index(elegidos[n][1]) == mejor]
        quedan = de_los_mejores if len(de_los_mejores) > 1 else []
        ambiguos += quedan
        perdedores += [n for n in nombres if n not in de_los_mejores]
        for nombre in nombres:
            if len(de_los_mejores) > 1 or nombre not in de_los_mejores:
                del ganadores[nombre]
    return ganadores, perdedores, ambiguos


def cruzar_nombres(nombres: Iterable[str], puntos: Iterable[str]) -> Cruce:
    lista_puntos = list(dict.fromkeys(puntos))
    indice = [_indexar(p) for p in lista_puntos]
    unicos = [n for n in dict.fromkeys(nombres) if _compacto(n)]
    elegidos: dict[str, tuple[str, str]] = {}
    ambiguos: list[str] = []
    sin_pareja: list[str] = list(unicos[MAX_NOMBRES:])
    for nombre in unicos[:MAX_NOMBRES]:
        candidatos, nivel = _candidatos(nombre, indice)
        if len(candidatos) == 1 and nivel is not None:
            elegidos[nombre] = (candidatos[0], nivel)
        elif candidatos:
            ambiguos.append(nombre)
        else:
            sin_pareja.append(nombre)
    ganadores, perdedores, empatados = _resolver_reclamos(elegidos)
    usados = {punto for punto, _ in ganadores.values()}
    return Cruce(
        pares=MappingProxyType({n: p for n, (p, _) in ganadores.items()}),
        metodo=MappingProxyType({n: m for n, (_, m) in ganadores.items()}),
        sin_pareja_plano=tuple(sin_pareja + perdedores),
        sin_pareja_puntos=tuple(p for p in lista_puntos if p not in usados),
        ambiguos=tuple(ambiguos + empatados),
    )
