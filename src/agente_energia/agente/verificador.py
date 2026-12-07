"""Verificador determinista de cifras: toda cifra con unidad del informe debe poder rastrearse a lo que una
herramienta devolvió (o a la pregunta del usuario). El modelo no calcula: una suma, un promedio o un porcentaje
hechos por el modelo no aparecen en ninguna herramienta y se marcan.

Cómo se decide que una cifra está respaldada (la garantía central del proyecto, por eso es estricta):
- Las fuentes son las hojas numéricas de lo que el modelo VIO (el JSON de la herramienta, sin lo recortado), cada
  una con la familia de unidad que dice su clave («kwh_en_punta» es energía, «soles_mes» soles) y heredada de su
  clave padre. Un número sin unidad conocida (una fecha, un conteo, el «600A» de un aparato) no respalda nada.
  También valen las cifras con unidad que traiga un texto de la herramienta y las de la pregunta del usuario.
- Una cifra solo se respalda con una fuente de su misma familia y con el mismo valor al redondearlo como se
  escribió: «17,4 kW» respalda 17,4382, «1100 kWh» no respalda 1090. Sin holguras relativas.
- Se revisan solo las cifras con unidad: fechas, años y conteos no son afirmaciones sobre el consumo.
Además, todo hallazgo de gravedad alta que viera el modelo debe aparecer nombrado en el informe.
"""

import json
import re
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from agente_energia.agente.cifras import CifraExtraida, extraer_cifras, valores_posibles

__all__ = [
    "Cifra",
    "CifraExtraida",
    "ResultadoVerificacion",
    "extraer_cifras",
    "valores_posibles",
    "verificar_cifras",
]

_EPSILON_RELATIVO = 1e-9
# Herramientas cuyo TEXTO viene de un archivo ajeno (nombres de un plano, líneas de un recibo): sus cifras
# escritas no son fuente,
# porque un nombre como «Ahorro S/ 99999 al año» no puede dar respaldo. Sus campos numéricos sí valen.
# `resumen_del_local` incluye monedas, nombres de archivo y avisos de carga que vienen de los recibos y del plano
# `resumen_de_recibos` es ese mismo resumen cuando los recibos se adjuntan a un local con mediciones.
HERRAMIENTAS_CON_TEXTO_AJENO = frozenset(
    {"topologia_del_local", "revision_de_recibos", "resumen_del_local", "resumen_de_recibos", "consultar_otro_local"}
)
# El alcance «evento» solo se exige a lo que se suma (dinero, energía): una potencia o un porcentaje no son
# «del evento» ni «del mes» en el mismo sentido.
FAMILIAS_ADITIVAS = frozenset({"soles", "dolares", "energia", "reactiva"})
MAX_CHARS_INFORME = 30_000  # un informe mucho más largo es una repetición sin fin, no un informe: no se verifica
_CLAVES_DE_UNIDAD = (
    ({"soles", "pen", "monto", "importe", "costo", "igv"}, "soles", 1.0),
    ({"usd", "dolares"}, "dolares", 1.0),
    ({"kwh"}, "energia", 1.0),
    ({"mwh"}, "energia", 1e3),
    ({"kvarh"}, "reactiva", 1.0),
    ({"kvar"}, "potencia_reactiva", 1.0),
    ({"kva"}, "aparente", 1.0),
    ({"kw"}, "potencia", 1.0),
    ({"mw"}, "potencia", 1e3),
    ({"pct", "porcentaje", "fraccion", "prima", "proporcion", "tasa"}, "porcentaje", 1.0),
)
_PALABRAS_DE_ALCANCE = (
    ({"anio", "anual", "anuales"}, "anio"),
    ({"mes", "meses", "mensual", "mensuales"}, "mes"),
    ({"evento", "periodo"}, "periodo"),  # el total de un evento o del periodo: no es ni mensual ni anual
)
_ETIQUETA_DE_ALCANCE = {"anio": "anual (al año)", "mes": "mensual (al mes)", "periodo": "del evento o del periodo"}
_MARCAS_DE_MARKDOWN = re.compile(r"[*_~`]")


@dataclass(frozen=True)
class Cifra:
    texto: str
    unidad: str
    respaldada: bool
    fuente: str | None
    paso: int | None = None  # número del paso de la traza que la respalda (None si viene de la pregunta)
    motivo: str | None = None  # por qué no se respalda, si el valor existe pero con otro alcance


@dataclass(frozen=True)
class ResultadoVerificacion:
    cifras: tuple[Cifra, ...]
    sin_respaldo: tuple[Cifra, ...]
    omitidos: tuple[str, ...] = ()  # puntos con un hallazgo grave que el informe no nombra
    demasiado_largo: bool = False  # el informe supera MAX_CHARS_INFORME y no se verificó

    @property
    def aprobado(self) -> bool:
        return not self.sin_respaldo and not self.omitidos and not self.demasiado_largo

    @property
    def hay_cifras(self) -> bool:
        return bool(self.cifras)


@dataclass(frozen=True)
class _Fuente:
    valor: float  # en la unidad base de su familia
    nombre: str
    paso: int | None
    alcances: frozenset[str] = frozenset()  # año o mes si su clave (o su texto) lo dice; vacío = sin alcance
    de_texto: bool = False  # la cifra salió de dentro de un texto y no de un campo numérico con su clave


# --- fuentes ------------------------------------------------------------------------------------------------------


def _unidad_de_clave(clave: str) -> tuple[str, float] | None:
    palabras = set(re.split(r"[^a-z0-9]+", clave.lower()))
    for claves, familia, escala in _CLAVES_DE_UNIDAD:
        if palabras & claves:
            return familia, escala
    return None


def _contenido_visible(paso) -> object:
    """Lo que el modelo vio: el JSON de la herramienta tal cual se le mostró (ya sin lo recortado)."""
    if not paso.ok:
        return None
    try:
        return json.loads(paso.texto)
    except (ValueError, TypeError):
        return paso.contenido


def _alcances_de_claves(claves: tuple[str, ...]) -> frozenset[str]:
    palabras = {p for clave in claves for p in re.split(r"[^a-z0-9]+", clave.lower())}
    return frozenset(alcance for conjunto, alcance in _PALABRAS_DE_ALCANCE if palabras & conjunto)


def _hojas(nodo, unidad: tuple[str, float] | None, claves: tuple[str, ...] = (), con_texto: bool = True):
    """(valor en unidad base, familia, alcances, de_texto) de cada hoja numérica con unidad, y de las cifras de
    sus textos (si `con_texto`)."""
    if isinstance(nodo, dict):
        for clave, valor in nodo.items():
            yield from _hojas(valor, _unidad_de_clave(str(clave)) or unidad, (*claves, str(clave)), con_texto)
    elif isinstance(nodo, (list, tuple)):
        for elemento in nodo:
            yield from _hojas(elemento, unidad, claves, con_texto)
    elif isinstance(nodo, str):
        for cifra in extraer_cifras(nodo) if con_texto else ():
            alcances = frozenset({cifra.alcance}) if cifra.alcance else frozenset()
            for valor in cifra.valores:
                yield abs(valor) * cifra.escala, cifra.unidad, alcances, True
    elif isinstance(nodo, (int, float)) and not isinstance(nodo, bool) and unidad is not None:
        familia, escala = unidad
        magnitud = abs(float(nodo)) * escala
        alcances = _alcances_de_claves(claves)
        yield magnitud, familia, alcances, False
        if familia == "porcentaje" and magnitud <= 1:  # una fracción (0,22) también se escribe «22 %»
            yield magnitud * 100, familia, alcances, False


def _fuentes_por_familia(traza: Sequence, pregunta: str) -> dict[str, list[_Fuente]]:
    fuentes: dict[str, list[_Fuente]] = {}
    for paso in traza:
        nombre = f"{paso.herramienta} (paso {paso.indice})"
        con_texto = paso.herramienta not in HERRAMIENTAS_CON_TEXTO_AJENO
        for valor, familia, alcances, de_texto in _hojas(_contenido_visible(paso), None, con_texto=con_texto):
            fuentes.setdefault(familia, []).append(_Fuente(valor, nombre, paso.indice, alcances, de_texto))
    for cifra in extraer_cifras(pregunta):
        for valor in cifra.valores:
            fuentes.setdefault(cifra.unidad, []).append(_Fuente(abs(valor) * cifra.escala, "pregunta", None))
    return fuentes


def _lectura_que_coincide(cifra: CifraExtraida, fuente: _Fuente) -> int | None:
    """Índice de la primera lectura del número escrito que iguala a la fuente, al redondeo con que se escribió."""
    for i, (valor, tolerancia) in enumerate(zip(cifra.valores, cifra.tolerancias, strict=True)):
        objetivo, margen = abs(valor) * cifra.escala, tolerancia * cifra.escala
        if abs(objetivo - fuente.valor) <= margen + _EPSILON_RELATIVO * max(1.0, fuente.valor):
            return i
    return None


def _respaldo(cifra: CifraExtraida, fuentes: dict[str, list[_Fuente]]) -> tuple[_Fuente | None, _Fuente | None]:
    """(fuente que respalda la cifra, fuente con ese valor pero de otro alcance temporal si solo hay de esas).

    Entre las fuentes que coinciden se prefiere la de la lectura más probable del número (la primera). Después:
    «al año» exige una fuente anual: el mismo número de otro alcance (mes, evento) no lo respalda. Una fuente SIN
    alcance respalda cualquier alcance si es un campo con su clave (una clave neutra como `monto_soles`: se documentó
    así), pero una cifra suelta dentro de un TEXTO solo si ninguna otra fuente del mismo valor declara un alcance: si el
    mismo número figura como total de un evento en un campo estructurado y, repetido sin alcance, dentro de una frase
    (`frase_de_ahorro`), el campo manda. Sin esa regla «3.520 soles al año» pasaba siendo el total de un evento.
    """
    ordenadas = sorted(
        ((i, f) for f in fuentes.get(cifra.unidad, ()) if (i := _lectura_que_coincide(cifra, f)) is not None),
        key=lambda par: par[0],
    )
    coinciden = [f for _, f in ordenadas]
    if not coinciden:
        return None, None
    alcance = None if cifra.alcance == "periodo" and cifra.unidad not in FAMILIAS_ADITIVAS else cifra.alcance
    if alcance is None:
        return coinciden[0], None
    compatible = next((f for f in coinciden if alcance in f.alcances), None)
    if compatible is not None:
        return compatible, None
    neutra_de_clave = next((f for f in coinciden if not f.alcances and not f.de_texto), None)
    if neutra_de_clave is not None:
        return neutra_de_clave, None
    con_alcance = next((f for f in coinciden if f.alcances), None)
    if con_alcance is not None:
        return None, con_alcance
    return coinciden[0], None


def _motivo_de_alcance(cifra: CifraExtraida, fuente: _Fuente | None) -> str | None:
    if fuente is None or cifra.alcance is None:
        return None
    de_la_fuente = " o ".join(_ETIQUETA_DE_ALCANCE[a] for a in sorted(fuente.alcances))
    return (
        f"ese valor figura en {fuente.nombre} pero como cifra {de_la_fuente}, "
        f"no {_ETIQUETA_DE_ALCANCE[cifra.alcance]}: "
        "usa la cifra que sí tiene ese alcance o presenta esta con el suyo"
    )


# --- hallazgos graves omitidos ------------------------------------------------------------------------------------


def _normalizar(texto: str) -> str:
    sin_tildes = "".join(c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c))
    return " ".join(_MARCAS_DE_MARKDOWN.sub(" ", sin_tildes.lower()).split())


def _puntos(nodo, solo_graves: bool) -> Iterator[str]:
    if isinstance(nodo, dict):
        grave = nodo.get("severidad") == "alta"
        if isinstance(nodo.get("punto"), str) and (grave or not solo_graves):
            yield nodo["punto"]
        for valor in nodo.values():
            yield from _puntos(valor, solo_graves)
    elif isinstance(nodo, (list, tuple)):
        for elemento in nodo:
            yield from _puntos(elemento, solo_graves)


def _sin_repetidos(nombres) -> list[str]:
    vistos: list[str] = []
    for nombre in nombres:
        if nombre not in vistos:
            vistos.append(nombre)
    return vistos


def _nombra(texto_normalizado: str, punto: str, todos: list[str]) -> bool:
    """El punto aparece con su nombre completo. Se descuentan antes los puntos de nombre más largo que lo contienen:
    «S1 Chiller 2» no menciona a «S1 Chiller», y «T-12» tampoco a «T-1»."""
    objetivo = _normalizar(punto)
    texto = texto_normalizado
    for otro in sorted((_normalizar(t) for t in todos), key=len, reverse=True):
        if otro != objetivo and objetivo in otro:
            texto = texto.replace(otro, " ")
    patron = rf"(?<![\w-]){re.escape(objetivo)}(?![\w-])"
    return re.search(patron, texto) is not None


def _hallazgos_graves_omitidos(texto: str, traza: Sequence) -> tuple[str, ...]:
    visibles = [_contenido_visible(p) for p in traza]
    graves = _sin_repetidos(p for v in visibles for p in _puntos(v, solo_graves=True))
    todos = _sin_repetidos(p for v in visibles for p in _puntos(v, solo_graves=False))
    normalizado = _normalizar(texto)
    return tuple(p for p in graves if not _nombra(normalizado, p, todos))


def verificar_cifras(
    texto: str, traza: Sequence, pregunta: str = "", exigir_graves: bool = True
) -> ResultadoVerificacion:
    """Comprueba cada cifra con unidad de `texto` contra lo que vieron las herramientas que terminaron bien.

    `exigir_graves=False` es para una respuesta de conversación: contesta una pregunta, no es el informe del local,
    así que no se le exige nombrar todos los hallazgos graves. Las cifras se comprueban igual."""
    if len(texto) > MAX_CHARS_INFORME:
        return ResultadoVerificacion(cifras=(), sin_respaldo=(), omitidos=(), demasiado_largo=True)
    fuentes = _fuentes_por_familia(traza, pregunta)
    cifras = []
    for extraida in extraer_cifras(texto):
        fuente, de_otro_alcance = _respaldo(extraida, fuentes)
        cifras.append(
            Cifra(
                extraida.texto,
                extraida.unidad,
                fuente is not None,
                fuente.nombre if fuente else None,
                fuente.paso if fuente else None,
                _motivo_de_alcance(extraida, de_otro_alcance),
            )
        )
    return ResultadoVerificacion(
        cifras=tuple(cifras),
        sin_respaldo=tuple(c for c in cifras if not c.respaldada),
        omitidos=_hallazgos_graves_omitidos(texto, traza) if exigir_graves else (),
    )
