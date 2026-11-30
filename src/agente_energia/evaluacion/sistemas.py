"""Los tres sistemas que se comparan sobre el mismo caso, con la misma tarea y la misma forma de respuesta.

- línea base estadística: los detectores deterministas, sin modelo de lenguaje;
- LLM solo: el modelo recibe un resumen horario de las mediciones y ninguna herramienta (por punto si no caben todas);
- agente con herramientas: el flujo del producto (herramientas, verificador de cifras y revisor).

Los tres responden con la misma lista de anomalías (tipo, punto, inicio, fin) y se puntúan con el mismo emparejador
contra la verdad que ninguno ve.
"""

import json
import time
import warnings

import pandas as pd

from agente_energia.agente.catalogo import crear_registro
from agente_energia.agente.cliente import ClienteLLM
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.flujo import analizar
from agente_energia.evaluacion.tipos import TIPOS_EVALUADOS, Caso, RespuestaDeSistema
from agente_energia.herramientas.anomalias import analizar_anomalias
from agente_energia.herramientas.anomalias_perfil import AvisoAnomalias
from agente_energia.herramientas.calidad import hallazgos_p_kva
from agente_energia.modelos import Hallazgo

# Tope de caracteres de tabla por pedido al modelo. Medido el 29-nov-2026 con Qwen3.5-9B servido con
# `transformers serve`: 20 000 caracteres (19 415 tokens; las tablas numéricas dan ~1 token por carácter) responden
# y 32 000 devuelven HTTP 500 sin cuerpo. Con 16 000 hay margen y la tabla de un punto (~11 000) cabe sola.
MAX_CHARS_POR_PEDIDO = 16_000
# Cuántos caracteres del final de una respuesta ilegible se guardan en el resultado (el final es donde va la lista).
MAX_MUESTRA_INVALIDA = 800

CLAVES_DEL_ITEM = ("tipo", "punto", "inicio", "fin")
TIPOS_DE_ANOMALIA_DE_CONSUMO = ("consumo_nocturno", "pico_hora_punta", "contador_plano")

DEFINICIONES = """Tipos de anomalía que debes buscar:
- consumo_nocturno: un equipo consume potencia fuera de su horario normal de funcionamiento, de madrugada.
- pico_hora_punta: un salto de potencia por encima de lo normal entre las 18:00 y las 23:00.
- contador_plano: el contador de energía no avanza (dkWh casi 0) mientras la potencia (kW) es claramente mayor que 0.
- lectura_imposible: la potencia aparente medida, raíz de (kW al cuadrado + kvar al cuadrado), es mayor que la
  calculada con tensión y corriente, raíz de 3 por V por I entre 1000 (en kVA)."""

FORMATO = """Responde con una breve explicación y, al final, un bloque ```json con una lista de objetos
{"tipo": ..., "punto": ..., "inicio": "AAAA-MM-DD HH:MM", "fin": "AAAA-MM-DD HH:MM"}, uno por cada anomalía.
El tipo debe ser uno de los cuatro de arriba y el punto el nombre exacto. Si no hay anomalías, la lista va vacía."""

SISTEMA_LLM_SOLO = (
    "Eres un analista de mediciones eléctricas de un local comercial. Recibes mediciones horarias de varios "
    "puntos y debes encontrar las anomalías. No inventes datos: usa solo lo que ves en la tabla."
)
TAREA_DEL_AGENTE = (
    "Encuentra las anomalías de consumo y los problemas de medición de este local, con el momento en que ocurrieron.\n"
    + DEFINICIONES
    + "\n"
    + FORMATO
)


# --- lectura de la respuesta de un modelo -------------------------------------------------------------------


def _bloque_json(texto: str) -> str | None:
    cerco = texto.rfind("```json")
    if cerco >= 0:
        resto = texto[cerco + len("```json") :]
        fin = resto.find("```")
        return resto[:fin] if fin >= 0 else resto
    inicio, fin = texto.rfind("["), texto.rfind("]")
    return texto[inicio : fin + 1] if 0 <= inicio < fin else None


def _muestra_si_ilegible(texto: str, invalidos: int) -> str:
    return texto[-MAX_MUESTRA_INVALIDA:] if invalidos else ""


def _un_hallazgo(item: object) -> Hallazgo | None:
    if not isinstance(item, dict) or any(not isinstance(item.get(c), str) for c in CLAVES_DEL_ITEM):
        return None
    if item["tipo"] not in TIPOS_EVALUADOS or not item["punto"].strip():
        return None
    try:
        inicio, fin = pd.Timestamp(item["inicio"]), pd.Timestamp(item["fin"])
    except (ValueError, TypeError):
        return None
    if pd.isna(inicio) or pd.isna(fin) or fin < inicio:
        return None
    return Hallazgo(
        tipo=item["tipo"],
        punto=item["punto"].strip(),
        severidad="media",
        explicacion="respuesta del modelo",
        inicio=inicio,
        fin=fin,
    )


def leer_hallazgos_json(texto: str) -> tuple[list[Hallazgo], int]:
    """Hallazgos de la lista JSON que dejó el modelo y cuántos elementos no se pudieron leer (se descartan)."""
    bloque = _bloque_json(texto)
    if bloque is None:
        return [], 1
    try:
        datos = json.loads(bloque)
    except (ValueError, RecursionError):
        return [], 1
    if not isinstance(datos, list):
        return [], 1
    hallazgos = [h for h in (_un_hallazgo(item) for item in datos) if h is not None]
    return hallazgos, len(datos) - len(hallazgos)


# --- resumen horario para el modelo sin herramientas --------------------------------------------------------


def _horario_de_un_punto(df: pd.DataFrame) -> pd.DataFrame:
    serie = df.set_index("ts").sort_index()
    horas = pd.DataFrame(
        {
            "kw": serie["kw"].resample("h").mean(),
            "kvar": serie["kvar"].resample("h").mean(),
            "v": serie["v_rs"].resample("h").mean(),
            "i": serie[["i_r", "i_s", "i_t"]].mean(axis=1).resample("h").mean(),
            "dkwh": serie["kwh_adelante"].diff().clip(lower=0).resample("h").sum(),
        }
    )
    return horas.dropna(subset=["kw"])


def resumenes_por_punto(contexto: ContextoLocal) -> list[tuple[str, str]]:
    """(punto, bloque) con la tabla horaria de cada punto: potencia, reactiva, tensión, corriente e incremento del
    contador. Solo mediciones, sin etiquetas ni cálculos."""
    bloques = []
    for punto, grupo in contexto.df.groupby("punto"):
        horas = _horario_de_un_punto(grupo)
        filas = [
            f"{t:%Y-%m-%d %H} {f.kw:.1f} {f.kvar:.1f} {f.v:.0f} {f.i:.1f} {f.dkwh:.1f}"
            for t, f in horas.iterrows()
            if pd.notna(f.kvar) and pd.notna(f.v) and pd.notna(f.i)
        ]
        bloques.append((str(punto), f"## {punto}\nfecha hora | kW | kvar | V | I (A) | dkWh\n" + "\n".join(filas)))
    return bloques


def resumen_horario(contexto: ContextoLocal) -> str:
    """Tabla horaria de todos los puntos del local, en un solo texto."""
    return "\n\n".join(bloque for _, bloque in resumenes_por_punto(contexto))


def _agrupar_en_pedidos(bloques: list[str], max_chars: int) -> list[str]:
    """Junta bloques consecutivos mientras el texto no pase de `max_chars`. Un bloque que solo ya lo pasa va solo:
    no se parte a la mitad, porque una tabla cortada a media fila sería otra evidencia."""
    pedidos: list[str] = []
    actual: list[str] = []
    largo = 0
    for bloque in bloques:
        if actual and largo + len(bloque) > max_chars:
            pedidos.append("\n\n".join(actual))
            actual, largo = [], 0
        actual.append(bloque)
        largo += len(bloque)
    if actual:
        pedidos.append("\n\n".join(actual))
    return pedidos


# --- los tres sistemas --------------------------------------------------------------------------------------


def sistema_linea_base(caso: Caso) -> RespuestaDeSistema:
    """Detectores deterministas: lecturas imposibles de calidad más los detectores de consumo de F08."""
    inicio = time.monotonic()
    df = caso.contexto.df
    calidad = hallazgos_p_kva(df)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", AvisoAnomalias)
        analisis = analizar_anomalias(df, caso.contexto.horario_cerrado, caso.contexto.calendario, calidad)
    consumo = [h for h in analisis.hallazgos if h.tipo in TIPOS_DE_ANOMALIA_DE_CONSUMO]
    return RespuestaDeSistema((*calidad, *consumo), time.monotonic() - inicio, 0, 0)


def sistema_llm_solo(cliente: ClienteLLM, max_chars_por_pedido: int = MAX_CHARS_POR_PEDIDO):
    """Sistema que le da al modelo el resumen horario y ninguna herramienta.

    Si la tabla de todos los puntos no cabe en un pedido, se manda por punto (o por grupos de puntos que quepan) y se
    juntan los hallazgos. Así el modelo ve todas las mediciones, pero un punto a la vez: no puede cruzar un medidor con
    otro. Si falla un solo pedido, falla la corrida entera: puntuar solo la mitad de las mediciones sería engañoso.
    """

    def sistema(caso: Caso) -> RespuestaDeSistema:
        inicio = time.monotonic()
        bloques = [bloque for _, bloque in resumenes_por_punto(caso.contexto)]
        hallazgos: list[Hallazgo] = []
        invalidos = tokens_entrada = tokens_salida = 0
        muestra = ""
        for tabla in _agrupar_en_pedidos(bloques, max_chars_por_pedido):
            usuario = f"{tabla}\n\n{DEFINICIONES}\n\n{FORMATO}"
            respuesta = cliente.completar(
                [{"role": "system", "content": SISTEMA_LLM_SOLO}, {"role": "user", "content": usuario}], None
            )
            nuevos, malos = leer_hallazgos_json(respuesta.texto)
            hallazgos.extend(nuevos)
            invalidos += malos
            muestra = muestra or _muestra_si_ilegible(respuesta.texto, malos)
            tokens_entrada += respuesta.tokens_entrada
            tokens_salida += respuesta.tokens_salida
        return RespuestaDeSistema(
            tuple(hallazgos),
            time.monotonic() - inicio,
            tokens_entrada,
            tokens_salida,
            items_invalidos=invalidos,
            muestra_invalida=muestra,
        )

    return sistema


def sistema_agente(cliente: ClienteLLM, revisor: ClienteLLM | None = None, **opciones):
    """El flujo del producto sobre el caso: herramientas, verificador de cifras y, si se da, revisor."""

    def sistema(caso: Caso) -> RespuestaDeSistema:
        inicio = time.monotonic()
        resultado = analizar(cliente, crear_registro(caso.contexto), TAREA_DEL_AGENTE, revisor=revisor, **opciones)
        hallazgos, invalidos = leer_hallazgos_json(resultado.texto)
        cifras = resultado.verificacion.cifras
        return RespuestaDeSistema(
            tuple(hallazgos),
            time.monotonic() - inicio,
            resultado.tokens_entrada,
            resultado.tokens_salida,
            items_invalidos=invalidos,
            muestra_invalida=_muestra_si_ilegible(resultado.texto, invalidos),
            aprobado=resultado.aprobado,
            cifras=len(cifras),
            cifras_respaldadas=sum(c.respaldada for c in cifras),
        )

    return sistema
