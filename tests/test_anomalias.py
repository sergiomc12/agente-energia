"""Anomalías: consumo nocturno, pico en hora punta, contador plano y desviación sostenida (datos inventados)."""

import pandas as pd
import pytest

from agente_energia.herramientas.anomalias import (
    consumo_nocturno,
    contador_plano,
    desviacion_sostenida,
    pico_hora_punta,
)
from agente_energia.herramientas.anomalias_contador import tramos_sostenidos
from agente_energia.herramientas.energia import CalendarioPunta
from tests.test_anomalias_utiles import Cambio, local_sano, punto, unir

SIN_FERIADOS = CalendarioPunta()
MIERCOLES = "2026-05-13"


def uno(hallazgos, tipo, nombre):
    """El único hallazgo de ese tipo para ese punto (falla si no hay exactamente uno)."""
    encontrados = [h for h in hallazgos if h.tipo == tipo and h.punto == nombre]
    assert len(encontrados) == 1, [(h.tipo, h.punto, h.inicio, h.fin) for h in hallazgos]
    return encontrados[0]


# --- consumo nocturno -----------------------------------------------------------------------------


def test_consumo_nocturno_encuentra_el_equipo_encendido_de_madrugada():
    cambio = Cambio(f"{MIERCOLES} 01:00", f"{MIERCOLES} 04:00", sumar_kw=90.0)
    df = local_sano(aire={"cambios": [cambio]})
    h = uno(consumo_nocturno(df, calendario=SIN_FERIADOS), "consumo_nocturno", "Aire")
    assert h.inicio == pd.Timestamp(f"{MIERCOLES} 01:00")
    assert h.fin == pd.Timestamp(f"{MIERCOLES} 04:00")
    assert h.evidencia["duracion_h"] == pytest.approx(3.0)
    assert h.evidencia["exceso_kwh"] == pytest.approx(270.0, rel=0.1)
    assert h.evidencia["exceso_kw_max"] == pytest.approx(90.0, rel=0.15)
    assert h.evidencia["observado_kw"] == pytest.approx(90.0, rel=0.05)
    assert h.evidencia["base_kw"] == pytest.approx(0.0, abs=2.0)
    assert h.evidencia["kwh_en_punta"] == 0.0
    assert h.evidencia["z_robusto"] > 10
    assert h.severidad == "alta"


def test_consumo_nocturno_no_marca_un_local_sano():
    assert consumo_nocturno(local_sano(), calendario=SIN_FERIADOS) == []


def test_consumo_nocturno_no_confunde_el_consumo_de_la_jornada_con_el_de_la_noche():
    # +90 kW a las 11:00: es un exceso en horario abierto, no consumo nocturno ni en punta
    df = local_sano(aire={"cambios": [Cambio(f"{MIERCOLES} 11:00", f"{MIERCOLES} 13:00", sumar_kw=90.0)]})
    assert consumo_nocturno(df, calendario=SIN_FERIADOS) == []
    assert pico_hora_punta(df, calendario=SIN_FERIADOS) == []


def test_el_horario_cerrado_se_aprende_del_local_y_no_esta_fijo_a_las_22_horas():
    # turno de mañana: el local abre de 6 a 14 y está cerrado de 14 a 6; un equipo prendido a las 17 es nocturno
    cambio = Cambio(f"{MIERCOLES} 16:00", f"{MIERCOLES} 19:00", sumar_kw=90.0)
    comunes = {"horario": (6.0, 14.0)}
    aire = punto("Aire", kw_abierto=100.0, kw_cerrado=0.0, cambios=[cambio], **comunes)
    luces = punto("Luces", kw_abierto=60.0, kw_cerrado=8.0, semilla=5, **comunes)
    h = uno(consumo_nocturno(unir(aire, luces), calendario=SIN_FERIADOS), "consumo_nocturno", "Aire")
    assert h.inicio == pd.Timestamp(f"{MIERCOLES} 16:00")


def test_el_horario_cerrado_se_puede_pasar_como_parametro():
    cerca = Cambio(f"{MIERCOLES} 03:00", f"{MIERCOLES} 05:00", sumar_kw=90.0)
    lejos = Cambio(f"{MIERCOLES} 23:00", f"{MIERCOLES} 23:59", sumar_kw=90.0)
    df = local_sano(aire={"cambios": [cerca, lejos]})
    hallazgos = consumo_nocturno(df, horario_cerrado=(0.0, 6.0), calendario=SIN_FERIADOS)
    assert [h.inicio for h in hallazgos if h.punto == "Aire"] == [pd.Timestamp(f"{MIERCOLES} 03:00")]


def test_un_local_que_nunca_cierra_no_tiene_consumo_nocturno_y_lo_avisa():
    abierto24 = [
        punto(n, kw_abierto=50.0, kw_cerrado=48.0, semilla=k, factor_domingo=1.0) for k, n in enumerate(("A", "B"))
    ]
    with pytest.warns(UserWarning, match="horario cerrado"):
        assert consumo_nocturno(unir(*abierto24), calendario=SIN_FERIADOS) == []


# --- pico en hora punta ---------------------------------------------------------------------------


def test_pico_hora_punta_encuentra_el_salto_sobre_la_base():
    cambio = Cambio(f"{MIERCOLES} 19:00", f"{MIERCOLES} 19:30", sumar_kw=70.0)
    df = local_sano(aire={"cambios": [cambio]})
    h = uno(pico_hora_punta(df, calendario=SIN_FERIADOS), "pico_hora_punta", "Aire")
    assert h.inicio == pd.Timestamp(f"{MIERCOLES} 19:00")
    assert h.fin == pd.Timestamp(f"{MIERCOLES} 19:30")
    assert h.evidencia["exceso_kw_max"] == pytest.approx(70.0, rel=0.1)
    assert h.evidencia["exceso_kwh"] == pytest.approx(35.0, rel=0.1)
    assert h.evidencia["kwh_en_punta"] == pytest.approx(h.evidencia["exceso_kwh"])
    assert h.evidencia["base_kw"] == pytest.approx(100.0, rel=0.05)
    assert h.evidencia["observado_kw"] == pytest.approx(170.0, rel=0.05)


def test_pico_hora_punta_no_marca_un_local_sano():
    assert pico_hora_punta(local_sano(), calendario=SIN_FERIADOS) == []


def test_un_feriado_no_es_hora_punta():
    feriado = CalendarioPunta(feriados=(MIERCOLES,))
    cambio = Cambio(f"{MIERCOLES} 19:00", f"{MIERCOLES} 19:30", sumar_kw=70.0)
    df = local_sano(dias=70, aire={"cambios": [cambio]})
    assert pico_hora_punta(df, calendario=feriado) == []
    assert len(pico_hora_punta(df, calendario=SIN_FERIADOS)) == 1


def test_la_base_del_pico_es_la_del_propio_punto():
    # un punto que sube siempre a 200 kW en punta no produce pico; otro que sube 70 kW solo un día, sí
    cambio_fijo = Cambio("2026-05-04 00:00", "2026-06-01 00:00", sumar_kw=100.0, horas=(18.0, 23.0))
    puntual = Cambio(f"{MIERCOLES} 19:00", f"{MIERCOLES} 19:30", sumar_kw=70.0)
    df = unir(
        punto("Siempre", kw_abierto=100.0, kw_cerrado=0.0, cambios=[cambio_fijo]),
        punto("Un dia", kw_abierto=100.0, kw_cerrado=0.0, semilla=3, cambios=[puntual]),
    )
    hallazgos = pico_hora_punta(df, calendario=SIN_FERIADOS)
    assert [h.punto for h in hallazgos] == ["Un dia"]


# --- contador plano -------------------------------------------------------------------------------


def test_contador_plano_encuentra_el_contador_congelado_con_carga():
    df = local_sano(luces={"plano": [(f"{MIERCOLES} 10:00", f"{MIERCOLES} 13:00")]})
    h = uno(contador_plano(df), "contador_plano", "Luces")
    assert h.inicio == pd.Timestamp(f"{MIERCOLES} 10:00")
    assert h.fin == pd.Timestamp(f"{MIERCOLES} 12:59")
    assert h.evidencia["duracion_h"] == pytest.approx(3.0, abs=0.05)
    assert h.evidencia["observado_kw"] == pytest.approx(60.0, rel=0.1)
    assert h.evidencia["kwh_no_registrados"] == pytest.approx(180.0, rel=0.1)
    assert h.evidencia["recuperado_al_reanudar"] == "si"


def test_contador_plano_distingue_si_el_contador_no_se_puso_al_dia():
    df = local_sano(luces={"plano": [(f"{MIERCOLES} 10:00", f"{MIERCOLES} 13:00")]})
    luces = df[df["punto"] == "Luces"].copy()
    despues = luces["ts"] >= pd.Timestamp(f"{MIERCOLES} 13:00")
    luces.loc[despues, "kwh_adelante"] -= 150.0  # la energía de las 3 horas nunca se registró
    resto = df[df["punto"] != "Luces"]
    h = uno(contador_plano(unir(luces, resto)), "contador_plano", "Luces")
    assert h.evidencia["recuperado_al_reanudar"] == "no"
    assert h.severidad in ("media", "alta")


def test_contador_plano_no_marca_un_equipo_apagado():
    # el aire está en cero toda la noche: el contador no avanza porque no hay carga
    apagado = punto("Aire", kw_abierto=100.0, kw_cerrado=0.0, kw_exacto=True)
    assert contador_plano(apagado) == []


def test_contador_plano_no_marca_un_local_sano():
    assert contador_plano(local_sano()) == []


def test_contador_plano_ignora_una_congelacion_corta():
    df = local_sano(luces={"plano": [(f"{MIERCOLES} 10:00", f"{MIERCOLES} 10:12")]})
    assert contador_plano(df) == []


# --- desviación sostenida -------------------------------------------------------------------------


def luz_de_madrugada(desde, hasta, kw=30.0):
    return Cambio(desde, hasta, sumar_kw=kw, horas=(0.0, 6.0))


def test_desviacion_sostenida_encuentra_el_alumbrado_encendido_de_madrugada_durante_semanas():
    df = local_sano(dias=70, luces={"cambios": [luz_de_madrugada("2026-05-18", "2026-06-06")]})
    h = uno(desviacion_sostenida(df, calendario=SIN_FERIADOS), "desviacion_sostenida", "Luces")
    assert h.inicio == pd.Timestamp("2026-05-18")
    assert h.fin == pd.Timestamp("2026-06-06")
    assert h.evidencia["dias"] == 19
    assert h.evidencia["kwh_dia_observado"] > h.evidencia["kwh_dia_normal"]
    assert h.evidencia["exceso_kwh"] == pytest.approx(19 * 30 * 6, rel=0.12)
    assert h.evidencia["sentido"] == "alto"
    assert h.evidencia["z_robusto"] > 3.5


def test_desviacion_sostenida_informa_los_kwh_por_dia_normal_y_observado():
    df = local_sano(dias=70, luces={"cambios": [luz_de_madrugada("2026-05-18", "2026-06-06")]})
    h = uno(desviacion_sostenida(df, calendario=SIN_FERIADOS), "desviacion_sostenida", "Luces")
    normal_laborable = 60 * 14 + 8 * 10  # los sábados igual; los 2 domingos del tramo son 0,6 de eso
    assert h.evidencia["kwh_dia_normal"] == pytest.approx(normal_laborable * (1 - 0.4 * 2 / 19), rel=0.06)
    assert h.evidencia["kwh_dia_observado"] - h.evidencia["kwh_dia_normal"] == pytest.approx(180.0, rel=0.15)
    assert h.evidencia["base_kw"] == pytest.approx(h.evidencia["kwh_dia_normal"] / 24, rel=1e-3)
    assert h.evidencia["observado_kw"] == pytest.approx(h.evidencia["kwh_dia_observado"] / 24, rel=1e-3)


def test_desviacion_sostenida_encuentra_el_equipo_casi_apagado_varios_dias():
    apagon = Cambio("2026-05-27", "2026-06-01", factor=0.02)
    df = local_sano(dias=70, aire={"cambios": [apagon]})
    h = uno(desviacion_sostenida(df, calendario=SIN_FERIADOS), "desviacion_sostenida", "Aire")
    assert h.evidencia["sentido"] == "bajo"
    assert h.evidencia["exceso_kwh"] == 0.0
    assert h.evidencia["deficit_kwh"] > 0.8 * 5 * h.evidencia["kwh_dia_normal"]
    assert h.evidencia["kwh_dia_observado"] < 0.1 * h.evidencia["kwh_dia_normal"]
    assert h.inicio == pd.Timestamp("2026-05-27")


def test_un_solo_dia_distinto_no_es_un_tramo_sostenido():
    df = local_sano(dias=70, luces={"cambios": [luz_de_madrugada("2026-05-20", "2026-05-21", kw=60.0)]})
    assert desviacion_sostenida(df, calendario=SIN_FERIADOS) == []


def test_dos_dias_seguidos_distintos_ya_son_un_tramo():
    df = local_sano(dias=70, luces={"cambios": [luz_de_madrugada("2026-05-20", "2026-05-22", kw=60.0)]})
    h = uno(desviacion_sostenida(df, calendario=SIN_FERIADOS), "desviacion_sostenida", "Luces")
    assert h.evidencia["dias"] == 2


def test_el_fin_de_semana_normalmente_mas_bajo_no_se_marca_como_desviacion():
    assert desviacion_sostenida(local_sano(dias=70), calendario=SIN_FERIADOS) == []


def test_un_tramo_que_solo_afecta_los_dias_laborables_es_un_solo_hallazgo():
    cambios = [
        Cambio(f"2026-05-{d:02d}", f"2026-05-{d + 1:02d}", sumar_kw=40.0, horas=(0.0, 6.0))
        for d in (11, 12, 13, 14, 15, 18, 19, 20, 21, 22)
    ]
    df = local_sano(dias=70, luces={"cambios": cambios})
    h = uno(desviacion_sostenida(df, calendario=SIN_FERIADOS), "desviacion_sostenida", "Luces")
    assert h.evidencia["dias"] == 10


def test_el_fin_de_semana_tiene_su_propia_base():
    # sábado y domingo suben 70 %: el domingo (0,6 x 1,7 = 1,02 de un laborable) pasaría por normal si se lo
    # comparara con los laborables; contra los domingos es un exceso y el tramo tiene los dos días
    df = local_sano(dias=70, luces={"cambios": [Cambio("2026-05-23", "2026-05-25", factor=1.7)]})
    h = uno(desviacion_sostenida(df, calendario=SIN_FERIADOS), "desviacion_sostenida", "Luces")
    assert h.evidencia["dias"] == 2
    assert h.inicio == pd.Timestamp("2026-05-23")


def test_el_calendario_de_feriados_cambia_el_tipo_de_dia():
    # un feriado a mitad de semana se parece a un domingo: con el feriado declarado no es una desviación
    feriado = CalendarioPunta(feriados=("2026-05-13", "2026-05-14"))
    cambio = Cambio("2026-05-13", "2026-05-15", factor=0.6)  # el aire y las luces trabajan como un domingo
    df = local_sano(dias=70, aire={"cambios": [cambio]}, luces={"cambios": [cambio]})
    assert desviacion_sostenida(df, calendario=feriado) == []
    assert sorted(h.punto for h in desviacion_sostenida(df, calendario=SIN_FERIADOS)) == ["Aire", "Luces"]


def test_un_punto_que_cambia_de_regimen_varias_veces_se_detecta_por_la_desviacion_grave():
    # escalera: 15 días normales (100 kWh), 10 casi apagados (15), 10 a la mitad (45), 10 de más (160) y 15 normales.
    # Con tantos regímenes la escala robusta (MAD) se infla y ninguno pasa 3,5 desviaciones; pero un día con menos
    # de la mitad (o más de la mitad de más) de lo normal, repetido, es una desviación igual
    dias = pd.bdate_range("2026-05-04", periods=60)
    valores = [100.0] * 15 + [15.0] * 10 + [45.0] * 10 + [160.0] * 10 + [100.0] * 15
    energia = pd.DataFrame({"kwh": valores, "kwh_punta": 0.0}, index=dias)
    tramos, _ = tramos_sostenidos("Escalera", energia, SIN_FERIADOS, 3.5, 0.15, 2, 7)
    assert [(t.sentido, t.dias) for t in tramos] == [("bajo", 20), ("alto", 10)]
    assert tramos[0].inicio == dias[15]
    # con un umbral de z altísimo (10) ningún día pasa por z; los mismos tramos salen por la desviación grave
    sin_z, _ = tramos_sostenidos("Escalera", energia, SIN_FERIADOS, 10.0, 0.15, 2, 7)
    assert [(t.sentido, t.dias) for t in sin_z] == [("bajo", 20), ("alto", 10)]


def test_los_dias_algo_menos_desviados_pegados_a_un_tramo_claro_pertenecen_a_el():
    # dos días claros (+40 %), tres días de +16 % y otros dos claros: sin los de +16 % serían dos tramos de 2 días
    fuertes = [Cambio(f"2026-05-{d}", f"2026-05-{d + 1}", factor=1.4) for d in (18, 19, 23, 24)]
    suaves = [Cambio(f"2026-05-{d}", f"2026-05-{d + 1}", factor=1.16) for d in (20, 21, 22)]
    df = local_sano(dias=70, luces={"cambios": [*fuertes, *suaves]})
    h = uno(desviacion_sostenida(df, calendario=SIN_FERIADOS), "desviacion_sostenida", "Luces")
    assert h.evidencia["dias"] == 7


def test_dias_algo_desviados_solos_no_forman_un_tramo():
    suaves = [Cambio(f"2026-05-{d}", f"2026-05-{d + 1}", factor=1.16) for d in (20, 21, 22)]
    df = local_sano(dias=70, luces={"cambios": suaves})
    assert desviacion_sostenida(df, calendario=SIN_FERIADOS) == []
