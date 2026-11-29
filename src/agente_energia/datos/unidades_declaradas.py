"""Unidades declaradas en el encabezado («Active Power [kW]», «Energía (Wh)»): un PRIOR que la física de F14 contrasta.

La escala final de cada magnitud es UNA sola y se puede verificar. Cómo se evita aplicar dos conversiones:

- **Tensión y corriente** son la referencia de la física (V·I): no hay otra cosa con qué arbitrarlas. Si el encabezado
  declara su unidad (kV, kA, mA) se aplica UNA vez, antes de inferir (`convertir_referencias`), salvo una tensión que
  con esa unidad quedaría fuera de lo plausible mientras sin ella sí cuadra (ahí la declaración se ignora y se avisa).
- **Potencia activa, reactiva y contadores** NO se convierten por el encabezado. Los datos siguen crudos y la escala
  sale de una sola fuente, por orden: (1) la física (V·I, tan φ, integral de la potencia); (2) si la física no puede
  decidir, la unidad declarada; (3) si tampoco la hay, la regla por nombre de aparato. Si la física decide y la unidad
  declarada discrepa, manda la física y se avisa en `ReporteCarga.advertencias`. Declarada y regla por nombre son
  ambas factores «columna cruda -> unidad canónica» de la MISMA columna, y solo uno llega a `_aplicar_unidades`:
  no hay forma de multiplicar dos veces.

Las unidades declaradas valen para todo el archivo (un encabezado es de la columna entera); la física decide por
aparato, así que un archivo que mezcle escalas en una columna verá avisos en los aparatos que no encajen.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace

import pandas as pd

from agente_energia.datos.esquema import ReglaUnidad
from agente_energia.datos.sinonimos import UnidadDeclarada
from agente_energia.datos.unidades import TENSION_PLAUSIBLE_V, UnidadesInferidas

ORIGEN = "la unidad declarada en el encabezado"
FUENTE = "unidad declarada en el encabezado"
COLUMNAS_TENSION = ("v_rs", "v_st", "v_rt")
COLUMNAS_CORRIENTE = ("i_r", "i_s", "i_t")
PARES_DE_CONTADORES = (("kwh_adelante", "kwh_atras"), ("kvarh_adelante", "kvarh_atras"))


@dataclass(frozen=True)
class UnidadesDeclaradas:
    p_a_kw: float | None = None
    q_a_kvar: float | None = None
    contador_a_kwh: float | None = None
    contador_reactivo_a_kvarh: float | None = None
    texto: dict[str, str] = field(default_factory=dict)  # «p», «q», «contador», «contador_reactivo» -> «kW»...


def declaradas_de(unidades: Mapping[str, UnidadDeclarada]) -> UnidadesDeclaradas:
    """Resume las unidades de los encabezados en un factor por magnitud (el contador «adelante» manda sobre «atrás»)."""

    def primera(*campos: str) -> UnidadDeclarada | None:
        return next((unidades[c] for c in campos if c in unidades), None)

    elegidas = {
        "p": primera("p_raw"),
        "q": primera("q_raw"),
        "contador": primera("kwh_adelante", "kwh_atras"),
        "contador_reactivo": primera("kvarh_adelante", "kvarh_atras"),
    }
    factor = {clave: (u.factor if u else None) for clave, u in elegidas.items()}
    return UnidadesDeclaradas(
        p_a_kw=factor["p"],
        q_a_kvar=factor["q"],
        contador_a_kwh=factor["contador"],
        contador_reactivo_a_kvarh=factor["contador_reactivo"],
        texto={clave: u.texto for clave, u in elegidas.items() if u},
    )


def regla_efectiva(base: ReglaUnidad | None, declaradas: UnidadesDeclaradas) -> ReglaUnidad | None:
    """La «regla» que respalda a la física de un aparato: lo declarado en el encabezado, o si no la de su nombre.

    Con la potencia activa declarada, la regla sale del encabezado (la reactiva declarada va con ella; sin ella, la
    reactiva queda sin respaldo). Sin potencia declarada manda la regla por nombre, pero los contadores declarados se
    le agregan: ella no sabe nada de ellos.
    """
    if declaradas.p_a_kw is None:
        if base is None or (declaradas.contador_a_kwh is None and declaradas.contador_reactivo_a_kvarh is None):
            return base
        return replace(
            base,
            contador_a_kwh=declaradas.contador_a_kwh or base.contador_a_kwh,
            contador_reactivo_a_kvarh=declaradas.contador_reactivo_a_kvarh or base.contador_reactivo_a_kvarh,
        )
    con_reactiva = declaradas.q_a_kvar is not None
    nota = f"potencia en {declaradas.texto['p']}" + (f", reactiva en {declaradas.texto['q']}" if con_reactiva else "")
    return ReglaUnidad(
        "declarada",
        "",
        declaradas.p_a_kw,
        declaradas.q_a_kvar if con_reactiva else 1.0,
        nota,
        contador_a_kwh=declaradas.contador_a_kwh or 1.0,
        contador_reactivo_a_kvarh=declaradas.contador_reactivo_a_kvarh or 1.0,
        con_reactiva=con_reactiva,
        origen=ORIGEN,
    )


def aviso_si_discrepa_de_la_regla(nombre: str, por_nombre: ReglaUnidad | None, regla: ReglaUnidad | None) -> str | None:
    """Aviso cuando las unidades declaradas y la regla por nombre dicen cosas distintas y la primera se prefirió."""
    if por_nombre is None or regla is None or regla.origen == por_nombre.origen or regla.p_a_kw == por_nombre.p_a_kw:
        return None
    return (
        f"Las unidades declaradas en el encabezado para {nombre!r} ({regla.nota}) discrepan de la regla por nombre "
        f"({por_nombre.nota}); se prefirió lo declarado en el archivo."
    )


def _decidir_contador(
    nombre: str, tipo: str, declarado: float | None, inferido: float, verificado: bool, texto: str, destino: str
) -> tuple[float, str | None, bool]:
    """(escala final, aviso, ¿vino de lo declarado?) para un contador."""
    if declarado is None or declarado == inferido:
        return inferido, None, False
    if verificado:
        return (
            inferido,
            f"El contador de energía {tipo} de {nombre!r} difiere de la unidad declarada en el encabezado ({texto}): "
            f"los datos indican x{inferido:g} a {destino}; se usó lo inferido.",
            False,
        )
    return (
        declarado,
        f"La escala del contador de energía {tipo} de {nombre!r} no se pudo verificar con los datos; "
        f"se usó la unidad declarada en el encabezado ({texto}, x{declarado:g} a {destino}).",
        True,
    )


def reconciliar_contadores(
    nombre: str, final: UnidadesInferidas, declaradas: UnidadesDeclaradas, reactivo_verificable: bool
) -> tuple[UnidadesInferidas, list[str]]:
    """Contrasta los contadores declarados con la inferencia: la física manda si pudo verificar; si no, lo declarado."""
    activo, aviso_a, de_encabezado_a = _decidir_contador(
        nombre,
        "activa",
        declaradas.contador_a_kwh,
        final.contador_a_kwh,
        "energia_sobre_integral" in final.evidencia,
        declaradas.texto.get("contador", ""),
        "kWh",
    )
    reactivo, aviso_r, de_encabezado_r = _decidir_contador(
        nombre,
        "reactiva",
        declaradas.contador_reactivo_a_kvarh,
        final.contador_reactivo_a_kvarh,
        reactivo_verificable and "contador_reactivo" not in final.evidencia,
        declaradas.texto.get("contador_reactivo", ""),
        "kvarh",
    )
    avisos = [aviso for aviso in (aviso_a, aviso_r) if aviso]
    fuentes = {
        **({"fuente_contador": FUENTE} if de_encabezado_a else {}),
        **({"fuente_contador_reactivo": FUENTE} if de_encabezado_r else {}),
    }
    if activo == final.contador_a_kwh and reactivo == final.contador_reactivo_a_kvarh:
        return final, avisos
    return replace(
        final, contador_a_kwh=activo, contador_reactivo_a_kvarh=reactivo, evidencia=final.evidencia | fuentes
    ), avisos


def _mediana_positiva(serie: pd.Series) -> float:
    positivas = serie[serie > 0]
    return float(positivas.median()) if len(positivas) else float("nan")


def _tension_creible(cruda: pd.Series, factor: float) -> bool:
    """Falso solo si la tensión sin convertir cuadra con lo plausible y convertida ya no: ahí el encabezado miente."""
    minima, maxima = TENSION_PLAUSIBLE_V
    mediana = _mediana_positiva(cruda)
    if math.isnan(mediana):  # no hay con qué contrastar
        return True
    cruda_ok, convertida_ok = minima <= mediana <= maxima, minima <= mediana * factor <= maxima
    return convertida_ok or not cruda_ok


def convertir_referencias(
    df: pd.DataFrame, unidades: Mapping[str, UnidadDeclarada], nombres: Mapping[str, str]
) -> tuple[pd.DataFrame, dict[str, UnidadDeclarada], list[str]]:
    """Lleva la tensión y la corriente a V y A con la unidad declarada (una vez) e iguala los contadores atrás/adelante.

    Devuelve la tabla nueva, las unidades declaradas que se aplicaron (sin la tensión que se ignoró) y los avisos.
    """
    convertidas, validas, avisos = {}, dict(unidades), []
    for campo in (*COLUMNAS_TENSION, *COLUMNAS_CORRIENTE):
        unidad = unidades.get(campo)
        if unidad is None or unidad.factor == 1.0:
            continue
        if campo in COLUMNAS_TENSION and not _tension_creible(df[campo], unidad.factor):
            avisos.append(
                f"La tensión «{nombres.get(campo, campo)}» declara {unidad.texto}, con lo que su mediana sería "
                f"{_mediana_positiva(df[campo]) * unidad.factor:g} V, implausible (se esperan "
                f"{TENSION_PLAUSIBLE_V[0]:g} V a {TENSION_PLAUSIBLE_V[1]:g} V); se ignoró la unidad "
                "y se tomó la columna en voltios."
            )
            del validas[campo]
            continue
        convertidas[campo] = df[campo] * unidad.factor
    salida, avisos_contadores = _alinear_contadores(df.assign(**convertidas), unidades, nombres)
    return salida, validas, avisos + avisos_contadores


def _alinear_contadores(
    df: pd.DataFrame, unidades: Mapping[str, UnidadDeclarada], nombres: Mapping[str, str]
) -> tuple[pd.DataFrame, list[str]]:
    """Si el contador «atrás» declara otra unidad que el de «adelante», lo expresa en la del de adelante."""
    alineadas, avisos = {}, []
    for adelante, atras in PARES_DE_CONTADORES:
        if adelante in unidades and atras in unidades and unidades[adelante].factor != unidades[atras].factor:
            alineadas[atras] = df[atras] * unidades[atras].factor / unidades[adelante].factor
            avisos.append(
                f"Los contadores «{nombres.get(adelante, adelante)}» ({unidades[adelante].texto}) y "
                f"«{nombres.get(atras, atras)}» ({unidades[atras].texto}) declaran unidades distintas: el segundo "
                "se llevó a la unidad del primero."
            )
    return df.assign(**alineadas), avisos
