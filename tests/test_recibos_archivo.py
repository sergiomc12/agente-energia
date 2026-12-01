"""Carga de recibos para el modo sin mediciones: de un JSON ya estructurado, de un PDF o de una carpeta de PDF."""

import json

import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.recibos.archivo import cargar_recibos, guardar_recibos_json, llamar_modelo_de
from tests.recibos_ejemplos import JSON_A, JSON_B, JSON_C, TEXTO_A, TEXTO_B, como_respuesta, construir_pdf, copia


def _json(ruta, contenido) -> str:
    ruta.write_text(json.dumps(contenido), encoding="utf-8")
    return str(ruta)


def test_una_lista_de_recibos_en_json_se_lee_y_se_reconcilia(tmp_path):
    lecturas, avisos = cargar_recibos(_json(tmp_path / "r.json", [JSON_A, JSON_B]))
    assert [lectura.mes for lectura in lecturas] == ["2025-03", "2025-09"]
    assert all(lectura.citas_verificadas is False for lectura in lecturas) and avisos == ()
    assert lecturas[1].veredicto == "validado"


def test_tambien_vale_un_objeto_con_la_clave_recibos(tmp_path):
    lecturas, _ = cargar_recibos(_json(tmp_path / "r.json", {"recibos": [JSON_C]}))
    assert len(lecturas) == 1 and lecturas[0].mes == "2025-04"


@pytest.mark.parametrize("contenido", [[], {}, {"recibos": []}, [1, 2], "hola"])
def test_un_json_sin_recibos_o_mal_formado_es_un_error_accionable(tmp_path, contenido):
    with pytest.raises(ErrorDatos, match="FIX"):
        cargar_recibos(_json(tmp_path / "r.json", contenido))


def test_un_recibo_que_no_cumple_el_esquema_dice_cual_y_por_que(tmp_path):
    malo = copia(JSON_B)
    malo["energia_activa_total"] = {"valor": 10.0, "unidad": "kW"}  # una energía en kW
    with pytest.raises(ErrorDatos, match=r"recibo 2"):
        cargar_recibos(_json(tmp_path / "r.json", [JSON_A, malo]))


def test_un_json_ilegible_o_inexistente_es_un_error_accionable(tmp_path):
    ilegible = tmp_path / "x.json"
    ilegible.write_text("{no es json", encoding="utf-8")
    for ruta in (ilegible, tmp_path / "no_existe.json", tmp_path):
        with pytest.raises(ErrorDatos, match="FIX"):
            cargar_recibos(str(ruta))


def test_un_pdf_sin_modelo_se_rechaza_con_un_error_que_dice_que_hace_falta_el_modelo(tmp_path):
    pdf = tmp_path / "recibo.pdf"
    pdf.write_bytes(construir_pdf([TEXTO_B]))
    with pytest.raises(ErrorDatos, match="modelo"):
        cargar_recibos(str(pdf))


def test_un_pdf_se_lee_con_el_modelo_y_sus_cifras_se_comprueban_contra_el_texto(tmp_path):
    pdf = tmp_path / "recibo.pdf"
    pdf.write_bytes(construir_pdf([TEXTO_B]))
    lecturas, avisos = cargar_recibos(str(pdf), lambda prompt: como_respuesta(JSON_B))
    assert len(lecturas) == 1 and lecturas[0].citas_verificadas is True and lecturas[0].veredicto == "validado"
    assert lecturas[0].archivo == "recibo.pdf" and avisos == ()


def test_una_carpeta_de_pdf_sigue_adelante_cuando_uno_falla_y_avisa_cual(tmp_path):
    (tmp_path / "a.pdf").write_bytes(construir_pdf([TEXTO_B]))
    (tmp_path / "b.pdf").write_bytes(construir_pdf([""]))  # escaneado: sin texto
    lecturas, avisos = cargar_recibos(str(tmp_path), lambda prompt: como_respuesta(JSON_B))
    assert [lectura.archivo for lectura in lecturas] == ["a.pdf"]
    assert len(avisos) == 1 and "b.pdf" in avisos[0]


def test_si_todos_los_pdf_fallan_es_un_error(tmp_path):
    (tmp_path / "b.pdf").write_bytes(construir_pdf([""]))
    with pytest.raises(ErrorDatos, match="ningún recibo"):
        cargar_recibos(str(tmp_path), lambda prompt: como_respuesta(JSON_B))


def test_una_cifra_que_el_pdf_no_dice_deja_la_lectura_dudosa(tmp_path):
    inventada = copia(JSON_B)
    inventada["energia_activa_total"] = {"valor": 77777.0, "unidad": "kWh"}
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(construir_pdf([TEXTO_A]))
    lecturas, _ = cargar_recibos(str(pdf), lambda prompt: como_respuesta(inventada))
    assert lecturas[0].cifras_no_citadas >= 1 and lecturas[0].veredicto == "con_discrepancias"


def test_guardar_y_volver_a_cargar_da_los_mismos_recibos(tmp_path):
    lecturas, _ = cargar_recibos(_json(tmp_path / "r.json", [JSON_A, JSON_B]))
    destino = guardar_recibos_json(lecturas, tmp_path / "salida.json")
    otras, _ = cargar_recibos(str(destino))
    assert [a.recibo for a in lecturas] == [b.recibo for b in otras]


def test_llamar_modelo_de_pasa_el_texto_del_cliente_y_rechaza_una_respuesta_cortada():
    from agente_energia.agente.mensajes import RespuestaLLM

    class Cliente:
        def __init__(self, truncado):
            self.truncado = truncado

        def completar(self, mensajes, herramientas=None):
            return RespuestaLLM("{}", (), 1, 1, 0.0, self.truncado)

    assert llamar_modelo_de(Cliente(False))("hola") == "{}"
    with pytest.raises(ErrorDatos, match="WHY"):
        llamar_modelo_de(Cliente(True))("hola")
