"""Modelos compartidos entre herramientas, agente e interfaz."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

TipoHallazgo = Literal[
    "lectura_imposible",
    "huecos",
    "consumo_nocturno",
    "pico_hora_punta",
    "contador_plano",
    "fase_muerta",
    "exceso_reactiva",
    "desviacion_sostenida",
    "banco_condensadores",
]
Severidad = Literal["alta", "media", "baja"]


class Hallazgo(BaseModel):
    """Algo que una herramienta encontró, con la evidencia que lo respalda."""

    model_config = ConfigDict(frozen=True)

    tipo: TipoHallazgo
    punto: str
    severidad: Severidad
    explicacion: str
    evidencia: dict[str, float | int | str] = Field(default_factory=dict)
    inicio: datetime | None = None
    fin: datetime | None = None
