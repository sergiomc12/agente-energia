"""Verificación de citas: cada cifra, unidad y moneda del recibo extraído debe aparecer en el texto fuente.

Un modelo de lenguaje puede «inventar» una cifra o calcularla (sumar, convertir MWh a kWh) en lugar de copiarla.
Aquí se comprueba, con código, que cada número del resultado figura en el texto del recibo, aceptando los dos
formatos de separadores (`1,234.56` y `1.234,56`), y que cada unidad y cada moneda también figuran (una cifra
copiada con la unidad cambiada de kWh a MWh daría un error de 1000 veces con todas las cifras «citadas»). Es una
red de seguridad contra datos que no están en el documento, no una garantía de que cada uno esté en el campo
correcto.

Limitaciones conocidas:
- Se compara el valor absoluto: un signo menos o un paréntesis contable no cambian la cita.
- Un token con tres cifras tras el separador (`148.250`) es ambiguo (¿148,25 o 148 250?): se resuelve con la
  convención del documento (`convencion_decimal`) y, si el texto no la delata, se aceptan ambas lecturas.
- Una cifra, unidad o moneda «prestada» de otra parte del texto que coincida por casualidad se da por citada.
- Los miles con espacio o NBSP (`1 234,56`) se aceptan además de las cifras sueltas; el apóstrofo (`1'234.56`) no.
- Las fechas se reconocen con año de cuatro cifras (`01.04.2025`, `2025-04-01`); con dos cifras no.
- El mes se da por citado si figura su nombre o una fecha en cualquier parte del texto: no se comprueba que sea el
  del consumo y no el de emisión o vencimiento.
"""

import re
import unicodedata
from collections import Counter
from collections.abc import Iterator
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from agente_energia.recibos.esquema import ALIAS_DE_MONEDA, Recibo

_NUMERO = re.compile(r"\d+(?:[.,]\d+)*")
_MILES_CON_ESPACIO = re.compile(r"(?<!\d)\d{1,3}(?:[   ]\d{3})+(?:[.,]\d+)?(?!\d)")
_FECHA = re.compile(
    r"(?<!\d)(\d{1,2})[./-](\d{1,2})[./-](\d{4})(?!\d)|(?<!\d)(\d{4})[./-](\d{1,2})[./-](\d{1,2})(?!\d)"
)
_ESPACIOS_DE_MILES = re.compile(r"[   ]")
_SEPARADORES = ".,"
_CAMPOS_DE_TEXTO = ("unidad", "unidad_precio", "moneda")
_PUNTUACION_OPCIONAL = r"[.\-·\s]*"  # «kW.h», «kW-h» y «kW h» son la misma unidad
DECIMALES_DE_COMPARACION = 6
UMBRAL_CONVENCION = 0.9  # fracción de votos que debe reunir una convención para darla por la del documento

Convencion = Literal["punto", "coma"]

_NOMBRES_DE_MES: dict[int, tuple[str, ...]] = {
    1: ("enero", "ene", "january", "jan"),
    2: ("febrero", "feb", "february"),
    3: ("marzo", "mar", "march"),
    4: ("abril", "abr", "april", "apr"),
    5: ("mayo", "may"),
    6: ("junio", "jun", "june"),
    7: ("julio", "jul", "july"),
    8: ("agosto", "ago", "august", "aug"),
    9: ("setiembre", "septiembre", "sept", "sep", "set", "september"),
    10: ("octubre", "oct", "october"),
    11: ("noviembre", "nov", "november"),
    12: ("diciembre", "dic", "december", "dec"),
}


class CifraNoCitada(BaseModel):
    """Una cifra del resultado que no aparece en el texto del recibo, y dónde está en el resultado."""

    model_config = ConfigDict(frozen=True)

    ruta: str
    valor: float


class TextoNoCitado(BaseModel):
    """Una unidad o moneda del resultado que no aparece en el texto del recibo, y dónde está en el resultado."""

    model_config = ConfigDict(frozen=True)

    ruta: str
    texto: str


def _miles_validos(grupos: list[str]) -> bool:
    """Grupos de miles bien formados: uno inicial de 1 a 3 cifras (sin cero a la izquierda) y el resto de 3."""
    primero, resto = grupos[0], grupos[1:]
    return 1 <= len(primero) <= 3 and not primero.startswith("0") and all(len(g) == 3 for g in resto)


def _con_decimal_y_miles(token: str, separadores: list[str]) -> tuple[float, ...]:
    """Ambos separadores presentes: el último es el decimal (una sola vez) y el otro agrupa miles."""
    decimal = separadores[-1]
    miles = "." if decimal == "," else ","
    if separadores.count(decimal) != 1:
        return ()
    entera, fraccion = token.rsplit(decimal, 1)
    if not _miles_validos(entera.split(miles)):
        return ()
    return (float(entera.replace(miles, "") + "." + fraccion),)


def interpretaciones_numero(token: str, convencion: Convencion | None = None) -> tuple[float, ...]:
    """Valores que puede significar un número impreso, según el formato de separadores.

    `1,234.56` y `1.234,56` dan 1234.56; `12,50` da 12.5; `1.234.567` da 1234567; `148.250` es ambiguo y da
    148.25 y 148250, salvo que se diga la `convencion` del documento (ver `convencion_decimal`): con «punto»
    es 148.25 y con «coma» es 148250. Un token mal agrupado (`1.2.3`, `1,23,456`) no tiene interpretación: ().
    """
    if not _NUMERO.fullmatch(token):
        return ()
    separadores = [c for c in token if c in _SEPARADORES]
    if not separadores:
        return (float(token),)
    if len(set(separadores)) == 2:
        return _con_decimal_y_miles(token, separadores)
    grupos = re.split(r"[.,]", token)
    if len(separadores) > 1:  # el mismo separador repetido solo puede ser de miles
        return (float("".join(grupos)),) if _miles_validos(grupos) else ()
    como_decimal = float(f"{grupos[0]}.{grupos[1]}")
    if not _miles_validos(grupos):
        return (como_decimal,)
    como_miles = float("".join(grupos))
    if convencion is None:
        return tuple(sorted((como_decimal, como_miles)))
    return (como_decimal,) if (separadores[0] == ".") == (convencion == "punto") else (como_miles,)


def _voto_de_convencion(token: str) -> Convencion | None:
    """Qué convención delata un token sin ambigüedad (None si no delata ninguna o está mal agrupado)."""
    separadores = [c for c in token if c in _SEPARADORES]
    if not separadores or not _NUMERO.fullmatch(token):
        return None
    grupos = re.split(r"[.,]", token)
    if len(set(separadores)) == 2:
        return ("punto" if separadores[-1] == "." else "coma") if interpretaciones_numero(token) else None
    if len(separadores) > 1:  # el separador repetido agrupa miles, así que el otro es el decimal
        valido = _miles_validos(grupos)
        return ("coma" if separadores[0] == "." else "punto") if valido else None
    if _miles_validos(grupos):
        return None  # un solo separador y tres cifras detrás: ambiguo
    return "punto" if separadores[0] == "." else "coma"


def _separar_fechas(texto: str) -> tuple[str, frozenset[int]]:
    """El texto sin las fechas completas (`01.04.2025`, `2025-04-01`) y los números que las componen.

    Una fecha no es un número con separadores: tratarla como tal la dejaría sin interpretación (y sin citar el
    año) o haría votar a las convenciones con puntos que son de fecha.
    """
    componentes = {int(g) for coincidencia in _FECHA.finditer(texto) for g in coincidencia.groups() if g is not None}
    return _FECHA.sub(" ", texto), frozenset(componentes)


def convencion_decimal(texto: str) -> Convencion | None:
    """Convención de separadores del documento: «punto» (1,234.56) o «coma» (1.234,56); None si no se puede decir.

    Se decide por los números sin ambigüedad (`12,50`, `1,234.56`, `1.234.567`...), sin contar las fechas. Con menos
    del 90 % de los votos para una de las dos, o sin votos, no se decide y los tokens ambiguos aceptan ambas lecturas.
    """
    sin_fechas, _ = _separar_fechas(texto)
    votos = Counter(v for token in _NUMERO.findall(sin_fechas) if (v := _voto_de_convencion(token)))
    if not votos:
        return None
    dominante, cuantos = votos.most_common(1)[0]
    return dominante if cuantos / sum(votos.values()) >= UMBRAL_CONVENCION else None


def _clave(valor: float) -> float:
    return round(abs(valor), DECIMALES_DE_COMPARACION)


def cifras_del_texto(texto: str) -> frozenset[float]:
    """Todas las cifras que el texto puede estar diciendo (valor absoluto, todas las lecturas de cada token).

    Los tokens ambiguos (`148.250`) se resuelven con la convención del propio documento si se puede inferir:
    así un modelo que convierte 148.250 MWh en 148250 kWh no pasa por «citado». Las fechas aportan sus
    componentes, y los miles separados por espacio se aceptan además de las cifras sueltas.
    """
    convencion = convencion_decimal(texto)
    sin_fechas, componentes = _separar_fechas(texto)
    tokens = _NUMERO.findall(sin_fechas)
    tokens += [_ESPACIOS_DE_MILES.sub("", t) for t in _MILES_CON_ESPACIO.findall(sin_fechas)]
    lecturas = {_clave(v) for token in tokens for v in interpretaciones_numero(token, convencion)}
    return frozenset(lecturas | {_clave(c) for c in componentes})


def _sin_acentos(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn")


def _mes_citado(mes: int, texto: str) -> bool:
    """El mes figura por su nombre (completo o abreviado, en español o inglés) o en una fecha (`MM/AAAA`, `AAAA-MM`,
    `dd.mm.aaaa`...)."""
    plano = _sin_acentos(texto).lower()
    for nombre in _NOMBRES_DE_MES[mes]:
        if re.search(rf"(?<![a-z]){nombre}(?![a-z])", plano):
            return True
    fecha = (
        rf"(?<!\d)0?{mes}\s*[/.-]\s*\d{{4}}(?!\d)"
        rf"|(?<!\d)\d{{4}}\s*[/.-]\s*0?{mes}(?!\d)"
        rf"|(?<!\d)\d{{1,2}}[/.-]0?{mes}[/.-]\d{{4}}(?!\d)"
    )
    return re.search(fecha, plano) is not None


def _hojas(valor: Any, ruta: str = "") -> Iterator[tuple[str, Any]]:
    """Recorre un resultado de `model_dump()` y da (ruta, valor) por cada hoja, p. ej. `facturas[0].total`."""
    if isinstance(valor, dict):
        for clave, interior in valor.items():
            yield from _hojas(interior, f"{ruta}.{clave}" if ruta else clave)
    elif isinstance(valor, list | tuple):
        for i, interior in enumerate(valor):
            yield from _hojas(interior, f"{ruta}[{i}]")
    else:
        yield ruta, valor


def _numeros_de(valor: Any) -> Iterator[tuple[str, float]]:
    for ruta, hoja in _hojas(valor):
        if isinstance(hoja, int | float) and not isinstance(hoja, bool):
            yield ruta, float(hoja)


def verificar_citas(recibo: Recibo, texto: str) -> tuple[CifraNoCitada, ...]:
    """Cifras del recibo que no figuran en el texto fuente (vacío = todas citadas).

    El mes del periodo se verifica por su nombre o por una fecha, no como número suelto (el texto dice «Abril»,
    no «4»); el resto de cifras, incluido el año, se buscan entre los números del texto.
    """
    cifras = cifras_del_texto(texto)
    no_citadas = []
    for ruta, valor in _numeros_de(recibo.model_dump()):
        citada = _mes_citado(int(valor), texto) if ruta == "periodo.mes" else _clave(valor) in cifras
        if not citada:
            no_citadas.append(CifraNoCitada(ruta=ruta, valor=valor))
    return tuple(no_citadas)


def _unidad_figura(unidad: str, plano: str) -> bool:
    """La unidad aparece en el texto (sin importar mayúsculas, espacios ni puntos: «kW.h» = «kWh»)."""
    caracteres = [c for c in _sin_acentos(unidad).lower() if not c.isspace() and c not in ".-·"]
    if not caracteres:
        return True  # una unidad hecha solo de puntuación no se puede buscar
    patron = _PUNTUACION_OPCIONAL.join(re.escape(c) for c in caracteres)
    return re.search(rf"(?<![a-z]){patron}(?![a-z])", plano) is not None


def _moneda_figura(moneda: str, plano: str) -> bool:
    """La moneda (código normalizado) aparece en el texto como código o como símbolo conocido (US$, S/, €)."""
    alias = {a for a, codigo in ALIAS_DE_MONEDA.items() if codigo == moneda} | {moneda.lower()}
    return any(re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z])", plano) for a in alias)


def verificar_unidades_y_monedas(recibo: Recibo, texto: str) -> tuple[TextoNoCitado, ...]:
    """Unidades y monedas del recibo que no figuran en el texto fuente (vacío = todas citadas).

    Las cifras pueden estar todas citadas y aun así la unidad ser otra (kWh en el texto, MWh en el resultado):
    el factor de 1000 lo introduciría el modelo, no el recibo.
    """
    plano = _sin_acentos(texto).lower()
    no_citados = []
    for ruta, hoja in _hojas(recibo.model_dump()):
        campo = ruta.rsplit(".", 1)[-1]
        if campo not in _CAMPOS_DE_TEXTO or not isinstance(hoja, str):
            continue
        figura = _moneda_figura(hoja, plano) if campo == "moneda" else _unidad_figura(hoja, plano)
        if not figura:
            no_citados.append(TextoNoCitado(ruta=ruta, texto=hoja))
    return tuple(no_citados)
