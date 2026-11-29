"""Verificador de cifras ante los hallazgos de la revisión independiente: trazas realistas, formatos y nombres."""

import json
import random

import pytest

from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.verificador import extraer_cifras, valores_posibles, verificar_cifras


def paso(contenido: dict, ok=True, herramienta="herramienta", indice=1) -> PasoTraza:
    return PasoTraza(
        indice, herramienta, {}, ok, json.dumps(contenido, ensure_ascii=False), contenido if ok else None, 0.0
    )


def sin_respaldo(texto: str, *pasos: PasoTraza, pregunta: str = "") -> list[str]:
    return [c.texto for c in verificar_cifras(texto, list(pasos), pregunta=pregunta).sin_respaldo]


def hallazgo(punto="S1 Alumbrado 1", severidad="alta") -> dict:
    return {"tipo": "lectura_imposible", "punto": punto, "severidad": severidad}


# --- contra una traza realista: muchos números de todo tipo, no uno solo -----------------------------------------


def traza_realista() -> list[PasoTraza]:
    energia = {
        "punto": "S1 General",
        "dispositivo": "Analizador de red - 4000A",
        "meses": [
            {
                "mes": f"2026-{m:02d}",
                "kwh": 36000.0 + 137.5 * m,
                "kwh_en_punta": 7000.0 + 21.25 * m,
                "pct_en_punta": 19.5 + m / 10,
                "dias_con_datos": 30,
            }
            for m in range(4, 8)
        ],
    }
    resumen = {
        "periodo": {"desde": "2026-04-01 00:00", "hasta": "2026-07-09 23:59", "dias": 100},
        "cadencia_min": 1.0,
        "puntos": [
            {"punto": "S1 Chiller", "tablero": "T1", "kw_medio": 84.3, "kw_maximo": 211.9},
            {"punto": "S1 Alumbrado 1", "tablero": "T2", "kw_medio": 51.2, "kw_maximo": 99.8},
        ],
        "carga": {"duplicados_eliminados": 421, "ceros_falsos": 188},
    }
    demanda = {"punto": "S1 General", "demanda_maxima_kw": 318.1, "intervalo_termina": "2026-04-08 15:15"}
    return [paso(c, herramienta=f"h{i}", indice=i) for i, c in enumerate([energia, resumen, demanda], 1)]


@pytest.mark.parametrize(
    ("plantilla", "valores", "maximo"),
    [
        ("Hay {} %.", range(1, 101), 0.10),
        ("Marca {} kW.", range(1, 1000), 0.05),
        ("Ahorra S/ {}.", range(1000, 10000), 0.01),
        ("Gasta {} kWh.", range(10000, 100000, 7), 0.01),
    ],
)
def test_las_cifras_inventadas_casi_nunca_pasan_contra_una_traza_realista(plantilla, valores, maximo):
    traza = traza_realista()
    aceptadas = sum(not verificar_cifras(plantilla.format(v), traza).sin_respaldo for v in valores)
    assert aceptadas / len(valores) <= maximo


@pytest.mark.parametrize(
    ("informe", "contenido"),
    [
        ("Ahorra S/ 1090.", {"kwh": 1090.0}),  # soles respaldados por kWh
        ("Hay 30 %.", {"inicio": "2026-04-30 12:00"}),  # una fecha no respalda un porcentaje
        ("Hay 600 kW.", {"dispositivo": "Analizador 600A"}),  # el nombre del aparato no es una potencia
        ("Hay 4 MW.", {"dispositivo": "Analizador 4000A"}),
        ("Gasta 1105 kWh.", {"kwh": 1090.0}),  # ni un 2 % de holgura: 1105 no es 1090
        ("Cuesta S/ 1111.", {"soles_mes": 1090.0}),
        ("Marca 0 kW.", {"kw": 0.3}),
        ("Hay 30 %.", {"kwh": 3000.0}),  # kWh no respalda porcentajes
    ],
)
def test_una_cifra_no_se_respalda_con_otro_campo_otra_unidad_ni_con_holgura(informe, contenido):
    assert verificar_cifras(informe, [paso(contenido)]).sin_respaldo != ()


def test_la_pregunta_solo_respalda_cifras_de_su_propia_unidad():
    assert sin_respaldo("Gasta 500 kWh.", pregunta="Mi tope es S/ 500.") == ["500 kWh"]


@pytest.mark.parametrize("informe", ["Ahorra S/ 1 090,5.", "Ahorra S/ 1090,5.", "Ahorra S/ 1.090,5."])
def test_el_redondeo_mostrado_se_acepta(informe):
    assert sin_respaldo(informe, paso({"soles_mes": 1090.52})) == []


def test_una_cifra_redonda_se_acepta_solo_dentro_de_su_redondeo():
    assert sin_respaldo("Gasta unos 36.000 kWh.", paso({"kwh": 36160.4})) == []
    assert sin_respaldo("Gasta unos 36.000 kWh.", paso({"kwh": 36600.0})) == ["36.000 kWh"]
    assert sin_respaldo("Cuesta S/ 1100.", paso({"soles_mes": 1090.0})) == []


def test_los_multiplicadores_toleran_solo_su_propio_redondeo():
    assert sin_respaldo("Ahorra S/ 13 mil al año.", paso({"soles_anual": 12600.0})) == []
    assert sin_respaldo("Ahorra S/ 13 mil al año.", paso({"soles_anual": 13490.0})) == []
    assert sin_respaldo("Ahorra S/ 13 mil al año.", paso({"soles_anual": 14000.0})) == ["S/ 13 mil"]
    assert sin_respaldo("Gana S/ 1,2 millones.", paso({"soles_anual": 1180000.0})) == []


def test_los_montos_anidados_heredan_la_unidad_de_su_clave():
    contenido = {"soles_mes": {"sin_igv": 1090.0, "con_igv": 1286.2}}
    assert sin_respaldo("Ahorra S/ 1090 sin IGV y S/ 1286,2 con IGV.", paso(contenido)) == []


# --- lectura de números ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("numero", ["17.438219", "0.0000001", "1.48123456", "123456.789012"])
def test_los_numeros_con_muchos_decimales_no_se_parten_en_trozos(numero):
    valor = float(numero)
    assert sin_respaldo(f"Marca {numero.replace('.', ',')} kW.", paso({"kw": valor})) == []
    trozo = int(numero.split(".")[1][-3:])
    if trozo > 20:  # un trozo suelto como 219 no debe respaldar «219 kW»
        assert sin_respaldo(f"Marca {trozo} kW.", paso({"kw": valor})) != []


@pytest.mark.parametrize(
    "texto", ["Ahorra S/ 1.234,567.8", "Ahorra S/ 1,234.567,8", "Ahorra S/ 0,828.701,35", "S/ 1.500,300.500"]
)
def test_los_separadores_mezclados_nunca_hacen_explotar_al_verificador(texto):
    verificar_cifras(texto, [paso({"soles_mes": 1.0})])
    verificar_cifras("Marca 1 kW.", [paso({"nota": texto, "kw": 1.0})])


def test_un_numero_ilegible_no_tiene_lecturas():
    assert valores_posibles("1.234567.8") == ()


def test_fuzz_el_verificador_nunca_lanza():
    azar = random.Random(7)
    alfabeto = "0123456789.,    kWhS/%-yamil"
    for _ in range(3000):
        texto = "".join(azar.choice(alfabeto) for _ in range(azar.randint(1, 40)))
        verificar_cifras(texto, [paso({"soles_mes": 1.0, "nota": texto})])


@pytest.mark.parametrize("separador", [" ", " ", " ", " ", " "])
def test_los_espacios_de_miles_unicode_se_leen_como_un_solo_numero(separador):
    assert [c.valores for c in extraer_cifras(f"Gasta 987{separador}654 kWh.")] == [(987654.0,)]


# --- unidades -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "informe", ["Gasta 36160 kwh.", "Gasta 36160 KWH.", "Marca 17,4 Kw.", "Ahorra 1090 Soles.", "Ahorra s/ 1090."]
)
def test_las_unidades_se_reconocen_sin_importar_las_mayusculas(informe):
    assert extraer_cifras(informe) != []


@pytest.mark.parametrize(
    ("informe", "unidad"),
    [
        ("Hay 12 kvar.", "potencia_reactiva"),
        ("Hay 12 kVAr.", "potencia_reactiva"),
        ("Hay 12 kVA.", "aparente"),
        ("Cuesta 300 USD.", "dolares"),
        ("Cuesta USD 300.", "dolares"),
        ("Son 1,2 millones de soles.", "soles"),
        ("Son 3 mil de kWh.", "energia"),
        ("Exceso de 23 kvarh.", "reactiva"),
    ],
)
def test_unidades_y_formas_que_antes_no_se_extraian(informe, unidad):
    assert [c.unidad for c in extraer_cifras(informe)] == [unidad]


def test_un_rango_con_unidad_compartida_verifica_ambos_extremos():
    assert [(c.valor_texto, c.unidad) for c in extraer_cifras("Entre 5 y 7 kW.")] == [
        ("5", "potencia"),
        ("7", "potencia"),
    ]
    assert [c.valor_texto for c in extraer_cifras("De 987 a 988 kWh.")] == ["987", "988"]
    assert sin_respaldo("Entre 5 y 9 kW.", paso({"kw": 7.0})) == ["5 kW", "9 kW"]


# --- hallazgos graves omitidos ----------------------------------------------------------------------------------


def test_lo_que_el_truncado_dejo_fuera_no_es_obligatorio_mencionarlo():
    visible = {"lecturas_imposibles": [hallazgo("S1 Alumbrado 1")], "_recortado": True}
    completo = {"lecturas_imposibles": [hallazgo("S1 Alumbrado 1"), hallazgo("S1 Chiller")]}
    p = PasoTraza(1, "calidad", {}, True, json.dumps(visible), completo, 0.0)
    assert verificar_cifras("Revisar S1 Alumbrado 1.", [p]).omitidos == ()


@pytest.mark.parametrize(
    ("informe", "omitido"),
    [
        ("Revisar _S1 Chiller_ de inmediato.", False),
        ("Revisar **S1 Chiller** de inmediato.", False),
        ("Revisar S1  Chiller.", False),
        ("Revisar S1 Chiller.", False),
        ("Revisar S1\nChiller.", False),
        ("Revisar S1 Chiller 2 solamente.", True),  # es otro punto: el nombre corto no queda mencionado
        ("Revisar S1 Chiller 2 y también S1 Chiller.", False),
    ],
)
def test_la_mencion_de_un_punto_tolera_formato_pero_no_se_confunde_con_otro_punto(informe, omitido):
    contenido = {"hallazgos": [hallazgo("S1 Chiller")], "otros": [{"punto": "S1 Chiller 2"}]}
    assert (verificar_cifras(informe, [paso(contenido)]).omitidos != ()) is omitido


def test_una_tilde_omitida_o_normalizada_distinto_no_bloquea_el_informe():
    contenido = {"hallazgos": [hallazgo("Cámara fría")]}
    assert verificar_cifras("Revisar Camara fria.", [paso(contenido)]).omitidos == ()
    assert verificar_cifras("Revisar Cámara fría.", [paso(contenido)]).omitidos == ()
