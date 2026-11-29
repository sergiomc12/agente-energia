"""F06: lectura de recibos de electricidad (PDF -> JSON validado con reconciliación aritmética).

Flujo: `leer_texto_pdf` -> `extraer_recibo` (modelo de lenguaje inyectable, que solo transcribe) -> verificación de
citas y `verificar_recibo` (aritmética determinista). `Recibo.energia_mensual_kwh` y `serie_energia_kwh` entregan la
energía mensual en kWh para conciliar contra los medidores (F13).
"""

from agente_energia.recibos.citas import CifraNoCitada, TextoNoCitado, verificar_citas, verificar_unidades_y_monedas
from agente_energia.recibos.esquema import (
    Concepto,
    EnergiaMensual,
    Factura,
    Medida,
    Periodo,
    Recibo,
    TotalAPagar,
    serie_energia_kwh,
)
from agente_energia.recibos.extraccion import (
    ResultadoArchivo,
    ResultadoRecibo,
    extraer_lote,
    extraer_recibo,
)
from agente_energia.recibos.pdf import leer_texto_pdf
from agente_energia.recibos.reconciliacion import (
    Discrepancia,
    ResultadoReconciliacion,
    Tolerancias,
    verificar_recibo,
)

__all__ = [
    "CifraNoCitada",
    "Concepto",
    "Discrepancia",
    "EnergiaMensual",
    "Factura",
    "Medida",
    "Periodo",
    "Recibo",
    "ResultadoArchivo",
    "ResultadoRecibo",
    "ResultadoReconciliacion",
    "Tolerancias",
    "TextoNoCitado",
    "TotalAPagar",
    "extraer_lote",
    "extraer_recibo",
    "leer_texto_pdf",
    "serie_energia_kwh",
    "verificar_citas",
    "verificar_recibo",
    "verificar_unidades_y_monedas",
]
