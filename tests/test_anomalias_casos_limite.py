"""Casos límite de las anomalías: series cortas, puntos sin variación, huecos, cadencias, errores, entradas intactas."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.anomalias import (
    analizar_anomalias,
    consumo_nocturno,
    contador_plano,
    desviacion_sostenida,
    detectar_anomalias,
    pico_hora_punta,
)
from agente_energia.herramientas.anomalias_perfil import _tramo_circular_mas_largo, base_robusta
from agente_energia.herramientas.energia import CalendarioPunta
from agente_energia.modelos import Hallazgo
from tests.test_anomalias_utiles import Cambio, local_sano, punto, unir

SIN_FERIADOS = CalendarioPunta()
MIERCOLES = "2026-05-13"
DETECTORES = (consumo_nocturno, pico_hora_punta, contador_plano, desviacion_sostenida)


# --- serie corta o sin base -----------------------------------------------------------------------


@pytest.mark.parametrize("detector", [consumo_nocturno, pico_hora_punta, desviacion_sostenida])
def test_con_pocos_dias_devuelve_vacio_y_avisa_en_vez_de_adivinar(detector):
    df = local_sano(dias=5)  # solo 5 laborables: menos de 7 días del mismo tipo
    with pytest.warns(UserWarning, match="días"):
        assert detector(df, calendario=SIN_FERIADOS) == []


def test_el_aviso_dice_que_punto_y_cuantos_dias_faltan():
    with pytest.warns(UserWarning) as avisos:
        consumo_nocturno(local_sano(dias=5), calendario=SIN_FERIADOS)
    texto = " ".join(str(a.message) for a in avisos)
    assert "Aire" in texto and "laborable" in texto and "7" in texto


def test_con_el_minimo_de_dias_si_opina():
    cambio = Cambio(f"{MIERCOLES} 01:00", f"{MIERCOLES} 04:00", sumar_kw=90.0)
    df = local_sano(dias=14, aire={"cambios": [cambio]})  # 10 laborables
    assert [h.punto for h in consumo_nocturno(df, calendario=SIN_FERIADOS)] == ["Aire"]


def test_el_minimo_de_dias_de_la_base_es_un_parametro():
    cambio = Cambio(f"{MIERCOLES} 01:00", f"{MIERCOLES} 04:00", sumar_kw=90.0)
    df = local_sano(dias=14, aire={"cambios": [cambio]})
    with pytest.warns(UserWarning, match="días"):
        assert consumo_nocturno(df, calendario=SIN_FERIADOS, min_dias_base=11) == []


def test_analizar_anomalias_junta_los_avisos_en_el_resultado():
    resultado = analizar_anomalias(local_sano(dias=5), calendario=SIN_FERIADOS)
    assert resultado.hallazgos == ()
    assert any("días" in aviso for aviso in resultado.avisos)


# --- punto sin variación, sin carga, con huecos ---------------------------------------------------


def test_un_punto_sin_variacion_no_produce_hallazgos():
    plano = punto("Fijo", kw_abierto=50.0, kw_cerrado=50.0, factor_domingo=1.0, kw_exacto=True)
    assert detectar_anomalias(plano, calendario=SIN_FERIADOS) == []


def test_un_punto_sin_variacion_detecta_un_salto_real_aunque_su_mad_sea_cero():
    cambio = Cambio(f"{MIERCOLES} 19:00", f"{MIERCOLES} 20:00", sumar_kw=25.0)
    plano = punto("Fijo", kw_abierto=50.0, kw_cerrado=50.0, factor_domingo=1.0, kw_exacto=True, cambios=[cambio])
    hallazgos = pico_hora_punta(plano, calendario=SIN_FERIADOS)
    assert [h.tipo for h in hallazgos] == ["pico_hora_punta"]


def test_un_punto_sin_carga_no_produce_hallazgos_ni_errores():
    muerto = punto("Muerto", kw_abierto=0.0, kw_cerrado=0.0, kw_exacto=True)
    assert detectar_anomalias(muerto, calendario=SIN_FERIADOS) == []


def test_un_punto_con_toda_la_potencia_ausente_se_avisa_y_se_omite():
    sin_kw = punto("Sin kW").assign(kw=np.nan)
    df = unir(sin_kw, local_sano())
    with pytest.warns(UserWarning, match="Sin kW"):
        resultado = analizar_anomalias(df, calendario=SIN_FERIADOS)
    assert all(h.punto != "Sin kW" for h in resultado.hallazgos)
    assert "Sin kW" in resultado.puntos_no_determinables


def test_un_punto_con_una_sola_lectura_no_rompe_nada():
    una = punto("Una", dias=1).iloc[:1]
    df = unir(una, local_sano())
    assert isinstance(detectar_anomalias(df, calendario=SIN_FERIADOS), list)


def test_los_huecos_y_los_falsos_ceros_ya_normalizados_no_inventan_anomalias():
    df = local_sano(semilla=4)
    azar = np.random.default_rng(0)
    quitar = azar.random(len(df)) < 0.04
    df.loc[quitar, ["kw", "kvar", "kwh_adelante", "v_rs", "v_st", "v_rt", "i_r", "i_s", "i_t"]] = np.nan
    assert detectar_anomalias(df, calendario=SIN_FERIADOS) == []


def test_un_dia_sin_ninguna_lectura_no_es_un_consumo_bajo():
    df = local_sano(dias=70)
    sin_dia = df[~((df["ts"] >= "2026-05-20") & (df["ts"] < "2026-05-22"))]
    assert desviacion_sostenida(sin_dia, calendario=SIN_FERIADOS) == []


def test_un_corte_largo_de_datos_no_se_confunde_con_un_pico():
    df = local_sano(dias=28)
    corte = df[~((df["ts"] >= f"{MIERCOLES} 17:00") & (df["ts"] < f"{MIERCOLES} 21:00"))]
    assert pico_hora_punta(corte, calendario=SIN_FERIADOS) == []


# --- cadencia de cada punto -----------------------------------------------------------------------


@pytest.mark.parametrize("cadencia", [1, 5, 15, 60])
def test_el_consumo_nocturno_se_detecta_con_cualquier_cadencia(cadencia):
    cambio = Cambio(f"{MIERCOLES} 01:00", f"{MIERCOLES} 05:00", sumar_kw=90.0)
    df = local_sano(cadencia=cadencia, aire={"cambios": [cambio]})
    hallazgos = [h for h in consumo_nocturno(df, calendario=SIN_FERIADOS) if h.punto == "Aire"]
    assert len(hallazgos) == 1
    assert hallazgos[0].inicio == pd.Timestamp(f"{MIERCOLES} 01:00")
    assert hallazgos[0].fin == pd.Timestamp(f"{MIERCOLES} 05:00")
    assert hallazgos[0].evidencia["exceso_kwh"] == pytest.approx(360.0, rel=0.1)


def test_cada_punto_usa_su_propia_cadencia_cuando_se_mezclan():
    cambio = Cambio(f"{MIERCOLES} 01:00", f"{MIERCOLES} 05:00", sumar_kw=90.0)
    rapido = punto("Rapido", kw_abierto=100.0, kw_cerrado=0.0, cadencia=1, cambios=[cambio])
    lento = punto("Lento", kw_abierto=100.0, kw_cerrado=0.0, cadencia=60, semilla=2, cambios=[cambio])
    hallazgos = consumo_nocturno(unir(rapido, lento), calendario=SIN_FERIADOS)
    assert sorted(h.punto for h in hallazgos) == ["Lento", "Rapido"]


def test_con_cadencia_mayor_que_una_hora_no_se_determina_y_se_avisa():
    df = unir(punto("Lentisimo", dias=120, cadencia=120, kw_abierto=10.0, kw_cerrado=1.0))
    with pytest.warns(UserWarning, match="cadencia"):
        assert consumo_nocturno(df, calendario=SIN_FERIADOS) == []


# --- errores accionables --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("detector", "columnas"),
    [
        (consumo_nocturno, ["kw"]),
        (pico_hora_punta, ["kw"]),
        (contador_plano, ["kwh_adelante"]),
        (desviacion_sostenida, ["kw", "kwh_adelante"]),
        (consumo_nocturno, ["ts"]),
        (contador_plano, ["punto"]),
    ],
)
def test_una_tabla_sin_columnas_obligatorias_falla_con_error_accionable(detector, columnas):
    df = local_sano(dias=3).drop(columns=columnas)
    with pytest.raises(ErrorDatos) as error:
        detector(df)
    texto = str(error.value)
    assert "ERROR" in texto and "WHY" in texto and "FIX" in texto and columnas[0] in texto


@pytest.mark.parametrize("detector", DETECTORES)
def test_una_tabla_vacia_falla_con_error_accionable(detector):
    with pytest.raises(ErrorDatos, match="WHY"):
        detector(local_sano(dias=3).iloc[:0])


def test_marcas_de_tiempo_repetidas_en_un_punto_fallan_con_error_accionable():
    df = local_sano(dias=3)
    repetida = pd.concat([df, df.iloc[:5]], ignore_index=True)
    with pytest.raises(ErrorDatos, match="FIX"):
        consumo_nocturno(repetida)


@pytest.mark.parametrize(
    "parametros",
    [
        {"umbral_z": 0.0},
        {"umbral_z": -2.0},
        {"duracion_minima_min": 0},
        {"horario_cerrado": (22.0, 22.0)},
        {"horario_cerrado": (-1.0, 6.0)},
        {"horario_cerrado": (22.0, 25.0)},
    ],
)
def test_los_parametros_invalidos_fallan_con_error_accionable(parametros):
    with pytest.raises(ErrorDatos) as error:
        consumo_nocturno(local_sano(dias=3), **parametros)
    assert "FIX" in str(error.value)


def test_el_minimo_de_dias_de_la_base_no_baja_de_cinco():
    with pytest.raises(ErrorDatos, match="min_dias_base"):
        pico_hora_punta(local_sano(dias=3), min_dias_base=2)


# --- inmutabilidad y formas de entrada ------------------------------------------------------------


def test_ningun_detector_modifica_la_tabla_de_entrada():
    cambio = Cambio(f"{MIERCOLES} 01:00", f"{MIERCOLES} 04:00", sumar_kw=90.0)
    df = local_sano(aire={"cambios": [cambio]})
    copia = df.copy(deep=True)
    for detector in DETECTORES:
        detector(df)
    detectar_anomalias(df)
    pd.testing.assert_frame_equal(df, copia)


def test_una_tabla_con_indice_repetido_funciona_igual():
    cambio = Cambio(f"{MIERCOLES} 01:00", f"{MIERCOLES} 04:00", sumar_kw=90.0)
    aire = punto("Aire", kw_abierto=100.0, kw_cerrado=0.0, cambios=[cambio])
    luces = punto("Luces", semilla=3)
    unida = pd.concat([aire, luces])  # sin reiniciar el índice: cada etiqueta aparece dos veces
    assert not unida.index.is_unique
    esperado = consumo_nocturno(unir(aire, luces), calendario=SIN_FERIADOS)
    assert esperado and consumo_nocturno(unida, calendario=SIN_FERIADOS) == esperado


def test_el_orden_de_las_filas_de_entrada_no_cambia_el_resultado():
    cambio = Cambio(f"{MIERCOLES} 01:00", f"{MIERCOLES} 04:00", sumar_kw=90.0)
    df = local_sano(aire={"cambios": [cambio]})
    barajada = df.sample(frac=1.0, random_state=1)
    assert consumo_nocturno(barajada, calendario=SIN_FERIADOS) == consumo_nocturno(df, calendario=SIN_FERIADOS)


def test_el_resultado_son_hallazgos_validos():
    cambio = Cambio(f"{MIERCOLES} 19:00", f"{MIERCOLES} 19:30", sumar_kw=70.0)
    df = local_sano(aire={"cambios": [cambio]})
    hallazgos = detectar_anomalias(df, calendario=SIN_FERIADOS)
    assert hallazgos and all(isinstance(h, Hallazgo) for h in hallazgos)
    assert all(isinstance(v, int | float | str) for h in hallazgos for v in h.evidencia.values())


# --- rutas de respaldo: sin contador, sin potencia, poca resolución, horarios especiales ----------


def luz_de_madrugada(desde, hasta, kw=30.0):
    return Cambio(desde, hasta, sumar_kw=kw, horas=(0.0, 6.0))


def test_sin_contador_la_energia_diaria_sale_de_la_integral_de_la_potencia():
    cambios = [luz_de_madrugada("2026-05-18", "2026-05-23")]
    sin_contador = local_sano(dias=70, luces={"cambios": cambios}).assign(kwh_adelante=np.nan)
    h = [x for x in desviacion_sostenida(sin_contador, calendario=SIN_FERIADOS) if x.punto == "Luces"]
    assert len(h) == 1 and h[0].evidencia["dias"] == 5
    sin_columna = local_sano(dias=70, luces={"cambios": cambios}).drop(columns=["kwh_adelante"])
    assert [x.punto for x in desviacion_sostenida(sin_columna, calendario=SIN_FERIADOS)] == ["Luces"]


def test_con_cadencia_mayor_que_una_hora_no_hay_energia_diaria_y_se_avisa():
    df = unir(punto("Lentisimo", dias=120, cadencia=120))
    with pytest.warns(UserWarning, match="energía diaria"):
        assert desviacion_sostenida(df, calendario=SIN_FERIADOS) == []


def test_un_punto_sin_carga_junto_a_puntos_normales_no_afecta_a_los_demas():
    muerto = punto("Muerto", kw_abierto=0.0, kw_cerrado=0.0, kw_exacto=True)
    cambio = Cambio(f"{MIERCOLES} 01:00", f"{MIERCOLES} 04:00", sumar_kw=90.0)
    hallazgos = consumo_nocturno(unir(muerto, local_sano(aire={"cambios": [cambio]})), calendario=SIN_FERIADOS)
    assert [h.punto for h in hallazgos] == ["Aire"]


def test_una_columna_de_tiempo_que_no_son_fechas_falla_con_error_accionable():
    df = local_sano(dias=3).assign(ts=lambda d: d["ts"].dt.strftime("%Y-%m-%d %H:%M"))
    with pytest.raises(ErrorDatos, match="ts"):
        consumo_nocturno(df)


def test_un_cierre_de_una_sola_hora_no_alcanza_para_inferir_el_horario():
    # abierto 23 de las 24 horas: la única hora de menor consumo no forma un periodo cerrado
    casi24 = [punto(n, horario=(0.0, 23.0), semilla=k) for k, n in enumerate(("A", "B"))]
    with pytest.warns(UserWarning, match="al menos 2 horas"):
        assert consumo_nocturno(unir(*casi24), calendario=SIN_FERIADOS) == []


def test_un_exceso_que_cruza_la_medianoche_se_describe_con_las_dos_fechas():
    cambio = Cambio(f"{MIERCOLES} 23:00", "2026-05-14 02:00", sumar_kw=90.0)
    df = local_sano(aire={"cambios": [cambio]})
    h = consumo_nocturno(df, horario_cerrado=(22.0, 8.0), calendario=SIN_FERIADOS)[0]
    assert h.inicio == pd.Timestamp(f"{MIERCOLES} 23:00") and h.fin == pd.Timestamp("2026-05-14 02:00")
    assert "13/05/2026 23:00 al 14/05/2026 02:00" in h.explicacion


def test_un_exceso_que_termina_a_medianoche_se_describe_hasta_las_24():
    cambio = Cambio(f"{MIERCOLES} 22:00", "2026-05-14 00:00", sumar_kw=90.0)
    df = local_sano(aire={"cambios": [cambio]})
    h = consumo_nocturno(df, horario_cerrado=(22.0, 8.0), calendario=SIN_FERIADOS)[0]
    assert "de 22:00 a 24:00" in h.explicacion


def test_un_tramo_sostenido_pequeno_pero_claro_es_de_severidad_baja():
    cambio = Cambio("2026-05-20", "2026-05-22", factor=1.18)  # +18 % dos días: pasa el piso de 15 % y 3,5 sigmas
    h = desviacion_sostenida(local_sano(dias=70, luces={"cambios": [cambio]}), calendario=SIN_FERIADOS)
    assert [x.severidad for x in h] == ["baja"]


def test_la_base_de_una_matriz_sin_ninguna_carga_no_inventa_escala():
    base = base_robusta(np.zeros((14, 96)), np.array(["laborable"] * 14), 7, piso_abs=0.5, vecinos=2, factor_ruido=0.5)
    assert np.allclose(base.sigma, 0.5) and np.allclose(base.mediana, 0.0)


def test_el_tramo_circular_mas_largo_cruza_la_medianoche_y_descarta_lo_trivial():
    cerrado_de_noche = np.array([h >= 22 or h < 6 for h in range(24)])
    assert _tramo_circular_mas_largo(cerrado_de_noche) == (22, 8)
    assert _tramo_circular_mas_largo(np.zeros(24, dtype=bool)) is None
    assert _tramo_circular_mas_largo(np.ones(24, dtype=bool)) is None


# --- contador plano: poca resolución, sin datos y corrientes ----------------------------------------


def con_contador_grueso(df, paso_kwh):
    """El mismo punto pero con un contador que solo avanza de a `paso_kwh` (poca resolución)."""
    return df.assign(kwh_adelante=np.floor(df["kwh_adelante"] / paso_kwh) * paso_kwh)


def test_un_contador_de_poca_resolucion_con_carga_pequena_no_es_un_contador_plano():
    # de noche (4 kW) el contador de 10 en 10 kWh tarda horas en subir: no avanzar ahí no es una falla
    grueso = con_contador_grueso(punto("Fino", kw_abierto=60.0, kw_cerrado=4.0), 10.0)
    assert contador_plano(grueso) == []


def test_un_contador_congelado_se_detecta_aunque_sea_de_poca_resolucion_si_la_energia_es_mucha():
    base = punto("Fino", kw_abierto=60.0, kw_cerrado=4.0, plano=[(f"{MIERCOLES} 10:00", f"{MIERCOLES} 14:00")])
    h = contador_plano(con_contador_grueso(base, 1.0))
    assert [x.punto for x in h] == ["Fino"]


def test_sin_lecturas_de_potencia_ni_de_corriente_en_la_ventana_no_se_puede_opinar():
    base = punto("Ciego", plano=[(f"{MIERCOLES} 10:00", f"{MIERCOLES} 13:00")])
    ventana = (base["ts"] >= f"{MIERCOLES} 10:00") & (base["ts"] < f"{MIERCOLES} 13:00")
    ciego = base.copy()
    ciego.loc[ventana, ["kw", "i_r", "i_s", "i_t"]] = np.nan
    assert contador_plano(ciego) == []


def test_si_falta_la_potencia_se_usa_la_corriente_para_saber_si_habia_carga():
    base = punto("Corriente", plano=[(f"{MIERCOLES} 10:00", f"{MIERCOLES} 13:00")])
    ventana = (base["ts"] >= f"{MIERCOLES} 09:00") & (base["ts"] < f"{MIERCOLES} 14:00")
    solo_corriente = base.copy()
    solo_corriente.loc[ventana, "kw"] = np.nan  # la potencia se perdió, la corriente sigue ahí
    h = contador_plano(solo_corriente)
    assert [x.punto for x in h] == ["Corriente"]
    assert h[0].evidencia["observado_kw"] == pytest.approx(60.0, rel=0.25)


def test_un_contador_congelado_con_una_carga_que_oscila_cerca_del_umbral_es_una_sola_racha():
    # de noche el domingo la carga es ~5 kW (el umbral es 3 kW) y el ruido la baja del umbral a ratos
    base = punto("Oscila", dias=14, plano=[("2026-05-17 10:00", "2026-05-17 20:00")])
    h = contador_plano(base)
    assert len(h) == 1 and h[0].evidencia["duracion_h"] == pytest.approx(10.0, abs=0.1)


def test_un_contador_plano_sin_lecturas_posteriores_no_dice_si_se_recupero():
    base = punto("Final", dias=14, kw_cerrado=30.0, plano=[("2026-05-17 10:00", "2026-05-18 00:00")])  # hasta el final
    h = contador_plano(base)
    assert [x.evidencia["recuperado_al_reanudar"] for x in h] == ["no_determinable"]
    assert "kwh_salto_al_reanudar" not in h[0].evidencia
