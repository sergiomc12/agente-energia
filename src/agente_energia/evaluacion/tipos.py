"""Tipos del arnés de evaluación: qué se evalúa, los casos con su verdad oculta y lo que responde cada sistema."""

from dataclasses import dataclass

from agente_energia.agente.contexto import ContextoLocal
from agente_energia.modelos import Hallazgo
from agente_energia.sintetico.generador import AnomaliaInyectada

# las cuatro anomalías que inyecta el generador sintético y cuya verdad se conoce
TIPOS_EVALUADOS = ("consumo_nocturno", "pico_hora_punta", "contador_plano", "lectura_imposible")


@dataclass(frozen=True)
class Caso:
    """Un local con su verdad. Los sistemas reciben solo `contexto`: la verdad nunca viaja con él."""

    nombre: str
    contexto: ContextoLocal | None
    verdad: tuple[AnomaliaInyectada, ...]


@dataclass(frozen=True)
class RespuestaDeSistema:
    hallazgos: tuple[Hallazgo, ...]
    segundos: float
    tokens_entrada: int
    tokens_salida: int
    items_invalidos: int = 0  # elementos de la respuesta del modelo que no se pudieron leer
    muestra_invalida: str = ""  # final de la respuesta cuando hubo elementos ilegibles, para ver qué pasó
    aprobado: bool | None = None  # solo el agente: pasó el verificador y el revisor
    cifras: int = 0
    cifras_respaldadas: int = 0
