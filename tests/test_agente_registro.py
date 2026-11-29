"""Registro de herramientas: esquema para el modelo, validación estricta de argumentos y errores accionables."""

import json

import pytest

from agente_energia.agente.registro import Herramienta, Registro
from agente_energia.errores import ErrorDatos


def _suma(a: float, b: float) -> dict:
    return {"suma": a + b}


def _herramienta(funcion=_suma, **parametros):
    esquema = {
        "type": "object",
        "properties": {"a": {"type": "number"}, "b": {"type": "number"}},
        "required": ["a", "b"],
    }
    esquema.update(parametros)
    return Herramienta("sumar", "Suma dos números.", esquema, funcion)


def test_los_esquemas_salen_en_formato_openai():
    r = Registro([_herramienta()])
    (esquema,) = r.esquemas()
    assert esquema["type"] == "function"
    assert esquema["function"]["name"] == "sumar"
    assert esquema["function"]["description"] == "Suma dos números."
    assert esquema["function"]["parameters"]["required"] == ["a", "b"]


def test_ejecucion_correcta_devuelve_el_contenido():
    r = Registro([_herramienta()])
    res = r.ejecutar("sumar", {"a": 1, "b": 2.5})
    assert res.ok and res.contenido == {"suma": 3.5} and res.error is None


def test_herramienta_desconocida_lista_las_disponibles():
    res = Registro([_herramienta()]).ejecutar("restar", {})
    assert not res.ok
    assert "restar" in res.error and "sumar" in res.error
    assert all(p in res.error for p in ("ERROR", "WHY", "FIX"))


def test_argumentos_ausentes_por_json_roto():
    res = Registro([_herramienta()]).ejecutar("sumar", None, argumentos_crudos="{a:")
    assert not res.ok
    assert "JSON" in res.error and "{a:" in res.error


def test_falta_un_argumento_requerido():
    res = Registro([_herramienta()]).ejecutar("sumar", {"a": 1})
    assert not res.ok and "b" in res.error and "FIX" in res.error


def test_argumento_desconocido_se_rechaza():
    res = Registro([_herramienta()]).ejecutar("sumar", {"a": 1, "b": 2, "c": 3})
    assert not res.ok and "c" in res.error


def test_tipo_incorrecto_se_rechaza_y_dice_cual_era_el_esperado():
    res = Registro([_herramienta()]).ejecutar("sumar", {"a": "uno", "b": 2})
    assert not res.ok and "number" in res.error and "a" in res.error


def test_un_booleano_no_cuenta_como_numero():
    assert not Registro([_herramienta()]).ejecutar("sumar", {"a": True, "b": 2}).ok


def test_entero_se_acepta_como_numero_y_como_integer():
    esquema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
    r = Registro([Herramienta("f", "x", esquema, lambda n: {"n": n})])
    assert r.ejecutar("f", {"n": 3}).ok
    assert not r.ejecutar("f", {"n": 3.5}).ok


def test_enum_rechaza_valores_fuera_de_la_lista_y_los_muestra():
    esquema = {"type": "object", "properties": {"punto": {"type": "string", "enum": ["A", "B"]}}, "required": ["punto"]}
    r = Registro([Herramienta("f", "x", esquema, lambda punto: {"punto": punto})])
    assert r.ejecutar("f", {"punto": "A"}).ok
    res = r.ejecutar("f", {"punto": "Z"})
    assert not res.ok and "A" in res.error and "B" in res.error


def test_patron_valida_el_formato_del_mes():
    esquema = {
        "type": "object",
        "properties": {"mes": {"type": "string", "pattern": r"^\d{4}-\d{2}$"}},
        "required": ["mes"],
    }
    r = Registro([Herramienta("f", "x", esquema, lambda mes: {"mes": mes})])
    assert r.ejecutar("f", {"mes": "2026-04"}).ok
    res = r.ejecutar("f", {"mes": "abril"})
    assert not res.ok and "mes" in res.error and r"^\d{4}-\d{2}$" in res.error


def test_arreglo_de_textos():
    esquema = {
        "type": "object",
        "properties": {"puntos": {"type": "array", "items": {"type": "string"}}},
        "required": ["puntos"],
    }
    r = Registro([Herramienta("f", "x", esquema, lambda puntos: {"n": len(puntos)})])
    assert r.ejecutar("f", {"puntos": ["a", "b"]}).contenido == {"n": 2}
    assert not r.ejecutar("f", {"puntos": ["a", 3]}).ok
    assert not r.ejecutar("f", {"puntos": "a"}).ok


def test_argumentos_opcionales_pueden_faltar():
    esquema = {"type": "object", "properties": {"k": {"type": "integer"}}}
    r = Registro([Herramienta("f", "x", esquema, lambda k=5: {"k": k})])
    assert r.ejecutar("f", {}).contenido == {"k": 5}


def test_un_error_de_dominio_se_devuelve_al_modelo_sin_tumbar_el_bucle():
    def falla(a: float, b: float):
        raise ErrorDatos("ERROR: x.\nWHY: y.\nFIX: z.")

    res = Registro([_herramienta(falla)]).ejecutar("sumar", {"a": 1, "b": 2})
    assert not res.ok and "FIX: z" in res.error


def test_una_excepcion_inesperada_se_convierte_en_error_sin_tumbar_el_bucle():
    def falla(a: float, b: float):
        raise ZeroDivisionError("boom")

    res = Registro([_herramienta(falla)]).ejecutar("sumar", {"a": 1, "b": 2})
    assert not res.ok and "ZeroDivisionError" in res.error and "boom" in res.error


def test_el_resultado_debe_ser_un_diccionario():
    res = Registro([_herramienta(lambda a, b: 5)]).ejecutar("sumar", {"a": 1, "b": 2})
    assert not res.ok and "dict" in res.error


def test_el_texto_enviado_al_modelo_es_json_y_se_trunca_con_aviso():
    def grande(a: float, b: float):
        return {"filas": list(range(5000))}

    res = Registro([_herramienta(grande)], max_chars_resultado=200).ejecutar("sumar", {"a": 1, "b": 2})
    assert res.ok
    assert len(res.texto) <= 200
    assert json.loads(res.texto)["_recortado"]  # sigue siendo JSON y declara que se recortó


def test_el_texto_corto_es_json_valido():
    res = Registro([_herramienta()]).ejecutar("sumar", {"a": 1, "b": 2})
    assert json.loads(res.texto) == {"suma": 3}


def test_el_texto_de_un_error_lleva_el_prefijo_error():
    res = Registro([_herramienta()]).ejecutar("sumar", {})
    assert res.texto.startswith("ERROR")


def test_valores_no_serializables_se_convierten_a_texto():
    import datetime

    res = Registro([_herramienta(lambda a, b: {"f": datetime.date(2026, 4, 1)})]).ejecutar("sumar", {"a": 1, "b": 2})
    assert json.loads(res.texto) == {"f": "2026-04-01"}


def test_nombres_repetidos_se_rechazan_al_crear_el_registro():
    with pytest.raises(ErrorDatos):
        Registro([_herramienta(), _herramienta()])


def test_el_registro_no_modifica_los_argumentos_de_entrada():
    args = {"a": 1, "b": 2}
    Registro([_herramienta()]).ejecutar("sumar", args)
    assert args == {"a": 1, "b": 2}
