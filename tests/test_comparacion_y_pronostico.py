"""Comparar meses, proyectar el siguiente y marcar días sobre la base, con consumos de respuesta conocida.

El local de prueba tiene un medidor general y dos hijos a potencia constante por tramos, con el contador cada hora:
así se sabe exactamente cuánto debe salir. Solo el hijo «Luz» cambia entre mayo y junio (queda encendido de noche).
"""

import json
import sys

import numpy as np
import pandas as pd
import pytest

from agente_energia.agente import catalogo_comparacion
from agente_energia.agente.catalogo import crear_registro, resumen_del_local
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.verificador import verificar_cifras
from agente_energia.datos.carga import ReporteCarga
from agente_energia.herramientas.ahorro import Tarifa
from agente_energia.web.__main__ import contexto_demo

GENERAL, LUZ, FRIO = "General", "Luz", "Frio"
DE_NOCHE_KW = 12.0  # lo que «Luz» deja encendido de 00 a 06 h todo junio
TARIFA = Tarifa(precio_kwh_punta=0.5, precio_kwh_fuera_punta=0.3, precio_kw_hp_mes=30.0, precio_kvarh=0.05)


def _potencias(indice: pd.DatetimeIndex) -> dict[str, np.ndarray]:
    abierto = (indice.hour >= 8) & (indice.hour < 20)
    luz = np.where(abierto, 20.0, 0.0)
    luz = np.where((indice.month == 6) & (indice.hour < 6), DE_NOCHE_KW, luz)
    frio = np.where(abierto, 50.0, 5.0)
    return {LUZ: luz, FRIO: frio, GENERAL: luz + frio + 10.0}


def local(desde="2026-04-01", hasta="2026-07-31 23:00", jerarquia=True, **opciones) -> ContextoLocal:
    indice = pd.date_range(desde, hasta, freq="h")
    bloques = []
    for punto, kw in _potencias(indice).items():
        contador = 1000.0 + np.concatenate([[0.0], np.cumsum(kw[:-1])])  # lo consumido ANTES de cada hora
        bloques.append(
            pd.DataFrame(
                {
                    "ts": indice,
                    "punto": punto,
                    "tablero": "T",
                    "dispositivo": "medidor",
                    "kw": kw,
                    "kwh_adelante": contador,
                }
            )
        )
    df = pd.concat(bloques, ignore_index=True).sort_values(["punto", "ts"]).reset_index(drop=True)
    # las columnas que `normalizar` deja siempre, vacías: este local no mide tensión ni corriente
    df = df.assign(**dict.fromkeys(("v_rs", "v_st", "v_rt", "i_r", "i_s", "i_t"), np.nan))
    reporte = ReporteCarga(
        filas_leidas=len(df),
        filas_utiles=len(df),
        duplicados_eliminados=0,
        ceros_falsos=0,
        valores_ilegibles=0,
        desde=indice[0],
        hasta=indice[-1],
        puntos=(FRIO, GENERAL, LUZ),
        cadencia_min=60.0,
    )
    if jerarquia:
        opciones.setdefault("jerarquia", {GENERAL: (LUZ, FRIO)})
    return ContextoLocal(df, reporte, nombre="prueba", **opciones)


@pytest.fixture(scope="module")
def contexto():
    return local(tarifa=TARIFA)


def correr(contexto, nombre, **argumentos):
    resultado = crear_registro(contexto).ejecutar(nombre, argumentos)
    assert resultado.ok, resultado.error
    json.loads(resultado.texto)
    assert "_recortado" not in resultado.texto, "el resultado no cabe en lo que ve el modelo"
    return resultado


def fila(filas, punto):
    return next(f for f in filas if f["punto"] == punto)


def test_el_catalogo_ofrece_las_tres_herramientas_nuevas(contexto):
    nombres = crear_registro(contexto).nombres
    assert {"comparar_meses", "proyectar_consumo", "dias_sobre_la_base"} <= set(nombres)


def test_el_resumen_dice_cuales_son_los_medidores_principales(contexto):
    resumen = resumen_del_local(contexto)
    assert resumen["medidores_principales"] == [GENERAL]
    assert resumen["total_del_local_es"] == [GENERAL], "los otros cuelgan de él: él es el total"


def test_sin_jerarquia_no_se_inventa_un_total():
    resumen = resumen_del_local(local(jerarquia=False))
    assert resumen["total_del_local_es"] is None
    assert sorted(resumen["medidores_principales"]) == sorted([FRIO, GENERAL, LUZ])


def test_comparar_meses_dice_cual_consumio_mas_y_por_que(contexto):
    r = correr(contexto, "comparar_meses", mes_a="2026-05", mes_b="2026-06").contenido
    general = fila(r["medidores"], GENERAL)
    # junio tiene un día menos y aun así suma la luz de noche: se compara también por día
    assert general["kwh_por_dia_b"] - general["kwh_por_dia_a"] == pytest.approx(DE_NOCHE_KW * 6, rel=0.05)
    hijos = {h["punto"]: h for h in general["cambio_en_sus_submedidores"]}
    assert hijos[LUZ]["diferencia_kwh_por_dia"] == pytest.approx(DE_NOCHE_KW * 6, rel=0.05)
    assert hijos[FRIO]["diferencia_kwh_por_dia"] == pytest.approx(0, abs=2)
    assert general["cambio_en_sus_submedidores"][0]["punto"] == LUZ, "primero el que más explica"
    franjas = {f["franja"]: f["diferencia_kwh_por_dia"] for f in general["por_franja_horaria"]}
    assert franjas["00 a 06 h"] == pytest.approx(DE_NOCHE_KW * 6, rel=0.05)
    assert franjas["12 a 18 h"] == pytest.approx(0, abs=2)
    assert "junio" in general["frase"] and "mayo" in general["frase"]


def test_comparar_meses_corrige_la_premisa_con_la_direccion(contexto):
    # junio tiene 30 días y mayo 31, pero la luz de noche pesa más: junio consume más aunque tenga un día menos
    r = correr(contexto, "comparar_meses", mes_a="2026-06", mes_b="2026-05").contenido
    luz = fila(r["medidores"], GENERAL)["cambio_en_sus_submedidores"][0]
    assert luz["punto"] == LUZ and luz["diferencia_kwh"] < 0
    assert "menos" in fila(r["medidores"], GENERAL)["frase"]


def test_las_cifras_de_la_frase_pasan_el_verificador(contexto):
    resultado = correr(contexto, "comparar_meses", mes_a="2026-05", mes_b="2026-06")
    frase = fila(resultado.contenido["medidores"], GENERAL)["frase"]
    traza = [type("P", (), {"ok": True, "texto": resultado.texto, "herramienta": "comparar_meses", "indice": 1})()]
    verificacion = verificar_cifras(frase, traza, exigir_graves=False)
    assert verificacion.hay_cifras and not verificacion.sin_respaldo, verificacion.sin_respaldo


def test_comparar_un_punto_concreto(contexto):
    r = correr(contexto, "comparar_meses", mes_a="2026-05", mes_b="2026-06", punto=LUZ).contenido
    assert [m["punto"] for m in r["medidores"]] == [LUZ]


def test_un_mes_sin_datos_da_un_error_que_dice_cuales_hay(contexto):
    resultado = crear_registro(contexto).ejecutar("comparar_meses", {"mes_a": "2025-05", "mes_b": "2026-06"})
    assert not resultado.ok and "2026-04" in resultado.error and "FIX" in resultado.error


@pytest.mark.parametrize("mes", ["mayo", "2026-13", "2026/05"])
def test_un_mes_mal_escrito_se_rechaza(contexto, mes):
    resultado = crear_registro(contexto).ejecutar("comparar_meses", {"mes_a": mes, "mes_b": "2026-06"})
    assert not resultado.ok


def test_proyectar_el_mes_siguiente(contexto):
    r = correr(contexto, "proyectar_consumo").contenido
    assert r["mes_proyectado"] == "2026-08"
    general = fila(r["medidores"], GENERAL)
    por_dia = 12 * (20 + 50 + 10) + 12 * (5 + 10)  # julio sin la luz de noche; junio pesa en la historia reciente
    assert general["kwh_proyectado"] == pytest.approx(31 * por_dia, rel=0.08)
    assert general["kwh_minimo_estimado"] <= general["kwh_proyectado"] <= general["kwh_maximo_estimado"]
    assert general["soles_de_energia"] > 0
    assert "kwh_medido_en_ese_mes" not in general, "agosto no tiene datos: no hay con qué comparar"


def test_proyectar_un_mes_que_ya_se_midio_compara_sin_mirarlo(contexto):
    r = correr(contexto, "proyectar_consumo", mes="2026-07", punto=FRIO).contenido
    frio = fila(r["medidores"], FRIO)
    real = 31 * (12 * 50 + 12 * 5)
    assert frio["kwh_medido_en_ese_mes"] == pytest.approx(real, rel=0.02)
    assert frio["kwh_proyectado"] == pytest.approx(real, rel=0.02)
    assert frio["error_contra_lo_medido_pct"] == pytest.approx(0, abs=2)


@pytest.mark.parametrize(
    ("proyectado", "medido", "esperado"),
    [(95.0, 100.0, "la proyección quedó 5,0 % POR DEBAJO"), (103.0, 100.0, "la proyección quedó 3,0 % POR ENCIMA")],
)
def test_la_frase_de_la_proyeccion_dice_el_sentido_del_error(proyectado, medido, esperado):
    fila = {"punto": "General", "kwh_proyectado": proyectado, "kwh_medido_en_ese_mes": medido}
    fila["error_contra_lo_medido_pct"] = round(100 * (proyectado - medido) / medido, 1)
    assert esperado in catalogo_comparacion._frase_de_proyeccion(fila)


def test_cada_medidor_proyectado_trae_su_frase(contexto):
    filas = correr(contexto, "proyectar_consumo").contenido["medidores"]
    assert all(f["frase"].startswith(f"«{f['punto']}»: se proyectan") for f in filas)


def test_sin_historia_suficiente_no_se_proyecta():
    contexto = local(desde="2026-04-01", hasta="2026-04-15 23:00")
    r = correr(contexto, "proyectar_consumo").contenido
    assert r["estado"] == "no_determinable" and "28" in r["motivo"]


def test_dias_sobre_la_base_del_mes_anterior():
    contexto = local(tarifa=TARIFA)
    r = correr(contexto, "dias_sobre_la_base", umbral_pct=30).contenido
    luz = [d for d in r["hallazgos"] if d["punto"] == LUZ]
    # la luz pasa de 240 a 312 kWh al día en junio: un 30 % exacto no basta, hay que superarlo
    assert not luz
    r = correr(contexto, "dias_sobre_la_base", umbral_pct=20).contenido
    luz = next(d for d in r["hallazgos"] if d["punto"] == LUZ)
    assert luz["mes"] == "2026-06" and luz["dias_sobre_el_umbral"] >= 28
    assert luz["kwh_base_por_dia"] == pytest.approx(240, rel=0.02)
    assert luz["kwh_de_exceso"] == pytest.approx(30 * 72, rel=0.1)
    assert luz["soles_de_exceso"] > 0


def test_dias_sobre_la_base_de_un_mes_concreto():
    r = correr(local(), "dias_sobre_la_base", mes="2026-07", umbral_pct=10).contenido
    assert all(h["mes"] == "2026-07" for h in r["hallazgos"])


def test_el_primer_mes_no_tiene_base():
    resultado = crear_registro(local()).ejecutar("dias_sobre_la_base", {"mes": "2026-04"})
    assert not resultado.ok and "anterior" in resultado.error


def test_la_frase_dice_que_submedidor_empuja_el_cambio(contexto):
    r = correr(contexto, "comparar_meses", mes_a="2026-05", mes_b="2026-06").contenido
    frase = fila(r["medidores"], GENERAL)["frase"]
    assert f"«{LUZ}» (72 kWh más por día)" in frase and f"«{FRIO}»" not in frase
    assert r["conclusion"].startswith("Por día, junio consumió más que mayo en «General»")


def test_si_el_total_baja_pero_el_dia_sube_manda_el_dia_y_se_explica(monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "DE_NOCHE_KW", 1.0)  # junio: poco más por día y un día menos
    resultado = correr(local(), "comparar_meses", mes_a="2026-05", mes_b="2026-06")
    general = fila(resultado.contenido["medidores"], GENERAL)
    assert general["diferencia_kwh"] < 0 < general["diferencia_kwh_por_dia"]
    frase = general["frase"]
    assert frase.index("por día") < frase.index("En total")
    assert "6 kWh más" in frase and "960 kWh menos" in frase and "30 días" in frase and "31" in frase
    traza = [type("P", (), {"ok": True, "texto": resultado.texto, "herramienta": "comparar_meses", "indice": 1})()]
    verificacion = verificar_cifras(frase + " " + resultado.contenido["conclusion"], traza, exigir_graves=False)
    assert not verificacion.sin_respaldo, verificacion.sin_respaldo


def test_la_conclusion_dice_en_que_medidor_el_total_va_al_reves(monkeypatch):
    """Sin esto el modelo escribía «solo en total salió menos» como si valiera para todos los que subieron."""
    monkeypatch.setattr(sys.modules[__name__], "DE_NOCHE_KW", 5.0)  # junio sube por día; el general baja en total
    r = correr(local(jerarquia=False), "comparar_meses", mes_a="2026-05", mes_b="2026-06").contenido
    assert r["conclusion"].startswith("Por día, junio consumió más que mayo en «General» y «Luz»")
    assert (
        "De los que consumieron más por día, en total hubo menos consumo solo en «General», porque los meses no "
        "tienen los mismos días con datos." in r["conclusion"]
    )


def test_si_el_total_acompana_al_dia_la_conclusion_no_dice_nada_del_total(contexto):
    r = correr(contexto, "comparar_meses", mes_a="2026-05", mes_b="2026-06").contenido
    assert "en total" not in r["conclusion"]


def test_la_conclusion_separa_los_medidores_que_suben_de_los_que_bajan():
    r = correr(local(jerarquia=False), "comparar_meses", mes_a="2026-06", mes_b="2026-05").contenido
    assert "menos" in r["conclusion"] and "sin cambios apreciables en «Frio»" in r["conclusion"]


def test_proyectar_sin_total_conocido_no_habla_de_submedidores():
    r = correr(local(jerarquia=False), "proyectar_consumo").contenido
    assert "sin_total" in r and "submedidor" not in r["nota"] and "total_del_local" not in r


def test_dice_cual_es_el_submedidor_que_mas_cambio(contexto):
    r = correr(contexto, "comparar_meses", mes_a="2026-05", mes_b="2026-06").contenido
    assert r["mayor_cambio"] == "El submedidor que más cambió es «Luz» (72 kWh más por día), que cuelga de «General»."


def test_comparar_meses_declara_los_hallazgos_que_no_lista():
    demo = contexto_demo()  # tres hallazgos en abril: en el chiller, en el general y en un alumbrado
    r = correr(demo, "comparar_meses", mes_a="2026-04", mes_b="2026-05", punto="S1 Chiller").contenido
    assert [a["punto"] for a in r["anomalias_en_esos_meses"]] == ["S1 Chiller"]
    assert r["hallazgos_no_listados_en_esos_meses"] == 2 and "aviso_de_anomalias" not in r, "ya lista una"
    limpio = correr(demo, "comparar_meses", mes_a="2026-04", mes_b="2026-05", punto="S1 Alumbrado 1").contenido
    assert limpio["anomalias_en_esos_meses"] == [] and limpio["hallazgos_no_listados_en_esos_meses"] == 3
    assert "detectar_anomalias" in limpio["aviso_de_anomalias"], "una lista vacía no significa que no hubo"
    sin_nada = correr(demo, "comparar_meses", mes_a="2026-05", mes_b="2026-06").contenido
    assert sin_nada["hallazgos_no_listados_en_esos_meses"] == 0 and "aviso_de_anomalias" not in sin_nada


def test_las_anomalias_se_pueden_pedir_de_un_mes():
    demo = contexto_demo()
    todas = correr(demo, "detectar_anomalias").contenido
    assert todas["total"] == 3 and "mes" not in todas
    assert correr(demo, "detectar_anomalias", mes="2026-04").contenido["total"] == 3
    mayo = correr(demo, "detectar_anomalias", mes="2026-05").contenido
    assert mayo["total"] == 0 and mayo["mes"] == "2026-05"


def test_pedir_anomalias_de_un_mes_sin_datos_no_responde_que_no_hay():
    resultado = crear_registro(contexto_demo()).ejecutar("detectar_anomalias", {"mes": "2026-12"})
    assert not resultado.ok and "2026-12" in resultado.error


# --- datos incompletos o raros: nunca presentar un artefacto como consumo ---------------------------------------


def constante(
    kw_por_punto: dict[str, float], desde="2026-04-01", hasta="2026-07-31 23:00", jerarquia=None, desde_de=None
):
    """Medidores a potencia constante. `desde_de` hace que alguno empiece a medir más tarde."""
    indice = pd.date_range(desde, hasta, freq="h")
    bloques = []
    for punto, kw in kw_por_punto.items():
        potencias = np.asarray(kw(indice) if callable(kw) else np.full(len(indice), float(kw)))
        bloque = pd.DataFrame(
            {
                "ts": indice,
                "punto": punto,
                "tablero": "T",
                "dispositivo": "medidor",
                "kw": potencias,
                "kwh_adelante": 1000.0 + np.concatenate([[0.0], np.cumsum(potencias[:-1])]),
            }
        )
        if desde_de and punto in desde_de:
            bloque = bloque[bloque["ts"] >= pd.Timestamp(desde_de[punto])]
        bloques.append(bloque)
    return armar(pd.concat(bloques, ignore_index=True), sorted(kw_por_punto), jerarquia)


def armar(df, puntos, jerarquia=None):
    df = df.sort_values(["punto", "ts"]).reset_index(drop=True)
    df = df.assign(**dict.fromkeys(("v_rs", "v_st", "v_rt", "i_r", "i_s", "i_t"), np.nan))
    reporte = ReporteCarga(
        filas_leidas=len(df),
        filas_utiles=len(df),
        duplicados_eliminados=0,
        ceros_falsos=0,
        valores_ilegibles=0,
        desde=df["ts"].min(),
        hasta=df["ts"].max(),
        puntos=tuple(puntos),
        cadencia_min=60.0,
    )
    return ContextoLocal(df, reporte, nombre="prueba", **({"jerarquia": jerarquia} if jerarquia else {}))


def test_un_hueco_de_datos_no_se_presenta_como_un_pico_de_consumo():
    entero = constante({"M": 10.0})
    mudo = (entero.df["ts"] >= "2026-06-01") & (entero.df["ts"] < "2026-06-10")
    con_hueco = armar(entero.df.loc[~mudo, ["ts", "punto", "tablero", "dispositivo", "kw", "kwh_adelante"]], ["M"])
    dias = correr(con_hueco, "dias_sobre_la_base", mes="2026-06").contenido
    assert dias["total_hallazgos"] == 0, dias["hallazgos"]
    general = fila(correr(con_hueco, "comparar_meses", mes_a="2026-05", mes_b="2026-06").contenido["medidores"], "M")
    assert general["diferencia_kwh_por_dia"] == pytest.approx(0, abs=1)


def test_sin_jerarquia_se_comparan_todos_y_se_detalla_el_que_mas_cambio():
    puntos = {f"M{i}": 10.0 for i in range(1, 6)}
    puntos["M6"] = lambda indice: np.where(indice.month == 6, 260.0, 10.0)
    r = correr(constante(puntos), "comparar_meses", mes_a="2026-05", mes_b="2026-06").contenido
    assert r["medidores"][0]["punto"] == "M6" and "más que mayo en «M6»" in r["conclusion"]
    assert r["medidores_sin_detallar"] == 2


def test_sin_jerarquia_la_proyeccion_dice_cuantos_medidores_no_muestra():
    puntos = {f"M{i}": 10.0 * i for i in range(1, 7)}
    r = correr(constante(puntos), "proyectar_consumo").contenido
    assert [f["punto"] for f in r["medidores"]] == ["M6", "M5", "M4", "M3"] and r["medidores_sin_mostrar"] == 2


def test_un_medidor_sin_datos_en_un_mes_no_aparece_como_sin_cambios():
    contexto = constante({"Viejo": 10.0, "Nuevo": 10.0}, desde_de={"Nuevo": "2026-06-01"})
    r = correr(contexto, "comparar_meses", mes_a="2026-05", mes_b="2026-06").contenido
    assert "sin cambios apreciables en «Nuevo»" not in r["conclusion"] and "No hay datos" in r["conclusion"]
    assert "No hay datos suficientes de «Nuevo»" in fila(r["medidores"], "Nuevo")["frase"]


def test_un_medidor_que_empezo_a_medio_mes_se_compara_con_sus_propios_dias():
    contexto = constante({"Viejo": 10.0, "Nuevo": 10.0}, desde_de={"Nuevo": "2026-05-16"})
    r = correr(contexto, "comparar_meses", mes_a="2026-05", mes_b="2026-06").contenido
    nuevo = fila(r["medidores"], "Nuevo")
    assert all(abs(f["diferencia_kwh_por_dia"]) < 1 for f in nuevo["por_franja_horaria"])
    assert "mayo 16" in nuevo["frase"]
    proyeccion = correr(contexto, "proyectar_consumo", mes="2026-06", punto="Nuevo").contenido
    assert all("cambio_contra_el_anterior_pct" not in f for f in proyeccion.get("medidores", []))


def test_un_medidor_estable_no_consume_cero_mas():
    r = correr(constante({"M": 10.0}), "comparar_meses", mes_a="2026-05", mes_b="2026-06").contenido
    frase = fila(r["medidores"], "M")["frase"]
    assert "prácticamente lo mismo que mayo" in frase and "0 kWh más" not in frase
    assert "240 kWh menos" in frase and "30 días" in frase and "31" in frase
    assert r["conclusion"] == "Por día, junio consumió prácticamente lo mismo que mayo en «M»."


def test_con_un_solo_mes_los_dias_raros_no_son_cero_sino_no_determinables():
    contexto = constante({"M": 10.0}, desde="2026-04-01", hasta="2026-04-30 23:00")
    r = correr(contexto, "dias_sobre_la_base").contenido
    assert r["estado"] == "no_determinable" and "mes anterior" in r["motivo"]


def test_sin_meses_de_prueba_la_proyeccion_no_inventa_un_rango():
    contexto = constante({"M": 10.0}, desde="2026-04-01", hasta="2026-04-30 23:00")
    m = fila(correr(contexto, "proyectar_consumo").contenido["medidores"], "M")
    assert "kwh_minimo_estimado" not in m and "kwh_maximo_estimado" not in m and "sin_rango" in m


def test_el_rango_de_una_proyeccion_nunca_baja_de_cero():
    salta = {"M": lambda indice: np.where(indice.month == 5, 500.0, 2.0)}
    m = fila(correr(constante(salta), "proyectar_consumo").contenido["medidores"], "M")
    assert m["kwh_minimo_estimado"] >= 0 and "poco confiable" in m["advertencia"]


def test_con_muchas_anomalias_lo_que_dice_mostrar_es_lo_que_muestra():
    indice = pd.date_range("2026-04-01", "2026-06-30 23:00", freq="h")
    raro = np.where((indice.dayofyear % 9 == 0) & (indice.hour < 6), 300.0, 10.0)  # madrugadas disparadas
    contexto = constante(
        {f"Tablero con un nombre bastante largo número {i:02d}": lambda _: raro for i in range(12)},
        hasta="2026-06-30 23:00",
    )
    r = crear_registro(contexto).ejecutar("detectar_anomalias", {})
    assert r.ok and "_recortado" not in r.texto
    assert r.contenido["mostrados"] == len(r.contenido["hallazgos"])
    assert r.contenido["omitidos"] == r.contenido["total"] - r.contenido["mostrados"]


def test_en_un_local_grande_la_comparacion_no_pierde_medidores_al_recortarse():
    nombres = {f"Tablero general de la ampliación número {i}": 100.0 + i for i in range(4)}
    jerarquia = {
        p: tuple(f"Sub-tablero de alumbrado y fuerza {i}.{j}" for j in range(6)) for i, p in enumerate(nombres)
    }
    potencias = {**nombres, **{h: 10.0 for hs in jerarquia.values() for h in hs}}
    contexto = constante(potencias, jerarquia=jerarquia)
    r = crear_registro(contexto).ejecutar("comparar_meses", {"mes_a": "2026-05", "mes_b": "2026-06"})
    assert r.ok and "_recortado" not in r.texto
    assert len(r.contenido["medidores"]) == 4 and all(m["frase"] for m in r.contenido["medidores"])
