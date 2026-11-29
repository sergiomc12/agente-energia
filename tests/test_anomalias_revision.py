"""Defectos que halló la revisión independiente de F08: cada prueba reproduce uno (escritas antes de corregirlo)."""

import warnings

import numpy as np
import pandas as pd
import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.evaluacion.emparejar import emparejar
from agente_energia.herramientas.anomalias import (
    analizar_anomalias,
    consumo_nocturno,
    contador_plano,
    desviacion_sostenida,
    detectar_anomalias,
)
from agente_energia.herramientas.energia import CALENDARIO_2026, CalendarioPunta
from agente_energia.modelos import Hallazgo
from agente_energia.sintetico.generador import AnomaliaInyectada
from tests.test_anomalias_utiles import Cambio, local_sano, punto, unir

SIN_FERIADOS = CalendarioPunta()


def noche(dia, kw=20.0, h0="01:00", h1="04:00", mes="05"):
    return Cambio(f"2026-{mes}-{dia:02d} {h0}", f"2026-{mes}-{dia:02d} {h1}", sumar_kw=kw)


def tipos_de(hallazgos, nombre):
    return sorted(h.tipo for h in hallazgos if h.punto == nombre)


# --- el conjunto trabaja con cada racha, no con el rango de fechas del patrón ----------------------------------


def test_un_pico_de_otro_horario_no_se_pierde_por_caer_dentro_de_un_patron_nocturno():
    cambios = [noche(d) for d in (12, 13, 14, 15)] + [noche(14, kw=100.0, h0="19:00", h1="19:30")]
    df = local_sano(dias=42, aire={"cambios": cambios})
    assert tipos_de(detectar_anomalias(df, calendario=SIN_FERIADOS), "Aire") == ["consumo_nocturno", "pico_hora_punta"]


def test_una_lectura_imposible_de_un_dia_solo_quita_ese_dia_del_patron():
    df = local_sano(dias=42, aire={"cambios": [noche(d) for d in (12, 13, 14, 15)]})
    imposible = Hallazgo(
        tipo="lectura_imposible",
        punto="Aire",
        severidad="alta",
        explicacion="kW mayor que kVA",
        inicio=pd.Timestamp("2026-05-14"),
        fin=pd.Timestamp("2026-05-15"),
    )
    h = [x for x in detectar_anomalias(df, calendario=SIN_FERIADOS, hallazgos_calidad=[imposible]) if x.punto == "Aire"]
    assert [(x.tipo, x.evidencia["eventos"]) for x in h] == [("consumo_nocturno", 3)]


def test_un_tramo_sostenido_que_absorbe_excesos_hereda_su_severidad_y_su_potencia_maxima():
    cambios = [noche(d, kw=90.0) for d in range(12, 18)]  # +90 kW seis noches: +19 % de energía diaria
    df = local_sano(dias=42, aire={"cambios": cambios})
    h = [x for x in detectar_anomalias(df, calendario=SIN_FERIADOS) if x.punto == "Aire"]
    assert [x.tipo for x in h] == ["desviacion_sostenida"]
    assert h[0].severidad == "alta"
    assert h[0].evidencia["exceso_kw_max"] >= 80.0
    assert h[0].evidencia["eventos_absorbidos"] >= 1


# --- puntos que no se pueden evaluar se dicen ----------------------------------


def bomba(extra=()):
    """Una bomba que marcha 30 min al día: su p95 de potencia es 0, pero sí tiene una escala y una rutina."""
    diaria = Cambio("2026-05-04", "2026-06-01", sumar_kw=40.0, horas=(12.0, 12.5))
    return punto("Bomba", kw_abierto=0.0, kw_cerrado=0.0, kw_exacto=True, cambios=[diaria, *extra])


def test_un_punto_con_potencia_p95_nula_pero_con_rutina_si_se_evalua():
    noche_rara = Cambio("2026-05-13 02:00", "2026-05-13 05:00", sumar_kw=40.0)
    df = unir(bomba([noche_rara]), local_sano())
    h = [x for x in consumo_nocturno(df, calendario=SIN_FERIADOS) if x.punto == "Bomba"]
    assert len(h) == 1 and h[0].inicio == pd.Timestamp("2026-05-13 02:00")


def test_un_punto_que_nunca_consume_se_declara_no_determinable_con_aviso():
    muerto = punto("Muerto", kw_abierto=0.0, kw_cerrado=0.0, kw_exacto=True)
    with pytest.warns(UserWarning, match="Muerto"):
        resultado = analizar_anomalias(unir(muerto, local_sano()), calendario=SIN_FERIADOS)
    assert "Muerto" in resultado.puntos_no_determinables


def test_sin_la_columna_de_potencia_la_desviacion_sostenida_usa_el_contador():
    cambio = Cambio("2026-05-18", "2026-05-23", sumar_kw=30.0, horas=(0.0, 6.0))
    df = local_sano(dias=70, luces={"cambios": [cambio]}).drop(columns=["kw"])
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # sin avisos espurios por la columna ausente
        h = desviacion_sostenida(df, calendario=SIN_FERIADOS)
    assert [x.punto for x in h] == ["Luces"]


def test_contador_plano_sin_potencia_ni_corriente_con_tension_falla_con_error_accionable():
    df = local_sano(dias=3).drop(columns=["kw", "v_rs", "v_st", "v_rt"])
    with pytest.raises(ErrorDatos) as error:
        contador_plano(df)
    assert all(palabra in str(error.value) for palabra in ("ERROR", "WHY", "FIX"))


def test_un_contador_sin_lecturas_validas_se_avisa_y_no_queda_como_sano():
    sin_contador = punto("Sin contador").assign(kwh_adelante=np.nan)
    df = unir(sin_contador, local_sano())
    with pytest.warns(UserWarning, match="Sin contador"):
        assert contador_plano(df) == []


def test_un_contador_congelado_no_se_informa_ademas_como_equipo_detenido():
    df = local_sano(dias=42, aire={"plano": [("2026-05-12 00:00", "2026-05-14 00:00")]})
    assert tipos_de(detectar_anomalias(df, calendario=SIN_FERIADOS), "Aire") == ["contador_plano", "contador_plano"]


def test_con_poca_base_exigible_los_dias_minimos_de_la_base_no_bajan_de_cinco():
    with pytest.raises(ErrorDatos, match="min_dias_base"):
        analizar_anomalias(local_sano(dias=3), min_dias_base=4)


# --- días parciales, base nula, medianoche, calendario ----------------------------------


def test_un_dia_parcial_al_final_de_los_datos_no_se_confunde_con_un_consumo_bajo():
    jueves_bajo = Cambio("2026-05-21", "2026-05-22", factor=0.5)
    df = local_sano(dias=21, luces={"cambios": [jueves_bajo]})
    corte = df[df["ts"] < "2026-05-22 19:00"]  # el viernes llega solo hasta las 19:00
    assert desviacion_sostenida(corte, calendario=SIN_FERIADOS) == []


def test_una_base_casi_nula_no_da_porcentajes_absurdos():
    arranque = Cambio("2026-05-20", "2026-05-22", sumar_kw=5.0)
    apagado = punto("Generador", dias=70, kw_abierto=0.0, kw_cerrado=0.0, kw_exacto=True, cambios=[arranque])
    h = desviacion_sostenida(apagado, calendario=SIN_FERIADOS)
    assert len(h) == 1 and h[0].severidad == "media"
    assert "desviacion_pct" not in h[0].evidencia
    assert "%" not in h[0].explicacion


def test_un_equipo_que_arranca_antes_y_despues_de_medianoche_es_un_solo_patron():
    a = Cambio("2026-05-12 23:30", "2026-05-13 02:30", sumar_kw=40.0)
    b = Cambio("2026-05-14 00:30", "2026-05-14 02:30", sumar_kw=40.0)
    df = local_sano(aire={"cambios": [a, b]})
    h = [x for x in consumo_nocturno(df, horario_cerrado=(22.0, 8.0), calendario=SIN_FERIADOS) if x.punto == "Aire"]
    assert len(h) == 1 and h[0].evidencia["eventos"] == 2


def test_un_calendario_de_otro_anio_avisa_que_los_feriados_no_cubren_los_datos():
    df = local_sano(dias=14, inicio="2027-03-01")
    with pytest.warns(UserWarning, match="feriados"):
        analizar_anomalias(df, calendario=CALENDARIO_2026)


def test_un_calendario_que_cubre_los_datos_o_sin_feriados_no_avisa_del_calendario():
    with warnings.catch_warnings(record=True) as avisos:
        warnings.simplefilter("always")
        analizar_anomalias(local_sano(dias=14, inicio="2027-03-01"), calendario=SIN_FERIADOS)
        analizar_anomalias(local_sano(dias=14), calendario=CALENDARIO_2026)
    assert not [a for a in avisos if "feriados" in str(a.message)]


def test_con_un_solo_dia_no_se_infiere_un_horario_cerrado():
    with pytest.warns(UserWarning, match="horario cerrado"):
        resultado = analizar_anomalias(local_sano(dias=1), calendario=SIN_FERIADOS)
    assert resultado.horario_cerrado is None


# --- entradas inválidas ----------------------------------


def test_marcas_de_tiempo_con_zona_horaria_fallan_con_error_accionable():
    df = local_sano(dias=3)
    df["ts"] = df["ts"].dt.tz_localize("America/Lima")
    with pytest.raises(ErrorDatos, match="zona horaria"):
        consumo_nocturno(df)


def test_marcas_de_tiempo_vacias_fallan_con_error_accionable():
    df = local_sano(dias=3)
    df.loc[5, "ts"] = pd.NaT
    with pytest.raises(ErrorDatos, match="FIX"):
        consumo_nocturno(df)


@pytest.mark.parametrize(
    ("funcion", "parametros"),
    [
        (consumo_nocturno, {"horario_cerrado": (24.0, 0.0)}),
        (desviacion_sostenida, {"min_dias": 0}),
        (desviacion_sostenida, {"desviacion_relativa_minima": -0.1}),
        (contador_plano, {"carga_minima": 0.0}),
        (contador_plano, {"carga_minima": 1.5}),
        (contador_plano, {"resoluciones_minimas": -1.0}),
    ],
)
def test_otros_parametros_invalidos_fallan_con_error_accionable(funcion, parametros):
    with pytest.raises(ErrorDatos, match="FIX"):
        funcion(local_sano(dias=3), **parametros)


def test_contador_plano_con_marcas_repetidas_falla_como_los_demas_detectores():
    df = local_sano(dias=3)
    with pytest.raises(ErrorDatos, match="FIX"):
        contador_plano(pd.concat([df, df.iloc[:5]], ignore_index=True))


# --- emparejar ----------------------------------


def test_emparejar_acepta_un_solo_tipo_como_texto():
    inicio, fin = pd.Timestamp("2026-05-13 01:00"), pd.Timestamp("2026-05-13 04:00")
    verdad = [AnomaliaInyectada("consumo_nocturno", "S1", "A", inicio, fin, "x")]
    h = [Hallazgo(tipo="consumo_nocturno", punto="A", severidad="alta", explicacion="x", inicio=inicio, fin=fin)]
    assert emparejar(h, verdad, "30min", tipos="consumo_nocturno").total.verdaderos_positivos == 1
    assert emparejar(h, verdad, "30min", tipos="consumo").total.verdaderos_positivos == 0  # no es subcadena
