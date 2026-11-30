"""Comando de evaluación: la línea base corre sin modelo y deja la tabla y el JSON."""

import json

from agente_energia.evaluacion import __main__ as cli


def test_la_evaluacion_solo_con_linea_base_guarda_tabla_y_json(tmp_path, capsys):
    salida = tmp_path / "evaluacion"
    codigo = cli.main(["--solo-linea-base", "--sedes", "1", "--semillas", "1", "--salida", str(salida)])
    assert codigo == 0
    datos = json.loads((salida / "resultados.json").read_text(encoding="utf-8"))
    assert datos["linea_base_estadistica"]["total"]["recall"] == 1.0
    assert "| linea_base_estadistica |" in (salida / "tabla.md").read_text(encoding="utf-8")
    assert "Guardado en" in capsys.readouterr().out


def test_el_tope_de_tokens_de_la_respuesta_se_aplica_al_agente_y_al_revisor(monkeypatch, tmp_path):
    creados = []

    class ClienteFalso:
        modelo, url_visible = "falso", "http://falso"

        @classmethod
        def desde_entorno(cls, prefijo="AGENTE_LLM", **kwargs):
            creados.append((prefijo, kwargs))
            return cls()

    monkeypatch.setattr(cli, "ClienteOpenAI", ClienteFalso)
    monkeypatch.setattr(cli, "evaluar", lambda sistemas, casos, repeticiones: {})
    monkeypatch.setattr(cli, "guardar_json", lambda r, ruta: ruta)
    monkeypatch.setattr(cli, "tabla_markdown", lambda r: "")
    cli.main(["--sedes", "1", "--semillas", "1", "--max-tokens", "2500", "--salida", str(tmp_path)])
    assert [(p, k["max_tokens"]) for p, k in creados] == [("AGENTE_LLM", 2500), ("AGENTE_REVISOR", 2500)]


def test_el_tope_de_tokens_por_defecto_deja_terminar_una_lista_json_despues_del_razonamiento(monkeypatch, tmp_path):
    creados = []

    class ClienteFalso:
        modelo, url_visible = "falso", "http://falso"

        @classmethod
        def desde_entorno(cls, prefijo="AGENTE_LLM", **kwargs):
            creados.append(kwargs)
            return cls()

    monkeypatch.setattr(cli, "ClienteOpenAI", ClienteFalso)
    monkeypatch.setattr(cli, "evaluar", lambda sistemas, casos, repeticiones: {})
    monkeypatch.setattr(cli, "guardar_json", lambda r, ruta: ruta)
    monkeypatch.setattr(cli, "tabla_markdown", lambda r: "")
    cli.main(["--sedes", "1", "--semillas", "1", "--salida", str(tmp_path)])
    assert all(k["max_tokens"] >= 8000 for k in creados)  # con 3 000 se cortaban 4 de 12 respuestas del modelo solo


def test_con_modelo_se_agregan_los_otros_dos_sistemas(monkeypatch, tmp_path):
    visto = {}

    def falso_evaluar(sistemas, casos, repeticiones):
        visto.update(sistemas=list(sistemas), repeticiones=repeticiones, casos=len(casos))
        return {}

    monkeypatch.setattr(cli, "evaluar", falso_evaluar)
    monkeypatch.setattr(cli, "guardar_json", lambda r, ruta: ruta)
    monkeypatch.setattr(cli, "tabla_markdown", lambda r: "")
    monkeypatch.setenv("AGENTE_LLM_URL", "http://127.0.0.1:1/v1")
    cli.main(["--sedes", "1", "--semillas", "1", "--repeticiones", "3", "--salida", str(tmp_path)])
    assert visto["sistemas"] == ["linea_base_estadistica", "llm_solo", "agente_con_herramientas"]
    assert visto["repeticiones"] == {"llm_solo": 3, "agente_con_herramientas": 3} and visto["casos"] == 1


def _capturar_evaluacion(monkeypatch):
    visto = {}

    def falso_evaluar(sistemas, casos, repeticiones):
        visto.update(sistemas=list(sistemas), repeticiones=repeticiones)
        return {}

    monkeypatch.setattr(cli, "evaluar", falso_evaluar)
    monkeypatch.setattr(cli, "guardar_json", lambda r, ruta: ruta)
    monkeypatch.setattr(cli, "tabla_markdown", lambda r: "")
    monkeypatch.setenv("AGENTE_LLM_URL", "http://127.0.0.1:1/v1")
    return visto


def test_el_modelo_solo_puede_correr_menos_veces_que_el_agente(monkeypatch, tmp_path):
    visto = _capturar_evaluacion(monkeypatch)
    cli.main(
        [
            "--sedes",
            "1",
            "--semillas",
            "1",
            "--repeticiones",
            "3",
            "--repeticiones-modelo-solo",
            "1",
            "--salida",
            str(tmp_path),
        ]
    )
    assert visto["repeticiones"] == {"llm_solo": 1, "agente_con_herramientas": 3}
    assert "llm_solo" in visto["sistemas"]


def test_con_cero_repeticiones_el_modelo_solo_se_omite(monkeypatch, tmp_path):
    visto = _capturar_evaluacion(monkeypatch)
    cli.main(["--sedes", "1", "--semillas", "1", "--repeticiones-modelo-solo", "0", "--salida", str(tmp_path)])
    assert visto["sistemas"] == ["linea_base_estadistica", "agente_con_herramientas"]
