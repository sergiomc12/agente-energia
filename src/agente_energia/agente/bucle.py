"""Bucle del agente: el modelo decide qué herramientas llamar; el código las valida, las ejecuta y lleva la cuenta.

Garantías: tope de rondas y de llamadas, descarte de llamadas repetidas, errores de herramienta devueltos al
modelo como ERROR / WHY / FIX, y una traza completa de qué se llamó, con qué y qué se le mostró al modelo.
"""

import contextlib
import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from agente_energia.agente.cliente import ClienteLLM
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM, mensaje_asistente
from agente_energia.agente.prompts import PEDIDO_RESPONDER_YA, PEDIDO_RESPUESTA_VACIA, PROMPT_SISTEMA
from agente_energia.agente.registro import Registro, ResultadoHerramienta
from agente_energia.errores import ErrorDatos

MAX_RONDAS = 8
MAX_LLAMADAS = 12
MAX_LLAMADAS_POR_RESPUESTA = 16
MAX_CHARS_NOMBRE = 80

Terminacion = Literal["respuesta", "presupuesto_rondas"]
Observador = Callable[[str, object], None]


@dataclass(frozen=True)
class PasoTraza:
    """Una llamada a herramienta: lo que pidió el modelo y lo que se le mostró de vuelta."""

    indice: int
    herramienta: str
    argumentos: dict | None
    ok: bool
    texto: str
    contenido: dict | None
    segundos: float
    repetida: bool = False


@dataclass(frozen=True)
class ResultadoAgente:
    texto: str
    traza: tuple[PasoTraza, ...]
    mensajes: tuple[dict, ...]
    tokens_entrada: int
    tokens_salida: int
    segundos_modelo: float
    segundos: float
    rondas: int
    terminado_por: Terminacion
    truncado: bool = False  # la última respuesta del modelo se cortó por max_tokens


@dataclass
class _Estado:
    """Contadores mutables del bucle; no salen de este módulo."""

    mensajes: list[dict]
    traza: list[PasoTraza]
    vistas: set[str]
    tokens_entrada: int = 0
    tokens_salida: int = 0
    segundos_modelo: float = 0.0
    llamadas_hechas: int = 0
    vacias: int = 0
    primer_indice: int = 1
    observador: Observador | None = None

    def sumar(self, respuesta: RespuestaLLM) -> None:
        self.tokens_entrada += respuesta.tokens_entrada
        self.tokens_salida += respuesta.tokens_salida
        self.segundos_modelo += respuesta.segundos


def ejecutar_agente(
    cliente: ClienteLLM,
    registro: Registro,
    pregunta: str | None = None,
    *,
    mensajes: Sequence[Mapping] | None = None,
    sistema: str = PROMPT_SISTEMA,
    max_rondas: int = MAX_RONDAS,
    max_llamadas: int = MAX_LLAMADAS,
    primer_indice: int = 1,
    observador: Observador | None = None,
) -> ResultadoAgente:
    """Corre el agente hasta que responde en texto o se agotan los presupuestos.

    Con `mensajes` continúa una conversación anterior (p. ej. para pedir una corrección); no se modifica la lista.
    `observador("paso", PasoTraza)` se llama en cuanto termina cada herramienta (para mostrarlo en vivo); si falla,
    el agente sigue: una interfaz caída no debe tumbar un análisis. `primer_indice` numera los pasos al continuar.
    """
    inicio = time.monotonic()
    estado = _Estado(
        _conversacion_inicial(pregunta, mensajes, sistema),
        [],
        set(),
        primer_indice=primer_indice,
        observador=observador,
    )
    texto, rondas, motivo, truncado = "", 0, "presupuesto_rondas", False
    while rondas < max_rondas:
        rondas += 1
        respuesta = _pedir(cliente, registro, estado, max_llamadas)
        if respuesta.llamadas:
            estado.mensajes.append(mensaje_asistente(respuesta))
            _atender_llamadas(registro, estado, respuesta.llamadas, max_llamadas)
            continue
        if respuesta.texto.strip():
            estado.mensajes.append(mensaje_asistente(respuesta))
            texto, motivo, truncado = respuesta.texto, "respuesta", respuesta.truncado
            break
        if estado.vacias:
            motivo = "respuesta"
            break
        estado.vacias += 1
        estado.mensajes.append({"role": "user", "content": PEDIDO_RESPUESTA_VACIA})
    else:
        final = _respuesta_final_forzada(cliente, estado)
        texto, truncado = final.texto, final.truncado
    return ResultadoAgente(
        texto=texto,
        traza=tuple(estado.traza),
        mensajes=tuple(estado.mensajes),
        tokens_entrada=estado.tokens_entrada,
        tokens_salida=estado.tokens_salida,
        segundos_modelo=estado.segundos_modelo,
        segundos=time.monotonic() - inicio,
        rondas=rondas,
        terminado_por=motivo,
        truncado=truncado,
    )


def _conversacion_inicial(pregunta: str | None, mensajes: Sequence[Mapping] | None, sistema: str) -> list[dict]:
    if mensajes is not None:
        # el aviso de «presupuesto agotado» de una ronda anterior no vale al continuar (el presupuesto se renueva)
        return [dict(m) for m in mensajes if not (m.get("role") == "user" and m.get("content") == PEDIDO_RESPONDER_YA)]
    if pregunta is None:
        raise ErrorDatos(
            "ERROR: el agente no recibió ni una pregunta ni una conversación previa.\n"
            "WHY: sin entrada no hay nada que analizar.\n"
            "FIX: pasar `pregunta` o `mensajes`."
        )
    return [{"role": "system", "content": sistema}, {"role": "user", "content": pregunta}]


def _pedir(cliente: ClienteLLM, registro: Registro, estado: _Estado, max_llamadas: int) -> RespuestaLLM:
    """Pide la siguiente respuesta; con el presupuesto agotado ya no ofrece herramientas."""
    herramientas = registro.esquemas()
    if estado.llamadas_hechas >= max_llamadas:
        herramientas = None
        if not _ya_se_pidio_responder(estado):
            estado.mensajes.append({"role": "user", "content": PEDIDO_RESPONDER_YA})
    respuesta = cliente.completar(estado.mensajes, herramientas)
    estado.sumar(respuesta)
    return respuesta


def _ya_se_pidio_responder(estado: _Estado) -> bool:
    return any(m.get("content") == PEDIDO_RESPONDER_YA for m in estado.mensajes if m.get("role") == "user")


def _respuesta_final_forzada(cliente: ClienteLLM, estado: _Estado) -> RespuestaLLM:
    if not _ya_se_pidio_responder(estado):
        estado.mensajes.append({"role": "user", "content": PEDIDO_RESPONDER_YA})
    respuesta = cliente.completar(estado.mensajes, None)
    estado.sumar(respuesta)
    estado.mensajes.append(mensaje_asistente(RespuestaLLM(respuesta.texto, (), 0, 0, 0.0)))
    return respuesta


def _atender_llamadas(
    registro: Registro, estado: _Estado, llamadas: Sequence[LlamadaHerramienta], max_llamadas: int
) -> None:
    for posicion, llamada in enumerate(llamadas):
        if posicion >= MAX_LLAMADAS_POR_RESPUESTA:
            # el protocolo exige una respuesta por cada llamada, pero la traza no se infla con cientos de pasos
            estado.mensajes.append({"role": "tool", "tool_call_id": llamada.id, "content": _error_demasiadas()})
            continue
        paso = _ejecutar_una(registro, estado, llamada, max_llamadas)
        estado.traza.append(paso)
        estado.mensajes.append({"role": "tool", "tool_call_id": llamada.id, "content": paso.texto})
        avisar(estado.observador, "paso", paso)
    if len(llamadas) > MAX_LLAMADAS_POR_RESPUESTA:
        ignoradas = len(llamadas) - MAX_LLAMADAS_POR_RESPUESTA
        paso = _paso_ignoradas(estado.primer_indice + len(estado.traza), ignoradas)
        estado.traza.append(paso)
        avisar(estado.observador, "paso", paso)


def avisar(observador: Observador | None, tipo: str, dato: object) -> None:
    """Notifica un evento al observador sin dejar que un fallo suyo interrumpa el análisis."""
    if observador is None:
        return
    with contextlib.suppress(Exception):  # la interfaz que observa no debe tumbar al agente
        observador(tipo, dato)


def _ejecutar_una(registro: Registro, estado: _Estado, llamada: LlamadaHerramienta, max_llamadas: int) -> PasoTraza:
    indice = estado.primer_indice + len(estado.traza)
    inicio = time.monotonic()
    clave = _clave(llamada)
    if estado.llamadas_hechas >= max_llamadas:
        return _paso_rechazado(indice, llamada, inicio, _error_presupuesto(max_llamadas), repetida=False)
    if clave in estado.vistas:
        return _paso_rechazado(indice, llamada, inicio, _error_repetida(llamada.nombre), repetida=True)
    resultado = registro.ejecutar(llamada.nombre, llamada.argumentos, llamada.argumentos_crudos)
    if not resultado.invalida:  # una llamada mal formada no gasta presupuesto ni cuenta como «ya consultada»
        estado.vistas.add(clave)
        estado.llamadas_hechas += 1
    return _paso(indice, llamada, resultado, time.monotonic() - inicio)


def _clave(llamada: LlamadaHerramienta) -> str:
    argumentos = llamada.argumentos if llamada.argumentos is not None else llamada.argumentos_crudos
    return f"{llamada.nombre}|{json.dumps(argumentos, sort_keys=True, ensure_ascii=False, default=str)}"


def _error_demasiadas() -> str:
    return (
        f"ERROR: demasiadas llamadas en una sola respuesta (el tope es {MAX_LLAMADAS_POR_RESPUESTA}).\n"
        "WHY: pedir cientos de consultas de golpe no es un análisis y satura al agente.\n"
        "FIX: pedir pocas consultas por ronda y con propósito."
    )


def _paso_ignoradas(indice: int, ignoradas: int) -> PasoTraza:
    mensaje = _error_demasiadas() + f"\n({ignoradas} llamadas quedaron sin ejecutar.)"
    return PasoTraza(indice, "(llamadas ignoradas)", None, False, mensaje, None, 0.0)


def _nombre_visible(nombre: object) -> str:
    return str(nombre)[:MAX_CHARS_NOMBRE]


def _paso(indice: int, llamada: LlamadaHerramienta, resultado: ResultadoHerramienta, segundos: float) -> PasoTraza:
    return PasoTraza(
        indice=indice,
        herramienta=_nombre_visible(llamada.nombre),
        argumentos=llamada.argumentos,
        ok=resultado.ok,
        texto=resultado.texto,
        contenido=resultado.contenido,
        segundos=segundos,
    )


def _paso_rechazado(indice: int, llamada: LlamadaHerramienta, inicio: float, mensaje: str, repetida: bool) -> PasoTraza:
    return PasoTraza(
        indice=indice,
        herramienta=_nombre_visible(llamada.nombre),
        argumentos=llamada.argumentos,
        ok=False,
        texto=mensaje,
        contenido=None,
        segundos=time.monotonic() - inicio,
        repetida=repetida,
    )


def _error_presupuesto(max_llamadas: int) -> str:
    return (
        f"ERROR: se agotó el presupuesto de {max_llamadas} llamadas a herramientas.\n"
        "WHY: el agente tiene un tope de consultas por análisis para acotar tiempo y costo.\n"
        "FIX: responder ahora con lo que ya se consultó y decir qué quedó sin revisar."
    )


def _error_repetida(nombre: str) -> str:
    return (
        f"ERROR: llamada repetida a «{nombre}» con los mismos argumentos.\n"
        "WHY: el resultado no cambia y ya está en la conversación.\n"
        "FIX: usar el resultado anterior o consultar con otros argumentos."
    )
