"""Formato de números para los textos que lee una persona (separadores a la manera hispana)."""

import math


def numero_es(valor: float, decimales: int = 0) -> str:
    """Número con punto de miles y coma decimal: 22500.5 -> «22.500,5» (con 1 decimal). NaN e infinito: «n/d»."""
    if not math.isfinite(valor):
        return "n/d"
    texto = f"{valor:,.{decimales}f}"
    return texto.translate(str.maketrans({",": ".", ".": ","}))


def soles_es(valor: float) -> str:
    """Monto en soles con dos decimales: 1090 -> «S/ 1.090,00»."""
    return f"S/ {numero_es(valor, 2)}"


def dolares_es(valor: float) -> str:
    """Monto en dólares con dos decimales: 1090 -> «US$ 1.090,00»."""
    return f"US$ {numero_es(valor, 2)}"
