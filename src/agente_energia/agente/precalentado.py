"""Hace de antemano los cálculos lentos para que la primera pregunta no los espere.

Con un año de lecturas por minuto, las anomalías, la reactiva y la calidad tardan decenas de segundos la primera vez;
después salen de la caché del contexto. Un fallo aquí no importa: la herramienta lo repetirá y lo explicará.
"""

from agente_energia.agente.catalogo import crear_registro
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.contexto_recibos import ContextoRecibos

SIN_ARGUMENTOS_OBLIGATORIOS = (
    "calidad_de_datos",
    "detectar_anomalias",
    "analizar_reactiva",
    "priorizar_acciones",
    "proyectar_consumo",
    "dias_sobre_la_base",
)


def precalentar(contexto: ContextoLocal | ContextoRecibos) -> None:
    registro = crear_registro(contexto)
    for nombre in SIN_ARGUMENTOS_OBLIGATORIOS:
        if nombre in registro.nombres:
            registro.ejecutar(nombre, {})
    if "comparar_meses" in registro.nombres:
        meses = registro.ejecutar("energia_mensual", {}).contenido["meses"]
        if len(meses) > 1:
            registro.ejecutar("comparar_meses", {"mes_a": meses[-2]["mes"], "mes_b": meses[-1]["mes"]})
