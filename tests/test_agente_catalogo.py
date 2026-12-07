"""Catálogo de herramientas del agente sobre datos sintéticos: salidas compactas, JSON y errores accionables."""

import json

import pytest

from agente_energia.agente import catalogo
from agente_energia.agente.bucle import PasoTraza
from agente_energia.agente.catalogo import crear_registro
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.verificador import verificar_cifras
from agente_energia.herramientas.conciliacion import GananciaPadre
from agente_energia.sintetico.generador import ConfigSintetica, generar

PADRE = "S1 General"
HIJOS = ("S1 Chiller", "S1 Alumbrado 1", "S1 Alumbrado 2")


@pytest.fixture(scope="module")
def crudo():
    datos, anomalias, _ = generar(ConfigSintetica(sedes=1, dias=100, semilla=11))
    return datos, anomalias


@pytest.fixture(scope="module")
def contexto(crudo):
    return ContextoLocal.desde_crudo(crudo[0], nombre="Local de prueba", jerarquia={PADRE: HIJOS})


@pytest.fixture(scope="module")
def registro(contexto):
    return crear_registro(contexto)


def correr(registro, nombre, **argumentos):
    resultado = registro.ejecutar(nombre, argumentos)
    assert resultado.ok, resultado.error
    json.loads(resultado.texto)  # lo que ve el modelo es JSON válido
    return resultado.contenido


def test_el_registro_ofrece_solo_las_herramientas_que_puede_cumplir(contexto, crudo):
    sin_jerarquia = ContextoLocal.desde_crudo(crudo[0])
    assert "calibracion_del_medidor_padre" in crear_registro(contexto).nombres
    assert "calibracion_del_medidor_padre" not in crear_registro(sin_jerarquia).nombres
    assert "conciliar_con_factura" not in crear_registro(contexto).nombres


def test_los_esquemas_se_pueden_enviar_como_json(registro):
    json.dumps(registro.esquemas())


def test_resumen_del_local(registro):
    r = correr(registro, "resumen_del_local")
    assert r["nombre"] == "Local de prueba"
    assert r["periodo"]["desde"].startswith("2026-04-01") and r["periodo"]["dias"] == 100
    assert r["cadencia_min"] == 1.0 and r["n_puntos"] == 4
    punto = next(p for p in r["puntos"] if p["punto"] == "S1 Chiller")
    assert punto["confianza_unidades"] == "alta"
    assert punto["kw_maximo"] > punto["kw_medio"] > 0
    assert isinstance(r["advertencias"], list)


def test_resumen_trae_la_calidad_de_la_carga(registro):
    r = correr(registro, "resumen_del_local")
    assert r["carga"]["duplicados_eliminados"] > 0 and r["carga"]["ceros_falsos"] > 0


def test_energia_mensual_de_un_punto_con_reparto_en_punta(registro):
    r = correr(registro, "energia_mensual", punto="S1 Chiller")
    assert r["punto"] == "S1 Chiller"
    meses = {m["mes"]: m for m in r["meses"]}
    assert set(meses) == {"2026-04", "2026-05", "2026-06", "2026-07"}
    abril = meses["2026-04"]
    assert abril["kwh"] == pytest.approx(abril["kwh_en_punta"] + abril["kwh_fuera_de_punta"], rel=1e-3)
    assert 0 < abril["pct_en_punta"] < 100 and abril["dias_con_datos"] == 30
    assert meses["2026-07"]["dias_con_datos"] < 15  # mes incompleto, a la vista del modelo


def test_energia_mensual_de_todos_los_puntos_advierte_que_no_se_suman(registro):
    r = correr(registro, "energia_mensual")
    assert set(r["meses"][0]["kwh_por_punto"]) == {"S1 General", "S1 Chiller", "S1 Alumbrado 1", "S1 Alumbrado 2"}
    assert "sum" in r["nota"].lower()


def test_las_cifras_mensuales_de_todos_los_puntos_respaldan_la_respuesta(registro):
    """«¿Cuánto consumí en junio?» salía «sin respaldo»: la unidad iba en un campo aparte y no en la clave."""
    r = registro.ejecutar("energia_mensual", {})
    abril = r.contenido["meses"][0]["kwh_por_punto"]
    paso = PasoTraza(1, "energia_mensual", {}, True, r.texto, r.contenido, 0.0)
    respuesta = f"En abril «{PADRE}» consumió {abril[PADRE]:,.1f} kWh."
    assert verificar_cifras(respuesta, [paso], exigir_graves=False).sin_respaldo == ()


def test_energia_mensual_de_un_punto_inexistente_lista_los_validos(registro):
    r = registro.ejecutar("energia_mensual", {"punto": "No existe"})
    assert not r.ok and "S1 Chiller" in r.error and "FIX" in r.error


def test_demanda_maxima(registro):
    r = correr(registro, "demanda_maxima", punto=PADRE)
    assert r["demanda_maxima_kw"] > 100
    assert r["intervalo_termina"].startswith("2026-")
    assert 0 <= r["intervalos_descartados_pct"] < 100


def test_demanda_maxima_exige_un_punto_valido(registro):
    assert not registro.ejecutar("demanda_maxima", {"punto": "No existe"}).ok
    assert not registro.ejecutar("demanda_maxima", {}).ok


def test_calidad_de_datos_encuentra_la_lectura_imposible_inyectada(registro, crudo):
    r = correr(registro, "calidad_de_datos")
    puntos = {h["punto"] for h in r["lecturas_imposibles"]}
    esperado = {a.punto for a in crudo[1] if a.tipo == "lectura_imposible"}
    assert esperado <= puntos
    assert r["lecturas_imposibles"][0]["severidad"] == "alta"
    assert "fases_muertas" in r and "puntos_no_determinables" in r


def test_calibracion_del_medidor_padre(registro):
    r = correr(registro, "calibracion_del_medidor_padre", padre=PADRE)
    assert r["padre"] == PADRE and r["hijos"] == list(HIJOS)
    assert r["interpretacion"] in {"consistente", "padre_subestima", "padre_mayor_que_hijos", "no_determinable"}
    assert r["n_dias"] > 50 and "ganancia" in r


@pytest.mark.parametrize(
    ("interpretacion", "ganancia", "esperado"),
    [
        ("padre_subestima", 0.61, "marca de menos"),
        ("consistente", 1.0, "en línea con sus submedidores"),
        ("padre_mayor_que_hijos", 1.3, "carga sin submedidor"),
        ("no_determinable", float("nan"), "no se puede decir"),
    ],
)
def test_la_calibracion_trae_su_conclusion_escrita(interpretacion, ganancia, esperado):
    resultado = GananciaPadre(ganancia, 0.05, 0.9, 60, float("nan"), interpretacion, "", 90.0)
    texto = catalogo._conclusion_calibracion("General", resultado)
    assert esperado in texto
    if interpretacion == "padre_subestima":
        assert "registra unos 61" in texto and "Si la factura sale de otro medidor" in texto


def test_la_calibracion_da_el_porcentaje_con_su_unidad(registro):
    r = correr(registro, "calibracion_del_medidor_padre", padre=PADRE)
    assert list(r)[0] == "conclusion"
    assert r["ganancia"] is None or r["el_general_capta_pct"] == pytest.approx(100 * r["ganancia"], abs=1)


def test_calibracion_pide_un_padre_conocido(registro):
    r = registro.ejecutar("calibracion_del_medidor_padre", {"padre": "S1 Chiller"})
    assert not r.ok and PADRE in r.error


def test_conciliar_con_factura_consistente_y_con_factor(crudo):
    base = ContextoLocal.desde_crudo(crudo[0])
    energia = crear_registro(base).ejecutar("energia_mensual", {"punto": PADRE}).contenido["meses"]
    completos = [m for m in energia if m["dias_con_datos"] >= 28]
    real = {m["mes"]: m["kwh"] for m in completos}
    for factor, estado in ((1.0, "consistente"), (2.0, "con_factor")):
        contexto = ContextoLocal.desde_crudo(
            crudo[0],
            facturas_kwh={mes: kwh * factor for mes, kwh in real.items()},
            puntos_de_entrada=(PADRE,),
        )
        registro = crear_registro(contexto)
        assert "conciliar_con_factura" in registro.nombres
        r = registro.ejecutar("conciliar_con_factura", {})
        assert r.ok, r.error
        assert r.contenido["estado"] == estado
        assert "advertencias" in r.contenido and "meses_usados" in r.contenido


def test_las_herramientas_no_modifican_el_contexto(contexto):
    antes = contexto.df.copy()
    registro = crear_registro(contexto)
    registro.ejecutar("resumen_del_local", {})
    registro.ejecutar("energia_mensual", {"punto": PADRE})
    registro.ejecutar("calidad_de_datos", {})
    assert contexto.df.equals(antes)


def test_los_numeros_salen_redondeados_y_sin_nan(registro):
    texto = registro.ejecutar("energia_mensual", {"punto": "S1 Chiller"}).texto
    assert "NaN" not in texto and "Infinity" not in texto
    for mes in json.loads(texto)["meses"]:
        assert round(mes["kwh"], 1) == mes["kwh"]


def test_contexto_rechaza_una_jerarquia_con_puntos_desconocidos(crudo):
    with pytest.raises(Exception) as e:
        ContextoLocal.desde_crudo(crudo[0], jerarquia={"S1 General": ("Fantasma",)})
    assert "Fantasma" in str(e.value) and "FIX" in str(e.value)


def test_contexto_rechaza_facturas_sin_puntos_de_entrada(crudo):
    with pytest.raises(Exception) as e:
        ContextoLocal.desde_crudo(crudo[0], facturas_kwh={"2026-04": 1000.0})
    assert "puntos_de_entrada" in str(e.value)
