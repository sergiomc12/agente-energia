"""Errores del dominio. Todo mensaje sigue el formato ERROR / WHY / FIX para saber qué hacer."""


class ErrorDatos(ValueError):
    """Un dato o una entrada no son válidos y producir una cifra con ellos sería engañoso."""
