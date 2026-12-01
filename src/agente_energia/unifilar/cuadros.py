"""Detección de cuadros de alimentadores en los textos de un plano, sin coordenadas escritas a mano.

Un cuadro de alimentadores es una tabla con una columna por tablero y una fila por magnitud (potencia total,
corriente, protección, largo, caída de tensión...). Se reconoce por sus **etiquetas de fila**, texto corto alineado a
la izquierda que casi siempre usa las mismas palabras, y no por dónde esté dibujado: cada tabla se mide con la altura
de SU propio texto como regla, así que sirve con cualquier unidad de dibujo y en cualquier lugar del plano. Cada hoja
del dibujo (el modelo, cada lámina de papel) se analiza por separado: sus coordenadas no se comparan entre sí.

Límites declarados: solo reconoce tablas con las etiquetas en la columna izquierda y un tablero por columna (la
disposición del plano de ejemplo); una tabla traspuesta, con una sola fila de cifras o con otras palabras en sus
etiquetas («Máx. Demanda», «Potencia (kW)») no se detecta. Lo que no se detecta no se inventa: el resultado simplemente
no lo incluye. Los topes de tamaño (`MAX_*`) protegen contra planos hechos para colgar el análisis.
"""

import math
import re
import statistics
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TypeVar

from agente_energia.errores import ErrorDatos
from agente_energia.unifilar.texto import TextoPlano, a_numero, limpiar_valor, nombre_seguro, normalizar

T = TypeVar("T")

ETIQUETAS = (  # (campo, patrón sobre la etiqueta normalizada); el orden resuelve las que se parecen
    (
        "potencia",
        re.compile(
            r"^(?:POT\.?|POTENCIA|P\.?)\s*(?:TOTAL|INSTALADA|INST\.?|CONECTADA|NOMINAL)"
            r"|^CARGA\s+(?:TOTAL|INSTALADA|CONECTADA|MAXIMA)|^C\.?I\.?\b"
        ),
    ),
    ("corriente", re.compile(r"^(?:CORRIENTE|I\.?\s?NOMINAL|INTENSIDAD)(?!.*(?:CORTO|ICC))")),
    ("proteccion", re.compile(r"^(?:PROTECCION|INTERRUPTOR|ITM)")),
    ("largo", re.compile(r"^(?:LARGO|LONGITUD)")),
    ("caida", re.compile(r"^(?:VP\b|CAIDA\s+DE\s+TENSION|DELTA\s+V|DV\b)")),
    ("indice", re.compile(r"^(?:ALIMENTADOR|ALIM\.?\s*N|ITEM|N[°º]?\s*DE\s+ALIMENTADOR)")),
    ("equipo", re.compile(r"^(?:EQUIPO|ALIMENTA\s+A|DESTINO)")),
    ("nombre", re.compile(r"^(?:TABLERO|DESCRIPCION|CIRCUITO|CARGA|DENOMINACION)\b")),
)
NUMERICOS = ("potencia", "corriente", "proteccion", "largo", "caida")
FUERTES = ("potencia", "corriente")  # sin una de estas dos no es un cuadro de cargas
CAMPOS_QUE_NO_SE_REPITEN = (*NUMERICOS, "nombre", "equipo", "indice")  # una segunda «POT. TOTAL» es OTRO cuadro

# Topes contra planos hechos para colgar el análisis (el plano de ejemplo: 4 cuadros, 33 columnas, ~6 700 textos)
MAX_ETIQUETAS = 3_000
MAX_CUADROS = 60
MAX_COLUMNAS_POR_CUADRO = 150

MAX_LARGO_ETIQUETA = 32  # una etiqueta de fila es corta; una frase de leyenda («TABLERO DE DISTRIBUCION ADOSADO...») no
MIN_ETIQUETAS = 3
SEPARACION_X_ETIQUETAS = 3.0  # veces la altura: etiquetas alineadas a la izquierda del mismo cuadro
SEPARACION_Y_CUADROS = 25.0  # veces la altura: más allá empieza otro cuadro apilado (entre etiquetas puede haber
# varias filas sin etiqueta conocida: cables, canalización...)
FRACCION_FILA = 0.45  # de la separación entre filas: lo que una celda puede desviarse de su fila...
ALTURAS_DE_TOLERANCIA_MAXIMA = (
    1.0  # ...sin pasar de esto (en alturas de texto): con filas sin etiqueta no se lee la vecina
)
FRACCION_COLUMNA = 0.5  # de la separación entre columnas: lo que una celda puede desviarse de su columna
CADENA_DE_COLUMNAS = 1.6  # veces la separación: una columna solo-con-nombre se une si está así de cerca de la anterior
ALTURAS_DE_SEPARACION_POR_DEFECTO = 10.0  # separación entre columnas si no hay con qué estimarla
ANCHO_LETRA = 0.6  # veces la altura: estima hasta dónde llega una etiqueta
BUSQUEDA_TITULO = 25.0  # veces la altura: hasta dónde se busca el título del tablero general (debajo; encima, la mitad)
MARGEN_DEL_TITULO = 6.0  # veces la altura: cuánto puede salirse el título del ancho de la tabla
MAX_LARGO_TITULO = 200
FILAS_DE_CABECERA = 6  # filas por encima de la primera fila con cifras donde se busca una cabecera sin etiqueta
MIN_HUECOS_PARA_CORTAR = 3  # con menos columnas no hay una separación «típica» con la que comparar
FACTOR_HUECO_ENORME = 3.0  # un hueco más de 3 veces la separación típica entre columnas termina la tabla
MIN_COLUMNAS_CON_CIFRAS = 2  # un cuadro de verdad tiene al menos dos columnas con una cifra
POTENCIA_MINIMA = 0.1  # kW (100 W); una cifra menor, negativa o infinita en la tabla no es una potencia...
POTENCIA_MAXIMA = 100_000.0  # ...ni una mayor que 100 MW
FACTOR_A_KW = {"W": 1e-3, "WATT": 1e-3, "WATTS": 1e-3, "KW": 1.0, "MW": 1e3}
_TITULO = re.compile(r"TABLERO\s+(?:EL[EÉ]CTRICO\s+)?(?P<n>[^()]{1,80}?)\s*(?:\(|$)", re.IGNORECASE)
_UNIDAD_DE_POTENCIA = re.compile(r"[(\[]\s*([A-Z]+)\s*[)\]]|\b(KW|MW|W|KVA|HP|CV)\s*$")


@dataclass(frozen=True)
class ColumnaCuadro:
    nombre: str
    potencia_kw: float | None = None
    corriente_a: float | None = None
    proteccion_a: float | None = None
    largo_m: float | None = None
    caida_tension_pct: float | None = None
    equipo: str | None = None

    @property
    def tiene_cifras(self) -> bool:
        return any(v is not None for v in (self.potencia_kw, self.corriente_a, self.proteccion_a))


@dataclass(frozen=True)
class CuadroAlimentadores:
    general: str | None  # tablero del que cuelgan las columnas, según el título del cuadro
    columnas: tuple[ColumnaCuadro, ...]
    avisos: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Etiqueta:
    texto: TextoPlano
    campo: str


@dataclass(frozen=True)
class _Cuadro:
    """Lo que se sabe de un cuadro antes de leer sus celdas: sus etiquetas, su escala y hasta dónde llega."""

    etiquetas: dict[str, _Etiqueta]
    x: float
    y_alto: float
    y_bajo: float
    altura: float
    paso: float
    x_limite: float

    @property
    def tolerancia(self) -> float:
        return min(FRACCION_FILA * self.paso, ALTURAS_DE_TOLERANCIA_MAXIMA * self.altura)

    @property
    def x_minimo_de_celdas(self) -> float:
        return self.x + SEPARACION_X_ETIQUETAS * self.altura


@dataclass(frozen=True)
class _Hoja:
    """Los textos de una hoja ordenados por y: buscar una fila no recorre todo el plano."""

    textos: tuple[TextoPlano, ...]
    ys: tuple[float, ...]

    @classmethod
    def de(cls, textos: Sequence[TextoPlano]) -> "_Hoja":
        ordenados = tuple(sorted(textos, key=lambda t: t.y))
        return cls(ordenados, tuple(t.y for t in ordenados))

    def entre(self, y_bajo: float, y_alto: float) -> list[TextoPlano]:
        return list(self.textos[bisect_left(self.ys, y_bajo) : bisect_right(self.ys, y_alto)])

    def fila(self, y: float, tolerancia: float, x_minimo: float, x_maximo: float) -> list[TextoPlano]:
        return [t for t in self.entre(y - tolerancia, y + tolerancia) if x_minimo < t.x < x_maximo]


def _es_titulo(valor: str) -> bool:
    """«TABLERO ELÉCTRICO TG-X1 (TIENDA)»: nombra un tablero (con cifra o guion), no es la etiqueta «TABLERO»."""
    coincide = _TITULO.search(limpiar_valor(valor)) if len(valor) <= MAX_LARGO_TITULO else None
    nombre = nombre_seguro(coincide.group("n")) if coincide else ""
    return bool(nombre) and any(c.isdigit() or c == "-" for c in nombre)


def _campo_de(valor: str) -> str | None:
    norm = normalizar(valor)
    if len(norm) > MAX_LARGO_ETIQUETA or _es_titulo(valor):
        return None
    return next((campo for campo, patron in ETIQUETAS if patron.search(norm)), None)


def _cortar(items: list[T], hay_corte: Callable[[T, T], bool]) -> list[list[T]]:
    grupos: list[list[T]] = [[items[0]]]
    for previo, actual in zip(items, items[1:], strict=False):
        if hay_corte(previo, actual):
            grupos.append([])
        grupos[-1].append(actual)
    return grupos


def _escala(a: _Etiqueta, b: _Etiqueta) -> float:
    return min(a.texto.altura, b.texto.altura) if min(a.texto.altura, b.texto.altura) > 0 else 1.0


def _cortar_hacia_abajo(columna: list[_Etiqueta]) -> list[list[_Etiqueta]]:
    """Una columna de etiquetas de arriba abajo, cortada por un salto grande o porque se repite un campo."""
    grupos: list[list[_Etiqueta]] = []
    for etiqueta in columna:
        actual = grupos[-1] if grupos else None
        salta = actual is not None and actual[-1].texto.y - etiqueta.texto.y > SEPARACION_Y_CUADROS * _escala(
            actual[-1], etiqueta
        )
        repite = actual is not None and any(
            e.campo == etiqueta.campo and e.campo in CAMPOS_QUE_NO_SE_REPITEN for e in actual
        )
        if actual is None or salta or repite:
            grupos.append([])
        grupos[-1].append(etiqueta)
    return grupos


def _agrupar(etiquetas: list[_Etiqueta]) -> list[list[_Etiqueta]]:
    """Etiquetas alineadas a la izquierda y seguidas hacia abajo: cada grupo es la columna de etiquetas de un cuadro."""
    por_x = _cortar(
        sorted(etiquetas, key=lambda e: e.texto.x),
        lambda a, b: b.texto.x - a.texto.x > SEPARACION_X_ETIQUETAS * _escala(a, b),
    )
    cuadros: list[list[_Etiqueta]] = []
    for columna in por_x:
        cuadros += _cortar_hacia_abajo(sorted(columna, key=lambda e: -e.texto.y))
    return cuadros


def _es_cuadro(grupo: list[_Etiqueta]) -> bool:
    campos = {e.campo for e in grupo}
    numericos = campos & set(NUMERICOS)
    return len(grupo) >= MIN_ETIQUETAS and bool(campos & set(FUERTES)) and len(numericos) >= 2


def _preparar(grupos: list[list[_Etiqueta]]) -> list[_Cuadro]:
    base = []
    for grupo in grupos:
        etiquetas: dict[str, _Etiqueta] = {}
        for etiqueta in sorted(grupo, key=lambda e: -e.texto.y):
            etiquetas.setdefault(etiqueta.campo, etiqueta)
        ys = sorted({e.texto.y for e in etiquetas.values()}, reverse=True)
        alturas = [e.texto.altura for e in grupo if e.texto.altura > 0]
        altura = statistics.median(alturas) if alturas else 1.0
        pasos = [a - b for a, b in zip(ys, ys[1:], strict=False) if a - b > 0]
        paso = statistics.median(pasos) if pasos else 3.0 * altura
        base.append((etiquetas, statistics.median(e.texto.x for e in grupo), ys[0], ys[-1], altura, paso))
    cuadros = []
    for etiquetas, x, alto, bajo, altura, paso in base:
        vecinos = [x2 for _, x2, alto2, bajo2, _, _ in base if x2 > x and bajo2 <= alto and alto2 >= bajo]
        cuadros.append(_Cuadro(etiquetas, x, alto, bajo, altura, paso, min(vecinos, default=float("inf"))))
    return cuadros


def _centros_de_fila(xs: list[float]) -> list[float]:
    """Una posición por columna a partir de las x de UNA fila (cada columna aporta una celda, o fragmentos de un nombre
    en dos líneas). El hueco típico es la mediana; un hueco enorme corta la tabla (celdas sueltas de otra lámina a la
    misma altura, muy a la derecha, no son columnas) y dos celdas más cerca que media columna son la misma."""
    ordenados = sorted(xs)
    if len(ordenados) < 2:
        return ordenados
    huecos = [b - a for a, b in zip(ordenados, ordenados[1:], strict=False)]
    tipico = statistics.median(huecos)
    if len(huecos) >= MIN_HUECOS_PARA_CORTAR:
        corte = next((i for i, h in enumerate(huecos) if h > FACTOR_HUECO_ENORME * tipico), None)
        if corte is not None:
            ordenados = ordenados[: corte + 1]
    grupos = _cortar(ordenados, lambda a, b: b - a > FRACCION_COLUMNA * tipico)
    return [statistics.median(g) for g in grupos]


def _centros_numericos(filas: dict[str, list[TextoPlano]], cuadro: _Cuadro) -> list[float]:
    """Una posición por columna con cifras. Salen de la fila numérica con más cifras (una celda por columna, sin
    desorden dentro de una columna); las columnas que esa fila no tiene pero otra sí se suman después."""
    por_fila = {
        campo: [
            t.x
            for t in filas[campo]
            if a_numero(t.valor) is not None
            and t.x > cuadro.x + ANCHO_LETRA * cuadro.altura * len(cuadro.etiquetas[campo].texto.valor)
        ]
        for campo in NUMERICOS
        if campo in cuadro.etiquetas
    }
    mejor = max(por_fila.values(), key=len, default=[])
    centros = _centros_de_fila(mejor)
    if not centros:
        return []
    separacion = _separacion(centros, [], cuadro)
    maxima = FRACCION_COLUMNA * separacion
    sueltas = sorted(
        x
        for xs in por_fila.values()
        for x in xs
        if min(abs(x - c) for c in centros) > maxima
        and centros[0] - CADENA_DE_COLUMNAS * separacion <= x
        and x <= centros[-1] + CADENA_DE_COLUMNAS * separacion
    )
    extras = [statistics.median(g) for g in _cortar(sueltas, lambda a, b: b - a > maxima)] if sueltas else []
    return sorted([*centros, *extras])


def _separacion(centros: list[float], centros_de_nombres: list[float], cuadro: _Cuadro) -> float:
    """Separación típica entre columnas: la menor de la que dan las cifras y la que dan los nombres (una columna del
    medio sin cifras duplicaría la primera, pero no la segunda)."""
    candidatas = [
        statistics.median([b - a for a, b in zip(xs, xs[1:], strict=False)])
        for xs in (sorted(centros), sorted(centros_de_nombres))
        if len(xs) >= 2
    ]
    return min(candidatas) if candidatas else ALTURAS_DE_SEPARACION_POR_DEFECTO * cuadro.altura


def _unir_columnas(centros: list[float], centros_de_nombres: list[float], separacion: float) -> list[float]:
    """Suma las columnas que tienen nombre pero ninguna cifra (una reserva): las de en medio siempre; las de los
    bordes, mientras vayan seguidas de la tabla (así un texto lejano a la misma altura no cuenta)."""
    maxima, alcance = FRACCION_COLUMNA * separacion, CADENA_DE_COLUMNAS * separacion
    unidos = sorted(centros)
    for x in centros_de_nombres:
        if unidos[0] <= x <= unidos[-1] and min(abs(x - c) for c in unidos) > maxima:
            unidos.append(x)
    unidos.sort()
    for x in sorted(g for g in centros_de_nombres if g > unidos[-1] + maxima):
        if x - unidos[-1] <= alcance:
            unidos.append(x)
    for x in sorted((g for g in centros_de_nombres if g < unidos[0] - maxima), reverse=True):
        if unidos[0] - x <= alcance:
            unidos.insert(0, x)
    return unidos


def _asignar(celdas: list[TextoPlano], centros: list[float], maxima: float) -> dict[int, list[TextoPlano]]:
    """Cada celda a la columna de centro más cercano (una sola vez, por búsqueda binaria), si no se desvía demasiado."""
    por_columna: dict[int, list[TextoPlano]] = {}
    for t in celdas:
        i = bisect_left(centros, t.x)
        candidatos = [j for j in (i - 1, i) if 0 <= j < len(centros)]
        j = min(candidatos, key=lambda k: abs(centros[k] - t.x))
        if abs(centros[j] - t.x) <= maxima:
            por_columna.setdefault(j, []).append(t)
    return por_columna


def _texto(celdas: list[TextoPlano]) -> str:
    return " ".join(limpiar_valor(t.valor) for t in sorted(celdas, key=lambda t: (-round(t.y, 1), t.x)))


def _numero(celdas: list[TextoPlano], y: float, x: float) -> float | None:
    """El número de la celda: el más cercano a la fila (y luego a la columna) entre los que son un número."""
    for t in sorted(celdas, key=lambda t: (abs(t.y - y), abs(t.x - x))):
        valor = a_numero(t.valor)
        if valor is not None:
            return valor
    return None


def _banda_inferida(hoja: _Hoja, cuadro: _Cuadro, centros: list[float], maxima: float) -> list[TextoPlano]:
    """Cabecera de un cuadro sin etiqueta «TABLERO»: la fila de textos con letras, encima de la primera fila con cifras,
    que cubre más columnas (las filas de guiones o de números sueltos no cuentan)."""
    y_cifras = max(e.texto.y for campo, e in cuadro.etiquetas.items() if campo in NUMERICOS)
    candidatos = [
        t
        for t in hoja.entre(y_cifras, y_cifras + FILAS_DE_CABECERA * cuadro.paso)
        if t.y > y_cifras
        and a_numero(t.valor) is None
        and any(c.isalpha() for c in t.valor)
        and cuadro.x < t.x < cuadro.x_limite
        and min(abs(c - t.x) for c in centros) <= maxima
    ]
    if not candidatos:
        return []
    bandas = _cortar(sorted(candidatos, key=lambda t: -t.y), lambda a, b: a.y - b.y > cuadro.tolerancia)

    def cubiertas(banda: list[TextoPlano]) -> int:
        return len(_asignar(banda, centros, maxima))

    mejor = max(bandas, key=cubiertas)
    return mejor if cubiertas(mejor) >= MIN_COLUMNAS_CON_CIFRAS else []


def _titulo_general(hoja: _Hoja, cuadro: _Cuadro, x_derecho: float) -> str | None:
    """El tablero del que cuelga el cuadro: «TABLERO ELÉCTRICO <nombre>» justo debajo de la tabla; solo si no hay
    ninguno debajo se mira encima (un título de la lámina de arriba no puede ganarle al de esta tabla)."""
    margen = MARGEN_DEL_TITULO * cuadro.altura
    alcance = BUSQUEDA_TITULO * cuadro.altura
    debajo: list[tuple[float, str]] = []
    encima: list[tuple[float, str]] = []
    for t in hoja.entre(cuadro.y_bajo - alcance, cuadro.y_alto + alcance / 2):
        if not cuadro.x - margen <= t.x <= x_derecho + margen or len(t.valor) > MAX_LARGO_TITULO:
            continue
        coincide = _TITULO.search(limpiar_valor(t.valor))
        nombre = nombre_seguro(coincide.group("n")) if coincide else ""
        if not nombre:
            continue
        if 0 < cuadro.y_bajo - t.y <= alcance:
            debajo.append((cuadro.y_bajo - t.y, nombre))
        elif 0 < t.y - cuadro.y_alto <= alcance / 2:
            encima.append((t.y - cuadro.y_alto, nombre))
    elegidos = debajo or encima
    return min(elegidos)[1] if elegidos else None


def _factor_de_potencia(etiqueta: _Etiqueta | None) -> tuple[float | None, str | None]:
    """(factor a kW, aviso) según la unidad que declara la etiqueta de la fila de potencia. Una unidad que no es de
    potencia activa (kVA, HP) no se convierte: dejaría una cifra mal en silencio."""
    if etiqueta is None:
        return 1.0, None
    coincide = _UNIDAD_DE_POTENCIA.search(normalizar(etiqueta.texto.valor))
    unidad = (coincide.group(1) or coincide.group(2)) if coincide else None
    if unidad is None:
        return 1.0, "La fila de potencia no declara su unidad: se supuso kW."
    if unidad in FACTOR_A_KW:
        return FACTOR_A_KW[unidad], None
    return None, f"La fila de potencia está en {unidad}, que no es potencia activa: no se usó."


def _plausible(valor: float | None) -> float | None:
    return valor if valor is not None and math.isfinite(valor) and POTENCIA_MINIMA <= valor <= POTENCIA_MAXIMA else None


def _columna(
    nombre: str, equipo: str, celdas: dict[str, list[TextoPlano]], x: float, factor: float | None, cuadro: _Cuadro
):
    def valor(campo: str) -> float | None:
        etiqueta = cuadro.etiquetas.get(campo)
        return _numero(celdas.get(campo, []), etiqueta.texto.y, x) if etiqueta else None

    potencia = valor("potencia")
    potencia = None if potencia is None or factor is None else potencia * factor
    crudos = (potencia, valor("corriente"), valor("proteccion"))
    limpios = tuple(_plausible(v) for v in crudos)
    fuera_de_rango = sum(c is not None and lim is None for c, lim in zip(crudos, limpios, strict=True))
    columna = ColumnaCuadro(
        nombre=nombre,
        potencia_kw=limpios[0],
        corriente_a=limpios[1],
        proteccion_a=limpios[2],
        largo_m=valor("largo"),
        caida_tension_pct=valor("caida"),
        equipo=equipo or None,
    )
    return columna, fuera_de_rango


def _avisos(
    general: str | None, columnas: list[ColumnaCuadro], sin_nombre: int, fuera_de_rango: int, unidad: str | None
) -> tuple[str, ...]:
    avisos = []
    if general is None:
        nombres = ", ".join(f"«{c.nombre}»" for c in columnas[:4])
        avisos.append(f"No se supo de qué tablero cuelgan los alimentadores del cuadro con columnas {nombres}.")
    if sin_nombre:
        avisos.append(f"{sin_nombre} columna(s) de un cuadro no tienen nombre legible y se omitieron.")
    if fuera_de_rango:
        avisos.append(
            f"{fuera_de_rango} cifra(s) de un cuadro están fuera de lo posible (negativas, cero o enormes) y no se "
            "usaron."
        )
    if unidad:
        avisos.append(unidad)
    return tuple(avisos)


def _descartado(motivo: str) -> CuadroAlimentadores:
    return CuadroAlimentadores(None, (), (motivo,))


def _armar(hoja: _Hoja, cuadro: _Cuadro) -> CuadroAlimentadores | None:
    filas = {
        campo: hoja.fila(e.texto.y, cuadro.tolerancia, cuadro.x_minimo_de_celdas, cuadro.x_limite)
        for campo, e in cuadro.etiquetas.items()
    }
    centros = _centros_numericos(filas, cuadro)
    if not centros:
        return None
    if len(centros) > MAX_COLUMNAS_POR_CUADRO:
        return _descartado(
            f"Un cuadro con más de {MAX_COLUMNAS_POR_CUADRO} columnas no se leyó: no parece una tabla real."
        )
    previa = _separacion(centros, [], cuadro)
    nombres = (
        filas["nombre"] if "nombre" in filas else _banda_inferida(hoja, cuadro, centros, FRACCION_COLUMNA * previa)
    )
    centros_de_nombres = _centros_de_fila([t.x for t in nombres])
    separacion = _separacion(centros, centros_de_nombres, cuadro)
    centros = _unir_columnas(centros, centros_de_nombres, separacion)
    maxima = FRACCION_COLUMNA * separacion
    por_campo = {campo: _asignar(celdas, centros, maxima) for campo, celdas in filas.items()}
    nombres_por_columna = _asignar(nombres, centros, maxima)
    factor, aviso_de_unidad = _factor_de_potencia(cuadro.etiquetas.get("potencia"))
    columnas: list[ColumnaCuadro] = []
    sin_nombre = fuera_de_rango = 0
    for j, x in enumerate(centros):
        nombre = nombre_seguro(_texto(nombres_por_columna.get(j, [])))
        equipo = nombre_seguro(_texto(por_campo.get("equipo", {}).get(j, [])))
        if not (nombre or equipo):
            sin_nombre += 1
            continue
        celdas = {campo: por_columna.get(j, []) for campo, por_columna in por_campo.items()}
        columna, fuera = _columna(nombre or equipo, equipo, celdas, x, factor, cuadro)
        columnas.append(columna)
        fuera_de_rango += fuera
    if sum(c.tiene_cifras for c in columnas) < MIN_COLUMNAS_CON_CIFRAS:
        return None
    general = _titulo_general(hoja, cuadro, max(centros))
    return CuadroAlimentadores(
        general, tuple(columnas), _avisos(general, columnas, sin_nombre, fuera_de_rango, aviso_de_unidad)
    )


def _detectar_en_hoja(textos: Sequence[TextoPlano]) -> list[CuadroAlimentadores]:
    etiquetas = [_Etiqueta(t, campo) for t in textos if (campo := _campo_de(t.valor)) is not None]
    if not etiquetas:
        return []
    grupos = [g for g in _agrupar(etiquetas) if _es_cuadro(g)]
    if len(grupos) > MAX_CUADROS:
        raise ErrorDatos(
            f"ERROR: el plano trae demasiados cuadros candidatos (más de {MAX_CUADROS}).\n"
            "WHY: un dibujo así no es un unifilar y analizarlo agotaría el tiempo.\n"
            "FIX: exportar solo las láminas del unifilar a un DXF más chico."
        )
    hoja = _Hoja.de(textos)
    resultados = (_armar(hoja, c) for c in _preparar(grupos))
    return [c for c in resultados if c is not None]


def detectar_cuadros(textos: Sequence[TextoPlano]) -> tuple[CuadroAlimentadores, ...]:
    """Los cuadros de alimentadores que el plano deja reconocer; los que no se reconocen no aparecen. Un cuadro
    descartado por no parecer una tabla real aparece sin columnas y con su aviso."""
    por_hoja: dict[str, list[TextoPlano]] = {}
    for t in textos:
        por_hoja.setdefault(t.espacio, []).append(t)
    cuadros: list[CuadroAlimentadores] = []
    etiquetas_vistas = 0
    for de_la_hoja in por_hoja.values():
        etiquetas_vistas += sum(_campo_de(t.valor) is not None for t in de_la_hoja)
        if etiquetas_vistas > MAX_ETIQUETAS:
            raise ErrorDatos(
                f"ERROR: el plano trae demasiadas etiquetas de tabla (más de {MAX_ETIQUETAS}).\n"
                "WHY: un dibujo así no es un unifilar y analizarlo agotaría el tiempo.\n"
                "FIX: exportar solo las láminas del unifilar a un DXF más chico."
            )
        cuadros += _detectar_en_hoja(de_la_hoja)
    return tuple(cuadros)
