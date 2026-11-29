"""Verificador de cifras: cada cifra con unidad del informe debe poder rastrearse a lo que una herramienta devolvió."""

import json

import pytest

from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.verificador import extraer_cifras, valores_posibles, verificar_cifras


def paso(contenido: dict, ok=True, herramienta="ahorro", indice=1) -> PasoTraza:
    texto = json.dumps(contenido, ensure_ascii=False)
    return PasoTraza(indice, herramienta, {}, ok, texto, contenido if ok else None, 0.0)


def sin_respaldo(texto: str, *pasos: PasoTraza, pregunta: str = "") -> list[str]:
    return [c.texto for c in verificar_cifras(texto, list(pasos), pregunta=pregunta).sin_respaldo]


# --- lectura de números en español ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("1090", {1090.0}),
        ("1 090", {1090.0}),
        ("1 090", {1090.0}),
        ("1 090,50", {1090.5}),
        ("1.090,50", {1090.5}),
        ("1,090.50", {1090.5}),
        ("17,4", {17.4}),
        ("17.4", {17.4}),
        ("0,5", {0.5}),
        ("1.234.567", {1234567.0}),
        ("1.090", {1090.0, 1.09}),  # ambiguo: miles o decimal
        ("12,345", {12345.0, 12.345}),
    ],
)
def test_valores_posibles(texto, esperado):
    assert set(valores_posibles(texto)) == esperado


# --- extracción de cifras con unidad -------------------------------------------------------------------------


def _resumen(texto):
    return [(c.valor_texto, c.unidad) for c in extraer_cifras(texto)]


def test_soles_con_prefijo():
    assert _resumen("Ahorra S/ 1 090 al mes.") == [("1 090", "soles")]
    assert _resumen("Ahorra S/. 1090,50 al mes.") == [("1090,50", "soles")]


def test_dolares():
    assert _resumen("Cuesta US$ 278 más.") == [("278", "dolares")]


def test_energia_potencia_y_porcentaje_con_unidad_pegada_o_separada():
    assert _resumen("Marca 814 kWh/día y 17,4 kW; sube 22 % o 5%.") == [
        ("814", "energia"),
        ("17,4", "potencia"),
        ("22", "porcentaje"),
        ("5", "porcentaje"),
    ]


def test_reactiva():
    assert _resumen("Exceso de 23 572,7 kvarh.") == [("23 572,7", "reactiva")]


def test_por_ciento_escrito():
    assert _resumen("Un 12 por ciento más.") == [("12", "porcentaje")]


def test_sin_unidad_no_es_cifra_a_verificar():
    assert _resumen("El 12 de mayo de 2026, 3 tableros y 18 puntos, 7 láminas.") == []


def test_multiplicador_mil_y_millones():
    cifras = extraer_cifras("Ahorra S/ 13 mil al año y US$ 1,2 millones.")
    assert [c.valores for c in cifras] == [(13000.0,), (1200000.0,)]


# --- verificación contra la traza ----------------------------------------------------------------------------


def test_cifra_que_esta_en_la_herramienta_queda_respaldada():
    assert sin_respaldo("Ahorra S/ 1090 al mes.", paso({"soles_mes": 1090.0})) == []


def test_cifra_inventada_se_marca():
    assert sin_respaldo("Ahorra S/ 5000 al mes.", paso({"soles_mes": 1090.0})) == ["S/ 5000"]


def test_redondeo_a_los_decimales_mostrados_se_acepta():
    assert sin_respaldo("Marca 17,4 kW.", paso({"kw": 17.4382})) == []
    assert sin_respaldo("Marca 17 kW.", paso({"kw": 17.4382})) == []


def test_tolerancia_relativa_para_cifras_redondeadas_a_mano():
    assert sin_respaldo("Ahorra S/ 13 mil al año.", paso({"soles_anual": 13059.0})) == []
    assert sin_respaldo("Ahorra S/ 20 mil al año.", paso({"soles_anual": 13059.0})) == ["S/ 20 mil"]


def test_el_porcentaje_puede_venir_como_fraccion():
    assert sin_respaldo("Un 22 % más.", paso({"fraccion_en_punta": 0.22})) == []


def test_conversion_entre_kwh_y_mwh():
    assert sin_respaldo("Fueron 312,48 MWh.", paso({"kwh": 312480.0})) == []
    assert sin_respaldo("Fueron 312480 kWh.", paso({"mwh": 312.48})) == []


def test_conversion_entre_kw_y_mw():
    assert sin_respaldo("Pico de 0,55 MW.", paso({"kw": 550.0})) == []


def test_una_cifra_distinta_de_todas_las_de_la_herramienta_se_marca():
    assert sin_respaldo("Ahorra S/ 1090.", paso({"kw": 22.0})) == ["S/ 1090"]


def test_cifra_con_miles_ambiguos_se_acepta_si_cualquier_lectura_coincide():
    assert sin_respaldo("Marca 1.09 kW.", paso({"kw": 1.09})) == []
    assert sin_respaldo("Marca 1.090 kW.", paso({"kw": 1090.0})) == []


def test_las_cifras_dentro_del_texto_de_una_explicacion_tambien_valen():
    contenido = {"explicacion": "El alumbrado marca 17,4 kW de madrugada, unos S/ 1 090,50 al mes."}
    assert sin_respaldo("Gasta 17,4 kW y S/ 1 090,50.", paso(contenido)) == []


def test_un_paso_con_error_no_respalda_cifras():
    malo = paso({"soles": 1090.0}, ok=False)
    assert sin_respaldo("Ahorra S/ 1090.", malo) == ["S/ 1090"]


def test_las_cifras_de_la_pregunta_del_usuario_valen():
    assert sin_respaldo("Con tu límite de S/ 500 no alcanza.", pregunta="Tengo un presupuesto de S/ 500.") == []


def test_cada_cifra_respaldada_cita_su_fuente():
    r = verificar_cifras("Ahorra S/ 1090.", [paso({"soles": 1090.0}, herramienta="ahorro", indice=3)])
    assert r.cifras[0].respaldada and r.cifras[0].fuente == "ahorro (paso 3)" and r.cifras[0].paso == 3


def test_aprobado_solo_si_todas_estan_respaldadas():
    ok = verificar_cifras("Ahorra S/ 1090.", [paso({"soles": 1090.0})])
    mal = verificar_cifras("Ahorra S/ 9999.", [paso({"soles": 1090.0})])
    assert ok.aprobado and not mal.aprobado


def test_informe_sin_cifras_se_aprueba_pero_lo_dice():
    r = verificar_cifras("No se pudo determinar nada.", [paso({"x": 1})])
    assert r.aprobado and r.cifras == () and r.hay_cifras is False


def test_misma_cifra_repetida_en_el_texto_se_cuenta_cada_vez():
    assert len(verificar_cifras("S/ 1090 y de nuevo S/ 1090.", [paso({"soles": 1090.0})]).cifras) == 2


def test_numeros_negativos_en_la_herramienta_valen_por_su_magnitud():
    assert sin_respaldo("Cae 3,5 kW.", paso({"delta_kw": -3.5})) == []


def test_las_cifras_derivadas_por_el_modelo_se_detectan():
    # el modelo suma 700 + 390 = 1090: ninguna herramienta devolvió 1090
    assert sin_respaldo("Entre las dos ahorran S/ 1090.", paso({"a": 700.0, "b": 390.0})) == ["S/ 1090"]


def test_truncado_de_la_herramienta_no_rompe_la_extraccion():
    p = PasoTraza(
        1, "x", {}, True, '{"soles_a": 1090.0, "b": [1, 2, 3…[TRUNCADO: pida menos datos]', {"soles_a": 1090.0}, 0.0
    )
    assert sin_respaldo("S/ 1090.", p) == []


# --- hallazgos graves que el informe no puede omitir -----------------------------------------------------------


def _hallazgo(punto="S1 Alumbrado 1", severidad="alta", tipo="lectura_imposible"):
    return {"tipo": tipo, "punto": punto, "severidad": severidad, "explicacion": "x", "evidencia": {}}


def _paso_con_hallazgos(*hallazgos, ok=True):
    return paso(
        {"lecturas_imposibles": list(hallazgos), "otros": {"anidado": [{"x": 1}]}}, ok=ok, herramienta="calidad"
    )


def test_un_hallazgo_grave_que_el_informe_no_nombra_se_marca_como_omitido():
    r = verificar_cifras("Todo en orden con el chiller.", [_paso_con_hallazgos(_hallazgo())])
    assert r.omitidos == ("S1 Alumbrado 1",)
    assert not r.aprobado


def test_nombrar_el_punto_basta_aunque_cambien_las_mayusculas():
    r = verificar_cifras("Revisar s1 alumbrado 1: marca de más.", [_paso_con_hallazgos(_hallazgo())])
    assert r.omitidos == () and r.aprobado


def test_los_hallazgos_de_gravedad_media_o_baja_no_son_obligatorios():
    r = verificar_cifras(
        "Sin novedades.", [_paso_con_hallazgos(_hallazgo(severidad="media"), _hallazgo(severidad="baja"))]
    )
    assert r.omitidos == () and r.aprobado


def test_un_paso_fallido_no_obliga_a_nombrar_sus_hallazgos():
    r = verificar_cifras("Sin novedades.", [_paso_con_hallazgos(_hallazgo(), ok=False)])
    assert r.omitidos == ()


def test_los_omitidos_se_listan_sin_repetir_y_en_orden():
    pasos = [_paso_con_hallazgos(_hallazgo("B"), _hallazgo("A"), _hallazgo("B"))]
    assert verificar_cifras("Nada.", pasos).omitidos == ("B", "A")


def test_un_hallazgo_anidado_en_cualquier_estructura_tambien_cuenta():
    contenido = {"a": [{"b": {"hallazgos": [_hallazgo("Tablero X")]}}]}
    r = verificar_cifras("Nada.", [paso(contenido)])
    assert r.omitidos == ("Tablero X",)


def test_sin_hallazgos_en_la_traza_no_hay_omitidos():
    assert verificar_cifras("Nada.", [paso({"soles": 1.0})]).omitidos == ()


def test_un_punto_cuyo_nombre_es_prefijo_de_otro_no_se_da_por_mencionado():
    pasos = [_paso_con_hallazgos(_hallazgo("T-1"))]
    assert verificar_cifras("Revisar T-12 y T-1B.", pasos).omitidos == ("T-1",)
    assert verificar_cifras("Revisar T-1, por favor.", pasos).omitidos == ()
    assert verificar_cifras("Revisar (T-1).", pasos).omitidos == ()


def test_una_cifra_que_viene_de_la_pregunta_no_tiene_paso():
    r = verificar_cifras("Con S/ 500 alcanza.", [], pregunta="Tengo S/ 500.")
    assert r.cifras[0].respaldada and r.cifras[0].fuente == "pregunta" and r.cifras[0].paso is None
