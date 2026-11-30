"""Arnés de evaluación (F12): casos con verdad oculta, tres sistemas comparables y métricas honestas."""

import json

import pandas as pd
import pytest

from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.mensajes import LlamadaHerramienta, RespuestaLLM
from agente_energia.agente.revisor import CRITERIOS
from agente_energia.errores import ErrorDatos
from agente_energia.evaluacion.arnes import (
    MAX_CHARS_POR_PEDIDO,
    MAX_MUESTRA_INVALIDA,
    evaluar,
    generar_casos,
    guardar_json,
    leer_hallazgos_json,
    resumen_horario,
    resumenes_por_punto,
    sistema_agente,
    sistema_linea_base,
    sistema_llm_solo,
    tabla_markdown,
)
from agente_energia.evaluacion.tipos import TIPOS_EVALUADOS, Caso, RespuestaDeSistema


@pytest.fixture(scope="module")
def casos():
    return generar_casos(sedes=2, dias=14, semillas=(1,), inicio="2026-05-04")


def texto(t: str, tokens=(10, 5)) -> RespuestaLLM:
    return RespuestaLLM(t, (), tokens[0], tokens[1], 0.5)


# --- casos --------------------------------------------------------------------------------------------------


def test_se_genera_un_caso_por_sede_y_semilla_con_su_propia_verdad(casos):
    assert [c.nombre for c in casos] == ["semilla1-S1", "semilla1-S2"]
    for caso in casos:
        sede = caso.nombre.split("-")[1]
        assert {a.sede for a in caso.verdad} == {sede}
        assert {a.tipo for a in caso.verdad} == set(TIPOS_EVALUADOS)
        assert all(p.startswith(f"{sede} ") for p in caso.contexto.puntos)


def test_la_verdad_no_viaja_dentro_del_contexto_que_ven_los_sistemas(casos):
    verdad = {a.detalle for c in casos for a in c.verdad}
    volcado = (
        repr(casos[0].contexto.df.head(200).to_dict()) + repr(casos[0].contexto.reporte) + casos[0].contexto.nombre
    )
    assert not any(detalle in volcado for detalle in verdad)


# --- lectura de la respuesta de un modelo -------------------------------------------------------------------


JSON_BUENO = (
    '[{"tipo": "consumo_nocturno", "punto": "S1 Chiller", "inicio": "2026-05-05 01:00", "fin": "2026-05-05 04:00"},'
    ' {"tipo": "contador_plano", "punto": "S1 Alumbrado 2", "inicio": "2026-05-06 10:00", "fin": "2026-05-06 13:00"}]'
)


def test_se_lee_un_bloque_json_con_cercos_de_codigo_y_texto_alrededor():
    hallazgos, invalidos = leer_hallazgos_json("Informe...\n```json\n" + JSON_BUENO + "\n```\nFin.")
    assert invalidos == 0 and [(h.tipo, h.punto) for h in hallazgos] == [
        ("consumo_nocturno", "S1 Chiller"),
        ("contador_plano", "S1 Alumbrado 2"),
    ]
    assert hallazgos[0].inicio == pd.Timestamp("2026-05-05 01:00") and hallazgos[0].fin == pd.Timestamp(
        "2026-05-05 04:00"
    )


def test_se_lee_el_ultimo_arreglo_json_si_no_hay_cercos():
    hallazgos, _ = leer_hallazgos_json("Primero [1, 2] y luego " + JSON_BUENO)
    assert len(hallazgos) == 2


@pytest.mark.parametrize(
    "malo",
    [
        '[{"tipo": "inventado", "punto": "A", "inicio": "2026-05-05 01:00", "fin": "2026-05-05 04:00"}]',
        '[{"tipo": "consumo_nocturno", "punto": "A", "inicio": "ayer", "fin": "2026-05-05 04:00"}]',
        '[{"tipo": "consumo_nocturno", "inicio": "2026-05-05 01:00", "fin": "2026-05-05 04:00"}]',
        '[{"tipo": "consumo_nocturno", "punto": "A", "inicio": "2026-05-05 04:00", "fin": "2026-05-05 01:00"}]',
        '[5, "x", null]',
    ],
)
def test_los_elementos_invalidos_se_descartan_y_se_cuentan(malo):
    hallazgos, invalidos = leer_hallazgos_json(malo)
    assert hallazgos == [] and invalidos >= 1


@pytest.mark.parametrize("sin_json", ["", "no hay nada", "{not json", '{"tipo": "x"}'])
def test_sin_un_arreglo_json_valido_no_hay_hallazgos_y_se_cuenta_como_invalido(sin_json):
    hallazgos, invalidos = leer_hallazgos_json(sin_json)
    assert hallazgos == [] and invalidos == 1


def test_un_arreglo_vacio_es_una_respuesta_valida_de_cero_anomalias():
    assert leer_hallazgos_json("```json\n[]\n```") == ([], 0)


# --- resumen horario para el modelo sin herramientas --------------------------------------------------------


def test_el_resumen_horario_trae_todos_los_puntos_y_cabe_en_un_contexto_razonable(casos):
    resumen = resumen_horario(casos[0].contexto)
    for punto in casos[0].contexto.puntos:
        assert punto in resumen
    assert 10_000 < len(resumen) < 90_000


def test_cada_fila_del_resumen_horario_lleva_el_anio_para_que_el_modelo_no_tenga_que_inventarlo(casos):
    # medido el 29-nov-2026: sin el año en la tabla el modelo ubicaba bien la anomalía pero la fechaba en 2024 o 2025,
    # y el emparejador la descartaba: la evaluación medía un defecto de la tabla, no del modelo
    for _, bloque in resumenes_por_punto(casos[0].contexto):
        filas = bloque.splitlines()[2:]
        assert filas and all(fila.startswith("2026-") for fila in filas)


def test_el_resumen_horario_no_calcula_nada_por_el_modelo_ni_lleva_etiquetas(casos):
    resumen = resumen_horario(casos[0].contexto).lower()
    assert "anomal" not in resumen and "sospech" not in resumen and "imposible" not in resumen


# --- sistemas -----------------------------------------------------------------------------------------------


def test_la_linea_base_estadistica_encuentra_las_cuatro_anomalias_sin_falsos_positivos(casos):
    res = evaluar({"linea_base": sistema_linea_base}, casos)["linea_base"]
    assert res.total.recall == 1.0 and res.total.precision == 1.0
    assert res.aguas_arriba == 4  # el mismo evento de cada chiller, visto también por su medidor general
    assert set(res.por_tipo) == set(TIPOS_EVALUADOS)
    assert res.fallidas == 0 and len(res.corridas) == len(casos)


def test_el_llm_solo_se_puntua_con_lo_que_responde_y_mide_sus_falsos_positivos(casos):
    caso = casos[0]
    verdad = next(a for a in caso.verdad if a.tipo == "consumo_nocturno")
    acierto = {"tipo": "consumo_nocturno", "punto": verdad.punto, "inicio": str(verdad.inicio), "fin": str(verdad.fin)}
    inventada = {
        "tipo": "pico_hora_punta",
        "punto": "S1 General",
        "inicio": "2026-05-09 19:00",
        "fin": "2026-05-09 19:30",
    }
    cliente = ClienteGuionado([texto("```json\n" + json.dumps([acierto, inventada]) + "\n```", tokens=(900, 80))])
    respuesta = sistema_llm_solo(cliente, max_chars_por_pedido=10**9)(caso)
    assert respuesta.tokens_entrada == 900 and len(respuesta.hallazgos) == 2
    res = evaluar({"llm": lambda c: respuesta}, [caso])["llm"]
    assert res.total.verdaderos_positivos == 1 and res.total.falsos_positivos == 1
    assert res.total.falsos_negativos == len(caso.verdad) - 1


def test_el_llm_solo_recibe_el_resumen_y_no_tiene_herramientas(casos):
    cliente = ClienteGuionado([texto("[]")])
    sistema_llm_solo(cliente, max_chars_por_pedido=10**9)(casos[0])
    mensajes, herramientas = cliente.pedidos[0]
    assert herramientas is None and "S1 Chiller" in mensajes[1]["content"]
    assert not any(a.detalle in json.dumps(mensajes) for a in casos[0].verdad)


def _encabezados_de_punto(mensaje: str) -> list[str]:
    return [linea for linea in mensaje.splitlines() if linea.startswith("## ")]


def test_si_las_mediciones_no_caben_en_un_pedido_el_llm_solo_las_parte_por_punto_y_junta_los_hallazgos(casos):
    caso = casos[0]
    puntos = list(caso.contexto.puntos)
    verdad = next(a for a in caso.verdad if a.tipo == "contador_plano")
    acierto = {"tipo": "contador_plano", "punto": verdad.punto, "inicio": str(verdad.inicio), "fin": str(verdad.fin)}
    respuestas = [texto("```json\n[]\n```", tokens=(100, 10)) for _ in puntos]
    respuestas[0] = texto("```json\n" + json.dumps([acierto]) + "\n```", tokens=(100, 10))
    cliente = ClienteGuionado(respuestas)

    respuesta = sistema_llm_solo(cliente, max_chars_por_pedido=1)(caso)

    assert len(cliente.pedidos) == len(puntos)
    vistos = [_encabezados_de_punto(mensajes[1]["content"]) for mensajes, _ in cliente.pedidos]
    assert all(len(v) == 1 for v in vistos) and {v[0] for v in vistos} == {f"## {p}" for p in puntos}
    assert respuesta.tokens_entrada == 100 * len(puntos) and respuesta.tokens_salida == 10 * len(puntos)
    assert [h.tipo for h in respuesta.hallazgos] == ["contador_plano"]


def test_el_llm_solo_agrupa_puntos_mientras_quepan_en_un_pedido(casos):
    caso = casos[0]
    cliente = ClienteGuionado([texto("[]") for _ in caso.contexto.puntos])
    sistema_llm_solo(cliente, max_chars_por_pedido=10**9)(caso)
    assert len(cliente.pedidos) == 1
    assert len(_encabezados_de_punto(cliente.pedidos[0][0][1]["content"])) == len(caso.contexto.puntos)


def test_si_falla_un_tramo_del_llm_solo_falla_la_corrida_entera_y_no_se_puntua_a_medias(casos):
    caso = casos[0]
    cliente = ClienteGuionado([texto("[]")])  # alcanza para el primer punto; el segundo pedido se queda sin respuesta
    res = evaluar({"llm": sistema_llm_solo(cliente, max_chars_por_pedido=1)}, [caso])["llm"]
    assert res.fallidas == 1 and res.total.verdaderos_positivos == 0
    assert res.total.falsos_negativos == len(caso.verdad)


def test_el_tamano_por_defecto_del_pedido_cabe_en_lo_que_el_servidor_local_acepta_con_la_tabla_de_un_punto(casos):
    # medido el 29-nov-2026 con Qwen3.5-9B local: 20 000 caracteres (19 415 tokens) responden; 32 000, HTTP 500
    assert MAX_CHARS_POR_PEDIDO <= 20_000
    por_punto = [len(bloque) for _, bloque in resumenes_por_punto(casos[0].contexto)]
    assert max(por_punto) <= MAX_CHARS_POR_PEDIDO  # con la cadencia de la evaluación, un punto solo cabe en un pedido


def test_el_agente_con_herramientas_responde_con_lo_que_las_herramientas_encontraron(casos):
    caso = casos[0]
    verdad = next(a for a in caso.verdad if a.tipo == "contador_plano")
    bloque = [{"tipo": "contador_plano", "punto": verdad.punto, "inicio": str(verdad.inicio), "fin": str(verdad.fin)}]
    evaluacion = {c: 2 for c in CRITERIOS} | {"observaciones": []}
    cliente = ClienteGuionado(
        [
            RespuestaLLM(
                "", (LlamadaHerramienta("c1", "detectar_anomalias", {"tipo": "contador_plano"}),), 100, 10, 0.1
            ),
            texto("Hallazgo en la medición.\n```json\n" + json.dumps(bloque) + "\n```", tokens=(200, 50)),
            # el informe nombra los hallazgos graves de calidad que la herramienta no devolvió: ninguno aquí
        ]
    )
    revisor = ClienteGuionado([RespuestaLLM(json.dumps(evaluacion), (), 50, 10, 0.1)])
    respuesta = sistema_agente(cliente, revisor)(caso)
    assert [h.tipo for h in respuesta.hallazgos] == ["contador_plano"]
    assert respuesta.tokens_entrada >= 300 and respuesta.aprobado in (True, False)


def test_una_falla_del_modelo_cuenta_como_corrida_fallida_y_no_tumba_la_evaluacion(casos):
    res = evaluar({"llm": sistema_llm_solo(ClienteGuionado([]))}, casos[:1])["llm"]
    assert res.fallidas == 1 and res.total.verdaderos_positivos == 0
    assert res.total.falsos_negativos == len(casos[0].verdad)


def test_si_el_modelo_no_deja_una_lista_legible_se_guarda_el_final_de_su_respuesta_para_ver_que_paso(casos):
    cliente = ClienteGuionado([texto("Solo prosa, sin ninguna lista. " * 100)])
    respuesta = sistema_llm_solo(cliente, max_chars_por_pedido=10**9)(casos[0])
    assert respuesta.items_invalidos == 1
    assert 0 < len(respuesta.muestra_invalida) <= MAX_MUESTRA_INVALIDA
    assert respuesta.muestra_invalida == ("Solo prosa, sin ninguna lista. " * 100)[-MAX_MUESTRA_INVALIDA:]


def test_una_respuesta_legible_no_guarda_muestra(casos):
    cliente = ClienteGuionado([texto("```json\n[]\n```")])
    assert sistema_llm_solo(cliente, max_chars_por_pedido=10**9)(casos[0]).muestra_invalida == ""


def test_el_agente_que_no_deja_una_lista_legible_tambien_guarda_la_muestra(casos):
    evaluacion = {c: 2 for c in CRITERIOS} | {"observaciones": []}
    cliente = ClienteGuionado([texto("Informe en prosa y sin el bloque de hallazgos.")])
    revisor = ClienteGuionado([RespuestaLLM(json.dumps(evaluacion), (), 50, 10, 0.1)])
    respuesta = sistema_agente(cliente, revisor)(casos[0])
    assert respuesta.items_invalidos == 1 and "sin el bloque de hallazgos" in respuesta.muestra_invalida


def test_las_muestras_de_respuestas_ilegibles_van_al_json_con_su_caso_y_repeticion(casos, tmp_path):
    cliente = ClienteGuionado([texto("nada legible aquí")])
    res = evaluar({"llm": sistema_llm_solo(cliente, max_chars_por_pedido=10**9)}, casos[:1])
    datos = json.loads(guardar_json(res, tmp_path / "r.json").read_text(encoding="utf-8"))["llm"]
    assert datos["muestras_invalidas"] == [
        {"caso": casos[0].nombre, "repeticion": 1, "texto_final": "nada legible aquí"}
    ]


def test_las_repeticiones_multiplican_las_corridas_de_un_sistema_no_determinista(casos):
    respuestas = [texto("[]") for _ in range(4)]
    sistema = sistema_llm_solo(ClienteGuionado(respuestas), max_chars_por_pedido=10**9)
    res = evaluar({"llm": sistema}, casos, repeticiones={"llm": 2})["llm"]
    assert len(res.corridas) == 4 and res.fallidas == 0


# --- informe ------------------------------------------------------------------------------------------------


def test_la_tabla_en_markdown_trae_precision_recall_f1_tiempo_y_tokens(casos):
    res = evaluar({"linea_base": sistema_linea_base}, casos)
    tabla = tabla_markdown(res)
    assert "| linea_base |" in tabla and "Precisión" in tabla and "Recall" in tabla and "F1" in tabla
    assert "consumo_nocturno" in tabla


def test_una_metrica_sin_denominador_se_muestra_como_no_aplica_y_no_como_cero_ni_uno():
    vacio = RespuestaDeSistema(hallazgos=(), segundos=0.0, tokens_entrada=0, tokens_salida=0)
    caso = Caso("c", None, ())  # sin verdad ni hallazgos: no hay nada que medir
    res = evaluar({"nada": lambda c: vacio}, [caso])
    assert "n/a" in tabla_markdown(res)


def test_un_sistema_cuyas_corridas_fallaron_todas_no_muestra_un_recall_de_cero_como_si_fuera_un_resultado(casos):
    res = evaluar({"llm": sistema_llm_solo(ClienteGuionado([]))}, casos[:1])
    fila = next(linea for linea in tabla_markdown(res).splitlines() if linea.startswith("| llm | 1 |"))
    assert "0,0 %" not in fila and fila.count("n/a") >= 3  # precisión, recall y F1 no se midieron
    assert "| 1 |" in fila  # y la falla sí se ve: una corrida fallida


def test_en_el_json_un_sistema_que_siempre_fallo_lleva_metricas_nulas_y_la_marca_sin_resultados(casos, tmp_path):
    res = evaluar({"llm": sistema_llm_solo(ClienteGuionado([]))}, casos[:1])
    datos = json.loads(guardar_json(res, tmp_path / "r.json").read_text(encoding="utf-8"))["llm"]
    assert datos["sin_resultados"] is True and datos["fallidas"] == 1
    assert datos["total"]["recall"] is None and datos["total"]["precision"] is None
    assert all(m["recall"] is None for m in datos["por_tipo"].values())


def test_un_sistema_con_una_sola_corrida_fallida_entre_varias_conserva_su_recall_con_la_falla_contada(casos):
    ok = RespuestaDeSistema(hallazgos=(), segundos=0.0, tokens_entrada=0, tokens_salida=0)
    llamadas = iter([True, False])

    def a_veces_falla(caso):
        if next(llamadas):
            return ok
        raise ErrorDatos("ERROR: simulado.\nWHY: prueba.\nFIX: ninguno.")

    res = evaluar({"x": a_veces_falla}, casos[:2])
    resultado = res["x"]
    assert resultado.fallidas == 1 and not resultado.sin_resultados
    assert resultado.total.recall == 0.0  # lo no encontrado cuenta, y la corrida válida entra a la tabla
    fila = next(linea for linea in tabla_markdown(res).splitlines() if linea.startswith("| x |"))
    assert fila.split("|")[5].strip() == "0,0 %"  # columna Recall: aquí sí se midió, y fue cero


def test_se_guardan_los_resultados_como_json(casos, tmp_path):
    res = evaluar({"linea_base": sistema_linea_base}, casos)
    ruta = guardar_json(res, tmp_path / "evaluacion" / "resultados.json")
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    assert datos["linea_base"]["total"]["recall"] == 1.0 and "por_tipo" in datos["linea_base"]


def test_una_tolerancia_que_no_es_una_duracion_es_un_error_accionable():
    with pytest.raises(ErrorDatos):
        evaluar({}, [], tolerancia="no-es-una-duracion")


# --- el mismo evento visto por el medidor general no es un falso positivo -----------------------------------


def _respuesta_con(hallazgos):
    return RespuestaDeSistema(tuple(hallazgos), 0.0, 0, 0)


def _hallazgo_de(tipo, punto, inicio, fin):
    from agente_energia.modelos import Hallazgo

    return Hallazgo(
        tipo=tipo, punto=punto, severidad="alta", explicacion="x", inicio=pd.Timestamp(inicio), fin=pd.Timestamp(fin)
    )


def test_un_hallazgo_en_el_medidor_padre_del_mismo_evento_no_cuenta_como_falso_positivo(casos):
    caso = casos[0]
    verdad = next(a for a in caso.verdad if a.tipo == "consumo_nocturno")
    hijo = _hallazgo_de(verdad.tipo, verdad.punto, verdad.inicio, verdad.fin)
    padre = _hallazgo_de(verdad.tipo, "S1 General", verdad.inicio, verdad.fin)
    res = evaluar({"s": lambda c: _respuesta_con([hijo, padre])}, [caso])["s"]
    assert res.por_tipo["consumo_nocturno"].falsos_positivos == 0
    assert res.por_tipo["consumo_nocturno"].verdaderos_positivos == 1
    assert res.aguas_arriba == 1


def test_el_padre_sin_el_hijo_tampoco_es_un_acierto_ni_un_falso_positivo_pero_el_hijo_queda_sin_encontrar(casos):
    caso = casos[0]
    verdad = next(a for a in caso.verdad if a.tipo == "consumo_nocturno")
    solo_padre = _hallazgo_de(verdad.tipo, "S1 General", verdad.inicio, verdad.fin)
    res = evaluar({"s": lambda c: _respuesta_con([solo_padre])}, [caso])["s"]
    assert res.por_tipo["consumo_nocturno"].verdaderos_positivos == 0
    assert res.por_tipo["consumo_nocturno"].falsos_negativos == 1
    assert res.por_tipo["consumo_nocturno"].falsos_positivos == 0 and res.aguas_arriba == 1


def test_un_hallazgo_en_el_padre_en_otro_momento_si_es_un_falso_positivo(casos):
    caso = casos[0]
    verdad = next(a for a in caso.verdad if a.tipo == "consumo_nocturno")
    lejos = _hallazgo_de(verdad.tipo, "S1 General", "2026-05-12 01:00", "2026-05-12 04:00")
    res = evaluar({"s": lambda c: _respuesta_con([lejos])}, [caso])["s"]
    assert res.por_tipo["consumo_nocturno"].falsos_positivos == 1 and res.aguas_arriba == 0


def test_un_hallazgo_de_otro_tipo_en_el_padre_no_se_confunde_con_el_evento_del_hijo(casos):
    caso = casos[0]
    verdad = next(a for a in caso.verdad if a.tipo == "consumo_nocturno")
    otro_tipo = _hallazgo_de("pico_hora_punta", "S1 General", verdad.inicio, verdad.fin)
    res = evaluar({"s": lambda c: _respuesta_con([otro_tipo])}, [caso])["s"]
    assert res.por_tipo["pico_hora_punta"].falsos_positivos == 1 and res.aguas_arriba == 0


def test_la_tabla_muestra_cuantos_hallazgos_eran_el_mismo_evento_en_el_general(casos):
    assert "general" in tabla_markdown(evaluar({"linea_base": sistema_linea_base}, casos)).lower()
