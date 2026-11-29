import pytest

from agente_energia.formato import numero_es, soles_es


@pytest.mark.parametrize(
    ("valor", "decimales", "esperado"),
    [
        (22500.5, 1, "22.500,5"),
        (1090, 0, "1.090"),
        (0.3, 2, "0,30"),
        (-1234567.891, 2, "-1.234.567,89"),
        (float("nan"), 0, "n/d"),
        (float("inf"), 1, "n/d"),
    ],
)
def test_numero_es_usa_punto_de_miles_y_coma_decimal(valor, decimales, esperado):
    assert numero_es(valor, decimales) == esperado


def test_soles_es_lleva_dos_decimales_y_el_simbolo():
    assert soles_es(1090) == "S/ 1.090,00"
