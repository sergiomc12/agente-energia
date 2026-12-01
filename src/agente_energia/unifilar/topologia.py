"""Topología candidata del plano: tableros con su potencia instalada, de qué cuelgan y qué tan seguro se está.

Es una lectura de apoyo, no la verdad de campo: las potencias de un plano son de diseño y un plano puede traer
incoherencias propias. Lo que el lector no reconoce se declara (`estado`, `avisos`) y nunca se rellena.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from agente_energia.unifilar.cruce import Cruce
from agente_energia.unifilar.cuadros import CuadroAlimentadores, detectar_cuadros
from agente_energia.unifilar.inventario import Inventario, extraer_inventario
from agente_energia.unifilar.texto import TextoPlano

AVISO_SIN_NADA = (
    "No se reconoció ningún cuadro de alimentadores ni equipos en el plano. Dé la jerarquía de medidores a mano en "
    "el archivo de configuración (--config, clave «jerarquia») o use un plano DXF con cuadros de alimentadores."
)
AVISO_SIN_CUADROS = (
    "El plano no trae cuadros de alimentadores reconocibles: no se pudo derivar de qué tablero cuelga cada medidor. "
    "Dé la jerarquía a mano en la configuración (clave «jerarquia») si la conoce."
)


@dataclass(frozen=True)
class Tablero:
    nombre: str
    general: str | None
    potencia_instalada_kw: float | None
    corriente_a: float | None
    proteccion_a: float | None
    equipo: str | None


@dataclass(frozen=True)
class Topologia:
    origen: str
    estado: Literal["ok", "parcial", "no_determinable"]
    cuadros: tuple[CuadroAlimentadores, ...]
    tableros: tuple[Tablero, ...]
    inventario: Inventario
    avisos: tuple[str, ...]

    @property
    def nombres_a_cruzar(self) -> tuple[str, ...]:
        """Generales, columnas y equipos de los cuadros, sin repetir, en el orden en que aparecen."""
        nombres: dict[str, None] = {}
        for tablero in self.tableros:
            for nombre in (tablero.general, tablero.nombre, tablero.equipo):
                if nombre:
                    nombres.setdefault(nombre)
        return tuple(nombres)


def punto_de_tablero(tablero: Tablero, cruce: Cruce) -> tuple[str | None, str | None]:
    """(punto de medición, método) de una columna del plano: por su nombre y, si no, por su equipo.

    Hace falta lo segundo porque un plano puede llamar igual a dos columnas («TDF-ENF») y distinguirlas solo en la fila
    de equipo («CHILLER1», «CHILLER2»). Pero el equipo solo vale si encaja EXACTO: una fila de equipo es a menudo
    genérica («ALUMBRADO») y por contenido emparejaría con cualquier punto que la mencione.
    """
    if tablero.nombre in cruce.pares:
        return cruce.pares[tablero.nombre], cruce.metodo[tablero.nombre]
    if tablero.equipo and cruce.metodo.get(tablero.equipo) == "exacto":
        return cruce.pares[tablero.equipo], "exacto"
    return None, None


def _aplanar(cuadros: tuple[CuadroAlimentadores, ...]) -> tuple[Tablero, ...]:
    return tuple(
        Tablero(c.nombre, cuadro.general, c.potencia_kw, c.corriente_a, c.proteccion_a, c.equipo)
        for cuadro in cuadros
        for c in cuadro.columnas
    )


def _estado(
    cuadros: tuple[CuadroAlimentadores, ...], inventario: Inventario
) -> Literal["ok", "parcial", "no_determinable"]:
    if cuadros:
        return "ok" if all(c.general for c in cuadros) else "parcial"
    hay_inventario = bool(inventario.potencias_kva or inventario.bancos or inventario.relaciones_tc)
    return "parcial" if hay_inventario else "no_determinable"


def construir_topologia(
    textos: Sequence[TextoPlano], origen: str = "plano", avisos_previos: Sequence[str] = ()
) -> Topologia:
    detectados = detectar_cuadros(textos)
    cuadros = tuple(c for c in detectados if c.columnas)
    inventario = extraer_inventario(textos)
    estado = _estado(cuadros, inventario)
    avisos = [*avisos_previos, *(a for c in detectados for a in c.avisos)]
    if inventario.omitidos:
        avisos.append("El plano dice algo que no se pudo leer sin ambigüedad: " + "; ".join(inventario.omitidos) + ".")
    if estado == "no_determinable":
        avisos.append(AVISO_SIN_NADA)
    elif not cuadros:
        avisos.append(AVISO_SIN_CUADROS)
    return Topologia(origen, estado, cuadros, _aplanar(cuadros), inventario, tuple(avisos))


@dataclass(frozen=True)
class ResultadoJerarquia:
    jerarquia: dict[str, tuple[str, ...]]  # medidor padre -> medidores hijos
    avisos: tuple[str, ...] = ()


def _alcanza(grafo: dict[str, list[str]], desde: str, hasta: str) -> bool:
    visto, pila = set(), [desde]
    while pila:
        actual = pila.pop()
        if actual == hasta:
            return True
        if actual not in visto:
            visto.add(actual)
            pila.extend(grafo.get(actual, ()))
    return False


def derivar_jerarquia(topologia: Topologia, cruce: Cruce) -> ResultadoJerarquia:
    """Medidor padre -> medidores hijos, solo con lo que el plano dice y las mediciones confirman que existe.

    Un medidor que figura como hijo de más de un tablero (dos cuadros con el mismo rótulo) no se usa, y una relación que
    cierra un ciclo tampoco: una jerarquía así daría una calibración sin sentido. Ambas cosas se avisan.
    """
    pares: list[tuple[str, str]] = []
    for tablero in topologia.tableros:
        padre = cruce.pares.get(tablero.general) if tablero.general else None
        hijo, _ = punto_de_tablero(tablero, cruce)
        if padre is not None and hijo is not None and hijo != padre and (padre, hijo) not in pares:
            pares.append((padre, hijo))
    padres_de: dict[str, list[str]] = {}
    for padre, hijo in pares:
        padres_de.setdefault(hijo, []).append(padre)
    avisos = [
        f"«{hijo}» figura en los cuadros de más de un tablero ({', '.join(padres)}): no se usó."
        for hijo, padres in padres_de.items()
        if len(padres) > 1
    ]
    grafo: dict[str, list[str]] = {}
    for padre, hijo in pares:
        if len(padres_de[hijo]) > 1:
            continue
        if _alcanza(grafo, hijo, padre):
            avisos.append(f"La relación «{padre}» → «{hijo}» cierra un ciclo en la jerarquía: no se usó.")
            continue
        grafo.setdefault(padre, []).append(hijo)
    return ResultadoJerarquia({p: tuple(hs) for p, hs in grafo.items()}, tuple(avisos))
