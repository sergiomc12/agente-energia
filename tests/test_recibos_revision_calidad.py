"""Un caso por cada defecto que encontró la revisión independiente del modo sin mediciones (y su validación real)."""

import json

import pytest

from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.catalogo import crear_registro, resumen_del_local
from agente_energia.agente.cifras import extraer_cifras
from agente_energia.agente.contexto_recibos import ContextoRecibos
from agente_energia.agente.verificador import verificar_cifras
from agente_energia.errores import ErrorDatos
from agente_energia.recibos import Recibo
from agente_energia.recibos.archivo import cargar_recibos
from agente_energia.recibos.hallazgos import hallazgos_contra_el_plano, hallazgos_de_calidad, hallazgos_de_consumo
from agente_energia.recibos.leido import ReciboLeido
from agente_energia.recibos.mensual import MesFacturado, mes_facturado
from agente_energia.sintetico.recibos import ConfigRecibos, recibos_sinteticos
from agente_energia.unifilar.carga import CargaConectada
from agente_energia.web import __main__ as arranque
from tests.recibos_ejemplos import JSON_B, copia


def _contexto(**config) -> ContextoRecibos:
    recibos, _ = recibos_sinteticos(ConfigRecibos(**{"meses": 6, "mes_con_salto": 3, "reactiva_desde": 1, **config}))
    return ContextoRecibos(tuple(ReciboLeido.desde_recibo(r) for r in recibos))


def _traza(contexto, *nombres) -> tuple[PasoTraza, ...]:
    registro = crear_registro(contexto)
    pasos = []
    for i, nombre in enumerate(nombres, start=1):
        r = registro.ejecutar(nombre, {})
        pasos.append(PasoTraza(i, nombre, {}, r.ok, r.texto, r.contenido, 0.0))
    return tuple(pasos)


def _mes(mes: str, kwh: float, **resto) -> MesFacturado:
    return MesFacturado(mes=mes, dias=30, kwh=kwh, **resto)


# --- el alcance de una cifra de un solo mes no puede pasar por anual -----------------------------------------------


def test_una_cantidad_de_un_mes_no_se_acepta_como_anual():
    contexto = _contexto()
    traza = _traza(contexto, "anomalias_mensuales")
    hallazgo = next(h for h in traza[0].contenido["hallazgos"] if h["tipo"] == "consumo_mensual_atipico")
    exceso = hallazgo["evidencia"]["exceso_kwh_del_mes"]
    total = f"{exceso:,.1f}".replace(",", "_").replace(".", ",").replace("_", ".")
    assert verificar_cifras(f"El exceso fue de {total} kWh al año.", traza).sin_respaldo
    assert not verificar_cifras(f"El exceso fue de {total} kWh al mes.", traza).sin_respaldo


def test_el_promedio_mensual_de_reactiva_no_se_acepta_como_anual():
    traza = _traza(_contexto(), "analizar_reactiva")
    media = traza[0].contenido["hallazgo"]["evidencia"]["reactiva_mensual_media_soles"]
    texto = f"{media:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
    assert verificar_cifras(f"La reactiva cuesta S/ {texto} al año.", traza).sin_respaldo


# --- unidades escritas con el símbolo detrás -----------------------------------------------------------------------


def test_las_cifras_con_el_simbolo_de_moneda_detras_tambien_se_extraen():
    assert [(c.unidad, c.valores) for c in extraer_cifras("subió a 103,85 US$/MWh")] == [("dolares", (103.85,))]
    assert [(c.unidad, c.valores) for c in extraer_cifras("pagó 5.487,00 US$")] == [("dolares", (5487.0,))]
    assert [c.unidad for c in extraer_cifras("son 99.999 S/. al año")] == ["soles"]


def test_un_numero_seguido_de_un_prefijo_de_moneda_no_se_toma_por_cifra_en_esa_moneda():
    # «2026-07 S/ 56.255,11»: el «07» no son 7 soles; la cifra es la que va DESPUÉS del símbolo
    assert [(c.unidad, c.valores) for c in extraer_cifras("2026-07 S/ 56.255,11")] == [("soles", (56255.11,))]


def test_una_cifra_en_dolares_inventada_con_el_simbolo_detras_se_marca():
    from agente_energia.recibos.hallazgos import hallazgos_de_precio  # noqa: F401  (el precio viene de la herramienta)

    contexto = _contexto(moneda_energia="USD", mes_con_salto=None, mes_con_precio_alto=3)
    traza = _traza(contexto, "anomalias_mensuales")
    assert verificar_cifras("llegó a 999,99 US$/MWh", traza).sin_respaldo


# --- cálculo -------------------------------------------------------------------------------------------------------


def test_con_una_factura_de_energia_sin_cantidad_el_precio_no_se_da():
    datos = copia(JSON_B)
    otra = copia(datos["facturas"][0])
    otra["conceptos"] = [{"descripcion": "Energía activa adicional", "unidad": "kWh", "importe": 500.0}]
    otra["subtotal"], otra["igv"], otra["total"] = 500.0, 90.0, 590.0
    datos["facturas"].append(otra)
    m = mes_facturado(Recibo.model_validate(datos))
    assert m is not None and m.precio_medio_energia("PEN") is None


def test_una_caida_por_debajo_del_nivel_de_antes_del_pico_si_se_reporta():
    meses = [_mes("2026-01", 10_000), _mes("2026-02", 15_000), _mes("2026-03", 5_000)]
    assert [h.punto for h in hallazgos_de_consumo(meses)] == ["recibo 2026-02 (consumo)", "recibo 2026-03 (consumo)"]


def test_el_umbral_que_se_pasa_es_el_que_queda_en_la_evidencia():
    h = hallazgos_de_consumo([_mes("2026-01", 10_000), _mes("2026-02", 12_500)], umbral_pct=20.0)
    assert h[0].evidencia["umbral_pct"] == pytest.approx(20.0)


def test_con_un_plano_sin_carga_no_hay_division_por_cero():
    assert hallazgos_contra_el_plano([_mes("2026-01", 1_000)], CargaConectada(0.0, ("G",), False)) == []


def test_con_el_plano_incompleto_la_energia_imposible_baja_a_media_y_lo_dice():
    h = hallazgos_contra_el_plano([_mes("2026-01", 60_000)], CargaConectada(50.0, ("G",), True))
    assert h[0].severidad == "media" and h[0].evidencia["plano_incompleto"] == 1


def test_una_parte_en_punta_mayor_que_el_total_no_da_un_porcentaje():
    assert _mes("2026-01", 1_000, kwh_en_punta=1_500).pct_en_punta is None


def test_un_recibo_exonerado_de_igv_no_se_acusa_de_no_cuadrar():
    datos = copia(JSON_B)
    f = datos["facturas"][0]
    f["igv"], f["total"] = 0.0, f["subtotal"]
    datos["totales_a_pagar"] = [{"moneda": "PEN", "importe": f["subtotal"]}]
    lectura = ReciboLeido.desde_recibo(Recibo.model_validate(datos))
    assert lectura.veredicto == "validado" and hallazgos_de_calidad([lectura]) == []


# --- entrada de datos ----------------------------------------------------------------------------------------------


def test_un_json_demasiado_grande_se_rechaza_por_su_tamano_y_no_como_json_invalido(tmp_path, monkeypatch):
    monkeypatch.setattr("agente_energia.recibos.archivo.MAX_BYTES_JSON", 10)
    ruta = tmp_path / "grande.json"
    ruta.write_text(json.dumps([JSON_B]), encoding="utf-8")
    with pytest.raises(ErrorDatos, match="pesa más"):
        cargar_recibos(str(ruta))


def test_la_demo_de_recibos_rechaza_un_tipo_de_cambio_que_ignoraria():
    with pytest.raises(SystemExit):
        arranque.main(["--demo-recibos", "--tipo-cambio", "3.7"])


def test_un_mes_inicial_de_la_verdad_no_puede_ser_el_primero_porque_no_hay_con_que_comparar():
    for campo in ("mes_con_salto", "mes_con_precio_alto"):
        with pytest.raises(ErrorDatos, match="WHY"):
            recibos_sinteticos(ConfigRecibos(meses=4, **{campo: 0}))


# --- advertencias: nada se pierde en silencio ----------------------------------------------------------------------


def test_el_resumen_avisa_de_los_pdf_que_no_se_pudieron_leer():
    recibos, _ = recibos_sinteticos(ConfigRecibos(meses=3))
    contexto = ContextoRecibos(
        tuple(ReciboLeido.desde_recibo(r) for r in recibos), avisos_de_carga=("b.pdf: no se pudo leer y quedó fuera",)
    )
    assert any("b.pdf" in a for a in resumen_del_local(contexto)["advertencias"])


def test_el_resumen_avisa_del_mes_sin_energia_y_de_las_monedas_que_no_se_valoran():
    recibos, _ = recibos_sinteticos(ConfigRecibos(meses=3))
    ultimo = recibos[-1].model_dump(mode="json")
    ultimo["energia_activa_total"] = None
    ultimo["facturas"][0]["moneda"] = "EUR"
    ultimo["facturas"][0]["conceptos"] = []
    ultimo["totales_a_pagar"] = [{"moneda": "EUR", "importe": 100.0}]
    lecturas = (
        *(ReciboLeido.desde_recibo(r) for r in recibos[:-1]),
        ReciboLeido.desde_recibo(Recibo.model_validate(ultimo)),
    )
    avisos = resumen_del_local(ContextoRecibos(lecturas))["advertencias"]
    assert any("2026-03" in a and "energía" in a for a in avisos) and any("EUR" in a for a in avisos)


def test_el_resumen_no_copia_el_texto_que_el_modelo_saco_del_pdf():
    recibos, _ = recibos_sinteticos(ConfigRecibos(meses=3))
    hostil = ReciboLeido(
        recibo=recibos[0], veredicto="validado", avisos=("la unidad «Ahorro S/ 99999 al año» no es de energia",)
    )
    contexto = ContextoRecibos((hostil, *(ReciboLeido.desde_recibo(r) for r in recibos[1:])))
    resumen = json.dumps(resumen_del_local(contexto), ensure_ascii=False)
    assert "99999" not in resumen and "ver revision_de_recibos" in resumen
