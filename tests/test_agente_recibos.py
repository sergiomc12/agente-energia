"""El agente sin mediciones: solo recibos y, si se tiene, el plano (herramientas, valoración y verificador)."""

import json

import pytest

from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.catalogo import crear_registro, resumen_del_local
from agente_energia.agente.contexto_recibos import ContextoRecibos
from agente_energia.agente.verificador import verificar_cifras
from agente_energia.errores import ErrorDatos
from agente_energia.recibos.leido import ReciboLeido
from agente_energia.sintetico.plano import plano_del_local_sintetico
from agente_energia.sintetico.recibos import ConfigRecibos, recibos_sinteticos
from agente_energia.unifilar.topologia import construir_topologia

CONFIG = dict(meses=8, mes_con_salto=3, mes_con_precio_alto=5, mes_con_error=6, reactiva_desde=2)


def _contexto(plano: bool = False, **cambios) -> ContextoRecibos:
    recibos, _ = recibos_sinteticos(ConfigRecibos(**{**CONFIG, **cambios}))
    contexto = ContextoRecibos(tuple(ReciboLeido.desde_recibo(r) for r in recibos), nombre="Local de prueba")
    return (
        contexto.con_topologia(construir_topologia(plano_del_local_sintetico(), origen="plano.dxf"))
        if plano
        else contexto
    )


def correr(contexto, nombre, **argumentos):
    resultado = crear_registro(contexto).ejecutar(nombre, argumentos)
    assert resultado.ok, resultado.error
    return json.loads(resultado.texto)


def _traza(contexto, *nombres) -> tuple[PasoTraza, ...]:
    registro = crear_registro(contexto)
    pasos = []
    for i, nombre in enumerate(nombres, start=1):
        r = registro.ejecutar(nombre, {})
        pasos.append(PasoTraza(i, nombre, {}, r.ok, r.texto, r.contenido, 0.0))
    return tuple(pasos)


# --- el contexto ------------------------------------------------------------------------------------------------


def test_un_contexto_sin_recibos_o_sin_periodo_es_un_error_accionable():
    with pytest.raises(ErrorDatos, match="WHY"):
        ContextoRecibos(())


def test_un_tipo_de_cambio_invalido_se_rechaza():
    recibos, _ = recibos_sinteticos(ConfigRecibos())
    lecturas = tuple(ReciboLeido.desde_recibo(r) for r in recibos)
    for malo in (0, -3.7, float("nan"), True):
        with pytest.raises(ErrorDatos, match="tipo_cambio"):
            ContextoRecibos(lecturas, tipo_cambio=malo)


def test_el_plano_no_cambia_el_contexto_original_ni_reutiliza_su_cache():
    base = _contexto()
    correr(base, "anomalias_mensuales")
    con_plano = base.con_topologia(construir_topologia(plano_del_local_sintetico(), origen="plano.dxf"))
    assert base.topologia is None and con_plano.topologia is not None and con_plano.cache == {}


# --- el registro ------------------------------------------------------------------------------------------------


def test_sin_plano_no_se_ofrecen_las_herramientas_del_plano():
    nombres = crear_registro(_contexto()).nombres
    assert "topologia_del_local" not in nombres and "contraste_con_el_plano" not in nombres
    assert {"resumen_del_local", "priorizar_acciones", "analizar_reactiva", "consumo_por_mes"} <= set(nombres)


def test_con_plano_se_ofrecen_y_las_de_medicion_no_aparecen():
    nombres = crear_registro(_contexto(plano=True)).nombres
    assert {"topologia_del_local", "contraste_con_el_plano"} <= set(nombres)
    assert not {"energia_mensual", "demanda_maxima", "detectar_anomalias", "conciliar_con_factura"} & set(nombres)


# --- resumen ----------------------------------------------------------------------------------------------------


def test_el_resumen_declara_que_no_hay_mediciones_y_lo_que_no_se_puede_saber():
    r = resumen_del_local(_contexto())
    assert r["modo"] == "recibos" and "no hay mediciones" in r["fuente_del_consumo"]
    assert r["meses_con_recibo"] == 8 and r["monedas_de_los_importes"] == ["PEN"]
    assert "consumo fuera de horario" in r["no_disponible_sin_mediciones"]
    assert r["periodo"] == {"desde": "2026-01-01 00:00", "hasta": "2026-08-31 23:59", "dias": 243}


def test_el_resumen_avisa_de_que_vinieron_de_un_json_sin_comprobar_contra_el_pdf():
    r = resumen_del_local(_contexto())
    assert r["lectura"]["citas_comprobadas_contra_el_pdf"] is False
    assert any("JSON" in a for a in r["advertencias"])


def test_el_resumen_avisa_de_los_meses_que_faltan():
    recibos, _ = recibos_sinteticos(ConfigRecibos(meses=6))
    sin_marzo = tuple(ReciboLeido.desde_recibo(r) for i, r in enumerate(recibos) if i != 2)
    r = resumen_del_local(ContextoRecibos(sin_marzo))
    assert any("2026-03" in a for a in r["advertencias"])


def test_con_plano_el_resumen_trae_la_carga_conectada():
    r = resumen_del_local(_contexto(plano=True))
    assert r["plano"]["carga_conectada_kw"] == pytest.approx(491.0) and r["n_puntos"] == 3


# --- consumo por mes ----------------------------------------------------------------------------------------------


def test_consumo_por_mes_trae_una_fila_por_mes_con_sus_cifras():
    filas = correr(_contexto(), "consumo_por_mes")["meses"]
    assert [f["mes"] for f in filas][:2] == ["2026-01", "2026-02"] and len(filas) == 8
    assert filas[0]["kwh"] > 0 and filas[0]["precio_energia_soles_por_kwh"] > 0 and "total_a_pagar_soles" in filas[0]


def test_consumo_por_mes_de_un_mes_inexistente_lista_los_que_hay():
    resultado = crear_registro(_contexto()).ejecutar("consumo_por_mes", {"mes": "2030-01"})
    assert not resultado.ok and "2026-01" in resultado.error


def test_con_energia_en_dolares_el_precio_va_por_mwh_y_los_importes_no_se_mezclan():
    filas = correr(_contexto(moneda_energia="USD"), "consumo_por_mes")["meses"]
    assert "precio_energia_dolares_por_mwh" in filas[0] and "total_a_pagar_dolares" in filas[0]
    assert "total_a_pagar_soles" in filas[0] and "precio_energia_soles_por_kwh" not in filas[0]


# --- anomalías y reactiva -----------------------------------------------------------------------------------------


def test_las_anomalias_inyectadas_aparecen_con_su_mes():
    hallazgos = correr(_contexto(), "anomalias_mensuales")["hallazgos"]
    encontrados = {(h["tipo"], h["mes"]) for h in hallazgos}
    assert ("consumo_mensual_atipico", "2026-04") in encontrados
    assert ("precio_energia_atipico", "2026-06") in encontrados
    assert ("recibo_no_cuadra", "2026-07") in encontrados and ("exceso_reactiva", None) in encontrados


def test_anomalias_filtra_por_tipo():
    hallazgos = correr(_contexto(), "anomalias_mensuales", tipo="exceso_reactiva")["hallazgos"]
    assert [h["tipo"] for h in hallazgos] == ["exceso_reactiva"]


def test_analizar_reactiva_valora_lo_que_cobro_el_recibo_y_anualiza_el_patron():
    r = correr(_contexto(), "analizar_reactiva")
    assert r["hay_exceso"] and r["hallazgo"]["evidencia"]["persistente"] == 1
    assert r["ahorro"]["ahorro_soles_anio"]["con_igv"] > r["ahorro"]["ahorro_soles_mes"]["con_igv"]
    assert "al año" in r["ahorro"]["frase_de_ahorro"]


def test_sin_exceso_analizar_reactiva_lo_dice_y_no_valora_nada():
    r = correr(_contexto(reactiva_desde=None), "analizar_reactiva")
    assert r["hay_exceso"] is False and "ahorro" not in r


# --- revisión de recibos ------------------------------------------------------------------------------------------


def test_la_revision_marca_el_recibo_que_no_cuadra_y_los_demas_salen_validados():
    filas = correr(_contexto(), "revision_de_recibos")["recibos"]
    veredictos = {f["mes"]: f["veredicto"] for f in filas}
    assert veredictos["2026-07"] == "con_discrepancias" and veredictos["2026-01"] == "validado"


# --- plano --------------------------------------------------------------------------------------------------------


def test_el_contraste_con_el_plano_da_el_factor_de_demanda_de_cada_mes():
    r = correr(_contexto(plano=True), "contraste_con_el_plano")
    assert r["carga_conectada_kw"] == pytest.approx(491.0)
    assert r["meses"][0]["factor_de_demanda_pct"] == pytest.approx(
        100 * r["meses"][0]["demanda_maxima_kw"] / 491.0, abs=0.1
    )
    assert r["hallazgos"] == []  # el local sintético cabe en su plano


def test_la_topologia_trae_el_banco_del_plano_y_la_carga():
    r = correr(_contexto(plano=True), "topologia_del_local")
    assert r["bancos_condensadores"] == [{"potencia_kvar": 100.0, "tension_v": 380.0}]
    assert r["carga_conectada_kw"] == pytest.approx(491.0) and "ajeno" in r["nota"]


def test_con_un_banco_en_el_plano_la_accion_de_reactiva_es_revisar_el_banco():
    acciones = correr(_contexto(plano=True), "priorizar_acciones")["acciones"]
    reactiva = next(a for a in acciones if a["tipo"] == "exceso_reactiva")
    assert "banco" in reactiva["que_hacer"] and "Instalar" not in reactiva["que_hacer"]


def test_sin_plano_la_accion_de_reactiva_es_instalar_un_banco():
    acciones = correr(_contexto(), "priorizar_acciones")["acciones"]
    reactiva = next(a for a in acciones if a["tipo"] == "exceso_reactiva")
    assert "Instalar" in reactiva["que_hacer"]


# --- acciones priorizadas -----------------------------------------------------------------------------------------


def test_las_acciones_se_ordenan_por_gravedad_y_la_mas_grave_va_primero():
    r = correr(_contexto(), "priorizar_acciones")
    assert r["modo"] == "recibos" and r["acciones"][0]["tipo"] == "precio_energia_atipico"
    assert r["acciones"][0]["severidad"] == "alta"
    assert [a["orden"] for a in r["acciones"]] == list(range(1, len(r["acciones"]) + 1))
    assert r["resumen"].startswith("La acción prioritaria es sobre «recibo 2026-06 (precio)»")


def test_un_hecho_puntual_no_se_anualiza():
    acciones = correr(_contexto(), "priorizar_acciones")["acciones"]
    salto = next(a for a in acciones if a["tipo"] == "consumo_mensual_atipico")
    assert salto["ahorro_soles_evento"] is not None
    assert salto["ahorro_soles_mes"] is None and salto["ahorro_soles_anio"] is None
    assert "no se anualiza" in salto["frase_de_ahorro"]


def test_un_recibo_que_no_cuadra_no_se_valora_pero_si_se_recomienda_revisarlo():
    acciones = correr(_contexto(), "priorizar_acciones")["acciones"]
    error = next(a for a in acciones if a["tipo"] == "recibo_no_cuadra")
    assert error["confianza"] is None and "reclamar" in error["que_hacer"] and "valorar" in error["frase_de_ahorro"]


def test_en_dolares_el_monto_no_usa_claves_de_igv_y_sin_tipo_de_cambio_va_despues_de_los_soles():
    contexto = _contexto(moneda_energia="USD", mes_con_salto=None, mes_con_error=None)
    acciones = correr(contexto, "priorizar_acciones")["acciones"]
    precio = next(a for a in acciones if a["tipo"] == "precio_energia_atipico")
    assert precio["ahorro_dolares_evento"] is not None and "con_impuesto" in precio["ahorro_dolares_evento"]
    assert precio["ahorro_soles_evento"] is None and "US$" in precio["frase_de_ahorro"]
    tipos = [a["tipo"] for a in acciones]
    assert tipos.index("exceso_reactiva") < tipos.index("precio_energia_atipico")


def _accion_de_evento(soles: float | None = None, dolares: float | None = None) -> dict:
    vacia = {f"ahorro_{m}_{a}": None for m in ("soles", "dolares") for a in ("evento", "mes", "anio")}
    if soles is not None:
        vacia["ahorro_soles_evento"] = {"sin_igv": soles, "con_igv": soles}
    if dolares is not None:
        vacia["ahorro_dolares_evento"] = {"sin_impuesto": dolares, "con_impuesto": dolares}
    return {**vacia, "severidad": "media", "punto": "p"}


def test_dentro_de_un_mismo_alcance_los_dolares_solo_se_comparan_con_un_tipo_de_cambio():
    from agente_energia.agente.acciones_recibos import _clave_de_orden

    en_soles, en_dolares = _accion_de_evento(soles=100.0), _accion_de_evento(dolares=50.0)
    sin_cambio = sorted([en_dolares, en_soles], key=lambda a: _clave_de_orden(a, None))
    assert sin_cambio == [en_soles, en_dolares]  # 50 dólares no se comparan con 100 soles: van después
    con_cambio = sorted([en_soles, en_dolares], key=lambda a: _clave_de_orden(a, 3.75))
    assert con_cambio == [en_dolares, en_soles]  # 50 x 3,75 = 187,50 soles pesa más que 100 soles


def test_lo_anualizado_va_antes_que_un_evento_aunque_el_evento_valga_mas():
    from agente_energia.agente.acciones_recibos import _clave_de_orden

    anual = {**_accion_de_evento(), "ahorro_soles_anio": {"sin_igv": 10.0, "con_igv": 10.0}}
    grande = _accion_de_evento(soles=10_000.0)
    assert sorted([grande, anual], key=lambda a: _clave_de_orden(a, None))[0] is anual


# --- verificador de cifras sobre estas salidas --------------------------------------------------------------------


def test_la_frase_de_ahorro_copiada_al_informe_queda_respaldada():
    contexto = _contexto(plano=True)
    traza = _traza(contexto, "resumen_del_local", "priorizar_acciones")
    frase = json.loads(traza[1].texto)["acciones"][0]["frase_de_ahorro"]
    verificacion = verificar_cifras(frase, traza)
    assert verificacion.hay_cifras and verificacion.sin_respaldo == ()


def test_una_cifra_inventada_se_marca_sin_respaldo():
    traza = _traza(_contexto(), "resumen_del_local", "priorizar_acciones")
    assert verificar_cifras("Se ahorrarían S/ 987.654,32 al año.", traza).sin_respaldo


def test_un_importe_anual_de_un_evento_no_se_acepta_como_anual():
    contexto = _contexto()
    traza = _traza(contexto, "priorizar_acciones")
    acciones = json.loads(traza[0].texto)["acciones"]
    salto = next(a for a in acciones if a["tipo"] == "consumo_mensual_atipico")
    evento = salto["ahorro_soles_evento"]["con_igv"]
    texto = f"Esto ahorra S/ {evento:,.2f} al año.".replace(",", "_").replace(".", ",").replace("_", ".")
    assert verificar_cifras(texto, traza).sin_respaldo


def test_el_hallazgo_grave_omitido_se_detecta_con_el_nombre_del_recibo():
    traza = _traza(_contexto(), "anomalias_mensuales")
    omitidos = verificar_cifras("Todo está bien.", traza).omitidos
    assert "recibo 2026-06 (precio)" in omitidos  # el salto de precio es de gravedad alta
    assert "recibo 2026-06 (precio)" not in verificar_cifras("Revisar recibo 2026-06 (precio).", traza).omitidos
