"""F06: normalización de números y verificación de citas (cada cifra extraída debe estar en el texto fuente)."""

import pytest

from agente_energia.recibos import Recibo
from agente_energia.recibos.citas import cifras_del_texto, convencion_decimal, interpretaciones_numero, verificar_citas
from tests.recibos_ejemplos import JSON_A, JSON_B, JSON_C, TEXTO_A, TEXTO_B, TEXTO_C, copia


def rutas_no_citadas(datos, texto):
    return {c.ruta for c in verificar_citas(Recibo.model_validate(datos), texto)}


# ------------------------------------------------------------------------------- normalizador


@pytest.mark.parametrize(
    ("token", "esperado"),
    [
        ("1,234.56", (1234.56,)),  # formato inglés
        ("1.234,56", (1234.56,)),  # formato español
        ("9,999.99", (9999.99,)),
        ("999,999.99", (999999.99,)),
        ("1,234,567.89", (1234567.89,)),
        ("1.234.567,89", (1234567.89,)),
        ("1.234.567", (1234567.0,)),
        ("1,234,567", (1234567.0,)),
        ("12,50", (12.5,)),
        ("12.50", (12.5,)),
        ("0,5000", (0.5,)),
        ("0.18", (0.18,)),
        ("2026", (2026.0,)),
        ("007", (7.0,)),
        ("148.250", (148.25, 148250.0)),  # ambiguo: decimal o miles, se aceptan ambas
        ("1,234", (1.234, 1234.0)),
        ("0,500", (0.5,)),  # un grupo inicial en cero no puede ser de miles
    ],
)
def test_interpretaciones_de_un_numero(token, esperado):
    assert interpretaciones_numero(token) == pytest.approx(esperado)


@pytest.mark.parametrize("token", ["1.2.3", "1,23,456", "1.234,567,8", "12,34.5,6", "1,5.234", "", "abc"])
def test_los_tokens_mal_agrupados_no_tienen_interpretacion(token):
    assert interpretaciones_numero(token) == ()


@pytest.mark.parametrize(
    ("token", "convencion", "esperado"),
    [
        ("148.250", "punto", (148.25,)),  # con punto decimal, 148.250 es 148,25
        ("148.250", "coma", (148250.0,)),  # con coma decimal, 148.250 es 148 250
        ("1,234", "punto", (1234.0,)),
        ("1,234", "coma", (1.234,)),
        ("148.250", None, (148.25, 148250.0)),
        ("1,234.56", "coma", (1234.56,)),  # un token sin ambigüedad no depende de la convención
        ("12,50", "punto", (12.5,)),  # contradice la convención pero no tiene otra lectura
    ],
)
def test_la_convencion_del_documento_resuelve_los_tokens_ambiguos(token, convencion, esperado):
    assert interpretaciones_numero(token, convencion) == pytest.approx(esperado)


@pytest.mark.parametrize(
    ("texto", "esperada"),
    [
        (TEXTO_A, "punto"),
        (TEXTO_B, "coma"),
        (TEXTO_C, "punto"),
        ("Total 1.234,56 y 2,345.67", None),  # un voto por cada convención
        ("Solo enteros 12 345 y 2026", None),  # sin evidencia
        ("Cantidad 148.250 MWh, 1,234 kWh", None),  # solo tokens ambiguos
        ("Miles 1.234.567 y 2.345.678", "coma"),  # el punto repetido solo puede ser de miles
        ("Miles 1,234,567 y 12,345,678", "punto"),
    ],
)
def test_la_convencion_decimal_se_infiere_del_propio_texto(texto, esperada):
    assert convencion_decimal(texto) == esperada


def test_las_cifras_del_texto_usan_la_convencion_para_no_aceptar_una_conversion_de_unidad():
    cifras = cifras_del_texto(TEXTO_A)  # convención de punto decimal: «12.500 MWh» es 12,5
    assert 12.5 in cifras and 12500.0 not in cifras
    assert 12500.0 in cifras_del_texto("Cantidad 12.500 MWh")  # sin otra evidencia se aceptan ambas lecturas


def test_las_cifras_del_texto_incluyen_ambos_formatos_y_el_valor_absoluto():
    cifras = cifras_del_texto("Total 1,234.56 y 2.345,67; ajuste -10,50 y (25.00) o 8,00-")
    assert {1234.56, 2345.67, 10.5, 25.0, 8.0} <= cifras


def test_las_cifras_del_texto_con_formato_real_de_recibo():
    cifras = cifras_del_texto(TEXTO_A)
    assert {3500.0, 100000.0, 984.6, 12.5, 2025.0, 6454.6} <= cifras
    assert 4651.0 not in cifras


# ----------------------------------------------------------------------------- verificador


@pytest.mark.parametrize(
    ("datos", "texto"), [(JSON_A, TEXTO_A), (JSON_B, TEXTO_B), (JSON_C, TEXTO_C)], ids=["inglés", "coma", "fecha"]
)
def test_un_modelo_fiel_al_texto_no_deja_cifras_sin_citar(datos, texto):
    assert verificar_citas(Recibo.model_validate(datos), texto) == ()


def test_una_cifra_inventada_se_marca_con_su_ruta():
    datos = copia(JSON_A)
    datos["facturas"][0]["conceptos"][1]["importe"] = 3501.0
    assert rutas_no_citadas(datos, TEXTO_A) == {"facturas[0].conceptos[1].importe"}


def test_la_cifra_no_citada_lleva_su_valor():
    datos = copia(JSON_B)
    datos["facturas"][0]["total"] = 4999.99
    (cifra,) = verificar_citas(Recibo.model_validate(datos), TEXTO_B)
    assert cifra.ruta == "facturas[0].total" and cifra.valor == pytest.approx(4999.99)


def test_una_cifra_calculada_por_el_modelo_se_marca_aunque_sea_correcta():
    texto = TEXTO_A.replace("Sub Total US$ 4,650.00\n", "")
    assert rutas_no_citadas(JSON_A, texto) == {"facturas[0].subtotal"}


def test_una_conversion_de_unidad_hecha_por_el_modelo_se_marca():
    texto = TEXTO_A.replace("(MWh): 100.000", "(MWh): 100.50")
    datos = copia(JSON_A)
    datos["energia_activa_total"] = {"valor": 100.5, "unidad": "MWh"}
    assert "energia_activa_total.valor" not in rutas_no_citadas(datos, texto)
    datos["energia_activa_total"] = {"valor": 100500.0, "unidad": "kWh"}  # convirtió él, no el texto
    assert "energia_activa_total.valor" in rutas_no_citadas(datos, texto)


def test_convertir_mwh_a_kwh_una_cantidad_de_tres_decimales_se_detecta_por_la_convencion_del_texto():
    datos = copia(JSON_A)
    datos["energia_punta"] = {"valor": 12500.0, "unidad": "kWh"}  # el texto dice «12.500 MWh» (12,5 MWh)
    assert rutas_no_citadas(datos, TEXTO_A) == {"energia_punta.valor"}


def test_el_formato_de_miles_del_texto_no_importa_para_citar():
    datos = copia(JSON_B)
    datos["energia_activa_total"]["valor"] = 10000.0  # el texto trae «10.000,00»
    assert rutas_no_citadas(datos, TEXTO_B) == set()


def test_un_valor_negativo_se_cita_por_su_valor_absoluto():
    datos = copia(JSON_B)
    datos["facturas"][0]["conceptos"][2]["importe"] = -12.5
    assert rutas_no_citadas(datos, TEXTO_B) == set()


def test_un_numero_con_mas_decimales_que_el_texto_no_se_acepta_si_difiere():
    datos = copia(JSON_B)
    datos["facturas"][0]["conceptos"][0]["precio_unitario"] = 0.51
    assert rutas_no_citadas(datos, TEXTO_B) == {"facturas[0].conceptos[0].precio_unitario"}


def test_las_cifras_de_la_lista_de_totales_a_pagar_se_verifican():
    datos = copia(JSON_A)
    datos["totales_a_pagar"][0]["importe"] = 1.5
    assert rutas_no_citadas(datos, TEXTO_A) == {"totales_a_pagar[0].importe"}


# -------------------------------------------------------------------------------- el periodo


def test_el_mes_se_cita_por_su_nombre_aunque_el_texto_no_tenga_el_numero():
    # «Marzo 2025» no contiene ningún «3» como cifra suelta de periodo
    assert "periodo.mes" not in rutas_no_citadas(JSON_A, TEXTO_A)


def test_un_mes_que_el_texto_no_dice_se_marca():
    datos = copia(JSON_A)
    datos["periodo"]["mes"] = 5
    assert rutas_no_citadas(datos, TEXTO_A) == {"periodo.mes"}


def test_el_mes_se_cita_por_una_fecha_numerica():
    assert verificar_citas(Recibo.model_validate(JSON_C), TEXTO_C) == ()
    datos = copia(JSON_C)
    datos["periodo"]["mes"] = 7
    assert rutas_no_citadas(datos, TEXTO_C) == {"periodo.mes"}


@pytest.mark.parametrize(
    ("mes", "fragmento"),
    [
        (8, "Billing period: August 2025"),
        (8, "Mes: AGO 2025"),
        (8, "Periodo: Agosto de 2025"),
        (9, "Setiembre 2025"),
        (9, "Septiembre 2025"),
        (9, "Sep-2025"),
        (12, "Dic. 2025"),
        (5, "Mayo 2025"),
        (11, "2025-11"),
    ],
)
def test_el_mes_se_cita_con_nombre_completo_abreviatura_o_fecha_en_cualquier_idioma(mes, fragmento):
    datos = copia(JSON_C)
    datos["periodo"] = {"mes": mes, "anio": 2025}
    texto = fragmento + "\n" + TEXTO_C.replace("04/2025", "")
    assert rutas_no_citadas(datos, texto) == set()


def test_el_anio_se_verifica_como_cualquier_otra_cifra():
    datos = copia(JSON_A)
    datos["periodo"]["anio"] = 2031
    assert rutas_no_citadas(datos, TEXTO_A) == {"periodo.anio"}


def test_un_nombre_de_mes_dentro_de_otra_palabra_no_cuenta():
    datos = copia(JSON_C)
    datos["periodo"]["mes"] = 3  # «mar» está dentro de «Marcos», no es un mes
    texto = TEXTO_C.replace("04/2025", "") + "Cliente Marcos 2025"
    assert "periodo.mes" in rutas_no_citadas(datos, texto)
