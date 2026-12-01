"""Planos sintéticos para las pruebas del lector de unifilares: ningún dato de un cliente real.

El constructor vive en el paquete (`sintetico.plano`) porque también sirve para generar un ejemplo que cualquiera pueda
probar con `--unifilar`; aquí solo se reexporta con el nombre que usan las pruebas.
"""

from agente_energia.sintetico.plano import tabla_de_alimentadores as tabla_sintetica

__all__ = ["tabla_sintetica"]
