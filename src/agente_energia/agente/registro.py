"""Registro de herramientas del agente: esquema para el modelo, validación de argumentos y ejecución segura.

Un error al ejecutar una herramienta nunca tumba el bucle: se devuelve al modelo con qué falló, por qué
y cómo arreglarlo, para que corrija la llamada. Lo que el modelo ve de un resultado es siempre un JSON válido:
si no cabe se recorta por estructura (se acortan listas y diccionarios), nunca a mitad de un número.
"""

import json
import math
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass

from agente_energia.errores import ErrorDatos

MAX_CHARS_RESULTADO = 9000
MAX_CHARS_EN_MENSAJES = 80  # cuánto de un valor ajeno se repite dentro de un mensaje de error
AVISO_RECORTADO = "el resultado se recortó para caber: pida menos datos o filtre por punto o por mes"
MIN_CHARS_CADENA_RECORTABLE = 40


@dataclass(frozen=True)
class Herramienta:
    nombre: str
    descripcion: str
    parametros: Mapping
    funcion: Callable[..., dict]


@dataclass(frozen=True)
class ResultadoHerramienta:
    """`texto` es exactamente lo que se le muestra al modelo (JSON, o el error si falló).

    `invalida` distingue una llamada mal formada (herramienta inexistente, argumentos que no cumplen el esquema)
    de una herramienta que se ejecutó y falló: la primera no debe gastar el presupuesto de consultas.
    """

    ok: bool
    contenido: dict | None
    error: str | None
    texto: str
    invalida: bool = False


def _corto(valor: object) -> str:
    texto = repr(valor)
    return texto if len(texto) <= MAX_CHARS_EN_MENSAJES else texto[:MAX_CHARS_EN_MENSAJES] + "…"


class Registro:
    def __init__(self, herramientas: Sequence[Herramienta], max_chars_resultado: int = MAX_CHARS_RESULTADO):
        nombres = [h.nombre for h in herramientas]
        repetidos = sorted({n for n in nombres if nombres.count(n) > 1})
        if repetidos:
            raise ErrorDatos(
                f"ERROR: nombres de herramienta repetidos: {', '.join(repetidos)}.\n"
                "WHY: el modelo elige por nombre; con dos iguales no se sabe cuál ejecutar.\n"
                "FIX: dar un nombre único a cada herramienta."
            )
        self._herramientas = {h.nombre: h for h in herramientas}
        self._max_chars = max_chars_resultado

    @property
    def nombres(self) -> list[str]:
        return list(self._herramientas)

    @property
    def herramientas(self) -> tuple[Herramienta, ...]:
        return tuple(self._herramientas.values())

    def esquemas(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {"name": h.nombre, "description": h.descripcion, "parameters": dict(h.parametros)},
            }
            for h in self._herramientas.values()
        ]

    def ejecutar(
        self, nombre: object, argumentos: Mapping | None, argumentos_crudos: str | None = None
    ) -> ResultadoHerramienta:
        herramienta = self._herramientas.get(nombre) if isinstance(nombre, str) else None
        if herramienta is None:
            return self._invalida(
                f"ERROR: no existe la herramienta {_corto(nombre)}.\n"
                "WHY: solo se pueden llamar herramientas del catálogo, por su nombre exacto.\n"
                f"FIX: usar una de estas: {', '.join(self.nombres)}."
            )
        if argumentos is None:
            return self._invalida(
                f"ERROR: los argumentos de «{nombre}» no son un JSON válido: {_corto(argumentos_crudos)}.\n"
                "WHY: sin un objeto JSON no se pueden leer los parámetros.\n"
                'FIX: volver a llamar con un objeto JSON, p. ej. {"parametro": "valor"}.'
            )
        # los modelos locales mandan null o "" para «sin valor»: se trata como si el argumento no estuviera
        presentes = {k: v for k, v in argumentos.items() if v is not None and v != ""}
        problema = _validar(herramienta, presentes)
        if problema:
            return self._invalida(problema)
        return self._llamar(herramienta, presentes)

    def _llamar(self, herramienta: Herramienta, argumentos: dict) -> ResultadoHerramienta:
        try:
            contenido = herramienta.funcion(**argumentos)
        except ErrorDatos as error:
            return self._fallo(str(error))
        except Exception as error:  # noqa: BLE001 (un fallo de herramienta no debe tumbar el agente)
            return self._fallo(
                f"ERROR: «{herramienta.nombre}» falló con {type(error).__name__}: {_corto(str(error))}.\n"
                "WHY: fallo inesperado dentro de la herramienta.\n"
                "FIX: reintentar con otros argumentos o continuar sin esa herramienta."
            )
        if not isinstance(contenido, dict):
            return self._fallo(
                f"ERROR: «{herramienta.nombre}» devolvió {type(contenido).__name__} y debe devolver un dict.\n"
                "WHY: el resultado se serializa como JSON para el modelo y para la evidencia.\n"
                "FIX: corregir la herramienta para que devuelva un diccionario."
            )
        try:
            texto = _acotar(contenido, self._max_chars)
        except (TypeError, ValueError, RecursionError) as error:
            return self._fallo(
                f"ERROR: el resultado de «{herramienta.nombre}» no se puede pasar a JSON ({type(error).__name__}).\n"
                "WHY: el resultado se muestra al modelo y a la evidencia como JSON.\n"
                "FIX: devolver solo textos, números, listas y diccionarios con claves de texto."
            )
        return ResultadoHerramienta(True, contenido, None, texto)

    @staticmethod
    def _fallo(mensaje: str) -> ResultadoHerramienta:
        return ResultadoHerramienta(False, None, mensaje, mensaje)

    @staticmethod
    def _invalida(mensaje: str) -> ResultadoHerramienta:
        return ResultadoHerramienta(False, None, mensaje, mensaje, invalida=True)


# --- salida: JSON válido y acotado --------------------------------------------------------------------------------


def _sanear(nodo):
    """Copia JSON pura: sin NaN ni infinitos (no son JSON válido y rompen a quien lo lea)."""
    if isinstance(nodo, dict):
        return {k: _sanear(v) for k, v in nodo.items()}
    if isinstance(nodo, list):
        return [_sanear(v) for v in nodo]
    if isinstance(nodo, float) and not math.isfinite(nodo):
        return None
    return nodo


def _dumps(nodo) -> str:
    return json.dumps(nodo, ensure_ascii=False, allow_nan=False)


def _acotar(contenido: dict, max_chars: int) -> str:
    """JSON del resultado; si no cabe, acorta por estructura hasta que quepa y lo declara con `_recortado`."""
    plano = _sanear(json.loads(json.dumps(contenido, default=str)))
    texto = _dumps(plano)
    if len(texto) <= max_chars:
        return texto
    plano["_recortado"] = AVISO_RECORTADO
    while len(_dumps(plano)) > max_chars:
        if not _reducir(plano):
            return _dumps({"_recortado": AVISO_RECORTADO, "error": "el resultado es demasiado grande para mostrarse"})
    return _dumps(plano)


def _hijos(nodo, es_raiz: bool) -> list:
    if isinstance(nodo, dict):
        return [v for k, v in nodo.items() if not (es_raiz and k == "_recortado") and isinstance(v, (dict, list))]
    return [v for v in nodo if isinstance(v, (dict, list))]


def _contenedores(nodo, es_raiz: bool = True) -> Iterator[tuple[int, int, object]]:
    """(tamaño, tamaño del hijo contenedor más grande, contenedor) de cada lista o diccionario recortable."""
    if not isinstance(nodo, (dict, list)):
        return
    hijos = _hijos(nodo, es_raiz)
    elementos = len(nodo) - (1 if es_raiz and isinstance(nodo, dict) else 0)
    if elementos > 1:
        yield len(_dumps(nodo)), max((len(_dumps(h)) for h in hijos), default=0), nodo
    for hijo in hijos:
        yield from _contenedores(hijo, False)


def _cadenas(nodo) -> Iterator[tuple[int, object, object]]:
    pares = nodo.items() if isinstance(nodo, dict) else enumerate(nodo) if isinstance(nodo, list) else ()
    for clave, valor in pares:
        if isinstance(valor, str) and len(valor) > MIN_CHARS_CADENA_RECORTABLE and clave != "_recortado":
            yield len(valor), nodo, clave
        else:
            yield from _cadenas(valor)


def _reducir(plano: dict) -> bool:
    """Un paso de recorte: la mitad del contenedor más grande o, si no queda ninguno, la cadena más larga."""
    contenedores = list(_contenedores(plano))
    if contenedores:
        # se acorta donde está el grueso: un contenedor que solo envuelve a otro mayor no se toca antes que su hijo
        propios = [c for c in contenedores if c[1] * 2 <= c[0]] or contenedores
        _, _, mayor = max(propios, key=lambda terna: terna[0])
        if isinstance(mayor, list):
            del mayor[max(1, len(mayor) // 2) :]
        else:
            claves = [k for k in mayor if not (mayor is plano and k == "_recortado")]
            for clave in claves[max(1, len(claves) // 2) :]:
                del mayor[clave]
        return True
    cadenas = list(_cadenas(plano))
    if cadenas:
        _, padre, clave = max(cadenas, key=lambda terna: terna[0])
        padre[clave] = padre[clave][: len(padre[clave]) // 2] + "…"
        return True
    return False


# --- entrada: validación de argumentos ----------------------------------------------------------------------------


def _validar(herramienta: Herramienta, argumentos: Mapping) -> str | None:
    esquema = herramienta.parametros
    propiedades = esquema.get("properties", {})
    requeridos = esquema.get("required", [])
    faltan = [r for r in requeridos if r not in argumentos]
    if faltan:
        return _mensaje(herramienta, f"faltan los argumentos {', '.join(faltan)}", f"incluir {', '.join(faltan)}")
    sobran = [str(a)[:MAX_CHARS_EN_MENSAJES] for a in argumentos if a not in propiedades]
    if sobran:
        return _mensaje(
            herramienta,
            f"argumentos desconocidos: {', '.join(sobran)}",
            f"usar solo {', '.join(propiedades) or 'ningún argumento'}",
        )
    for nombre, valor in argumentos.items():
        problema = _validar_valor(nombre, valor, propiedades[nombre])
        if problema:
            return _mensaje(herramienta, problema, f"corregir «{nombre}»")
    return None


def _mensaje(herramienta: Herramienta, que: str, arreglo: str) -> str:
    return (
        f"ERROR: llamada inválida a «{herramienta.nombre}»: {que}.\n"
        "WHY: los argumentos deben cumplir el esquema de la herramienta.\n"
        f"FIX: {arreglo} y volver a llamar."
    )


def _validar_valor(nombre: str, valor, esquema: Mapping) -> str | None:
    tipo = esquema.get("type")
    if tipo and not _es_del_tipo(valor, tipo):
        return f"«{nombre}» debe ser de tipo {tipo} y llegó {_corto(valor)}"
    if "enum" in esquema and valor not in esquema["enum"]:
        return f"«{nombre}» debe ser uno de {list(esquema['enum'])} y llegó {_corto(valor)}"
    patron = esquema.get("pattern")
    if patron and isinstance(valor, str) and not re.search(patron, valor):
        return f"«{nombre}» debe cumplir el patrón {patron} y llegó {_corto(valor)}"
    if tipo == "array":
        item = esquema.get("items") or {}
        for i, elemento in enumerate(valor):
            problema = _validar_valor(f"{nombre}[{i}]", elemento, item)
            if problema:
                return problema
    return None


def _es_del_tipo(valor, tipo: str) -> bool:
    if tipo == "string":
        return isinstance(valor, str)
    if tipo == "boolean":
        return isinstance(valor, bool)
    if tipo == "array":
        return isinstance(valor, list)
    if tipo == "object":
        return isinstance(valor, dict)
    if isinstance(valor, bool):
        return False
    if tipo == "integer":
        return isinstance(valor, int)
    if tipo == "number":
        return isinstance(valor, (int, float)) and math.isfinite(valor)
    return True
