"""detectar_anomalias: junta los detectores, evita duplicar el mismo hecho, ordena por severidad y no marca lo sano."""

import pandas as pd
import pytest

from agente_energia.herramientas.anomalias import (
    analizar_anomalias,
    consumo_nocturno,
    detectar_anomalias,
    pico_hora_punta,
)
from agente_energia.herramientas.energia import CalendarioPunta
from agente_energia.modelos import Hallazgo
from tests.test_anomalias_utiles import Cambio, local_sano

SIN_FERIADOS = CalendarioPunta()
MIERCOLES = "2026-05-13"
ORDEN = {"alta": 0, "media": 1, "baja": 2}


def tipos(hallazgos, punto):
    return sorted(h.tipo for h in hallazgos if h.punto == punto)


def luz_de_madrugada(desde, hasta, kw=30.0):
    return Cambio(desde, hasta, sumar_kw=kw, horas=(0.0, 6.0))


# --- no duplicar el mismo hecho -------------------------------------------------------------------


def test_un_tramo_sostenido_absorbe_los_excesos_nocturnos_de_cada_noche():
    df = local_sano(dias=70, luces={"cambios": [luz_de_madrugada("2026-05-18", "2026-06-06")]})
    sueltos = [h for h in consumo_nocturno(df, calendario=SIN_FERIADOS) if h.punto == "Luces"]
    assert len(sueltos) == 1 and sueltos[0].evidencia["eventos"] >= 15  # noche a noche, unidas en un solo patrón
    assert tipos(detectar_anomalias(df, calendario=SIN_FERIADOS), "Luces") == ["desviacion_sostenida"]


def test_un_exceso_nocturno_dentro_de_la_hora_punta_no_se_cuenta_dos_veces():
    # de 22:00 a 23:00 el local ya cerró (nocturno) y todavía es hora punta: es un solo hecho
    cambio = Cambio(f"{MIERCOLES} 22:00", f"{MIERCOLES} 23:00", sumar_kw=90.0)
    df = local_sano(aire={"cambios": [cambio]})
    cerrado = (22.0, 8.0)  # explícito: el horario inferido no evalúa las horas de borde del cierre
    assert len(consumo_nocturno(df, horario_cerrado=cerrado, calendario=SIN_FERIADOS)) == 1
    assert len(pico_hora_punta(df, calendario=SIN_FERIADOS)) == 1
    conjunto = [h for h in detectar_anomalias(df, cerrado, SIN_FERIADOS) if h.punto == "Aire"]
    assert [h.tipo for h in conjunto] == ["consumo_nocturno"]
    assert conjunto[0].evidencia["kwh_en_punta"] == pytest.approx(conjunto[0].evidencia["exceso_kwh"])


def test_hechos_distintos_del_mismo_punto_se_conservan_todos():
    nocturno = Cambio(f"{MIERCOLES} 01:00", f"{MIERCOLES} 04:00", sumar_kw=90.0)
    pico = Cambio("2026-05-14 19:00", "2026-05-14 19:30", sumar_kw=70.0)
    df = local_sano(aire={"cambios": [nocturno, pico]})
    assert tipos(detectar_anomalias(df, calendario=SIN_FERIADOS), "Aire") == ["consumo_nocturno", "pico_hora_punta"]


def test_los_hallazgos_de_calidad_suprimen_excesos_del_mismo_punto_y_dia():
    # el kW de las luces estuvo mal medido ese día (lectura imposible): sus excesos no son consumo real
    inflado = Cambio(f"{MIERCOLES} 18:00", f"{MIERCOLES} 22:00", sumar_kw=60.0)
    df = local_sano(luces={"cambios": [inflado]})
    imposible = Hallazgo(
        tipo="lectura_imposible",
        punto="Luces",
        severidad="alta",
        explicacion="kW mayor que kVA",
        inicio=pd.Timestamp(MIERCOLES),
        fin=pd.Timestamp("2026-05-14"),
    )
    assert "pico_hora_punta" in tipos(detectar_anomalias(df, calendario=SIN_FERIADOS), "Luces")
    con_calidad = detectar_anomalias(df, calendario=SIN_FERIADOS, hallazgos_calidad=[imposible])
    assert tipos(con_calidad, "Luces") == []


def test_un_hallazgo_de_calidad_de_otro_punto_no_suprime_nada():
    inflado = Cambio(f"{MIERCOLES} 18:00", f"{MIERCOLES} 22:00", sumar_kw=60.0)
    df = local_sano(luces={"cambios": [inflado]})
    otro = Hallazgo(
        tipo="lectura_imposible",
        punto="Aire",
        severidad="alta",
        explicacion="x",
        inicio=pd.Timestamp(MIERCOLES),
        fin=pd.Timestamp("2026-05-14"),
    )
    assert "pico_hora_punta" in tipos(
        detectar_anomalias(df, calendario=SIN_FERIADOS, hallazgos_calidad=[otro]), "Luces"
    )


# --- orden y resultado ----------------------------------------------------------------------------


def test_ordena_por_severidad_y_luego_por_exceso_de_energia():
    grande = Cambio(f"{MIERCOLES} 01:00", f"{MIERCOLES} 04:00", sumar_kw=90.0)
    chico = Cambio("2026-05-22 02:00", "2026-05-22 03:00", sumar_kw=10.0)
    medio = Cambio("2026-05-15 01:00", "2026-05-15 04:00", sumar_kw=20.0)
    df = local_sano(aire={"cambios": [grande]}, luces={"cambios": [chico, medio]})
    hallazgos = detectar_anomalias(df, calendario=SIN_FERIADOS)
    severidades = [ORDEN[h.severidad] for h in hallazgos]
    assert severidades == sorted(severidades)
    assert hallazgos[0].punto == "Aire" and hallazgos[0].severidad == "alta"
    assert hallazgos[-1].severidad == "baja"
    mismas = [h.evidencia["exceso_kwh"] for h in hallazgos if h.severidad == hallazgos[1].severidad]
    assert mismas == sorted(mismas, reverse=True)


def test_el_resultado_informa_el_horario_cerrado_inferido():
    resultado = analizar_anomalias(local_sano(), calendario=SIN_FERIADOS)
    desde, hasta = resultado.horario_cerrado
    assert desde == pytest.approx(22.0, abs=1.0)
    assert hasta == pytest.approx(8.0, abs=1.0)


def test_detectar_anomalias_y_analizar_anomalias_dan_los_mismos_hallazgos():
    cambio = Cambio(f"{MIERCOLES} 01:00", f"{MIERCOLES} 04:00", sumar_kw=90.0)
    df = local_sano(aire={"cambios": [cambio]})
    assert detectar_anomalias(df, calendario=SIN_FERIADOS) == list(
        analizar_anomalias(df, calendario=SIN_FERIADOS).hallazgos
    )


def test_la_explicacion_esta_en_espanol_y_nombra_el_punto_y_las_cifras():
    cambio = Cambio(f"{MIERCOLES} 01:00", f"{MIERCOLES} 04:00", sumar_kw=90.0)
    h = detectar_anomalias(local_sano(aire={"cambios": [cambio]}), calendario=SIN_FERIADOS)[0]
    assert "Aire" in h.explicacion and "kW" in h.explicacion and "kWh" in h.explicacion
    assert "13/05/2026" in h.explicacion


# --- lo sano no se marca --------------------------------------------------------------------------


@pytest.mark.parametrize("semilla", range(10))
def test_un_local_sano_de_cuatro_semanas_no_da_falsos_positivos(semilla):
    assert detectar_anomalias(local_sano(semilla=semilla), calendario=SIN_FERIADOS) == []


@pytest.mark.parametrize("semilla", range(100, 104))
def test_un_local_sano_de_diez_semanas_no_da_falsos_positivos(semilla):
    # con 10 semanas también se evalúan sábados y domingos
    assert detectar_anomalias(local_sano(semilla=semilla, dias=70), calendario=SIN_FERIADOS) == []


# --- patrones que se repiten y horas de borde del cierre ------------------------------------------


def noche(dia, kw=40.0, h0=1, h1=4):
    return Cambio(f"2026-05-{dia:02d} {h0:02d}:00", f"2026-05-{dia:02d} {h1:02d}:00", sumar_kw=kw)


def test_el_mismo_exceso_nocturno_tres_noches_seguidas_es_un_solo_hallazgo():
    df = local_sano(aire={"cambios": [noche(12), noche(13), noche(14)]})
    h = [h for h in consumo_nocturno(df, calendario=SIN_FERIADOS) if h.punto == "Aire"]
    assert len(h) == 1
    assert h[0].evidencia["eventos"] == 3
    assert h[0].evidencia["exceso_kwh"] == pytest.approx(3 * 40 * 3, rel=0.1)
    assert h[0].evidencia["duracion_h"] == pytest.approx(9.0)
    assert h[0].inicio == pd.Timestamp("2026-05-12 01:00") and h[0].fin == pd.Timestamp("2026-05-14 04:00")
    assert "3 veces" in h[0].explicacion


def test_excesos_nocturnos_separados_por_muchos_dias_son_hallazgos_distintos():
    df = local_sano(aire={"cambios": [noche(6), noche(14)]})
    h = [h for h in consumo_nocturno(df, calendario=SIN_FERIADOS) if h.punto == "Aire"]
    assert [x.inicio for x in h] == [pd.Timestamp("2026-05-06 01:00"), pd.Timestamp("2026-05-14 01:00")]


def test_excesos_a_horas_distintas_en_dias_seguidos_no_se_unen():
    df = local_sano(aire={"cambios": [noche(12, h0=1, h1=3), noche(13, h0=4, h1=6)]})
    assert len([h for h in consumo_nocturno(df, calendario=SIN_FERIADOS) if h.punto == "Aire"]) == 2


def test_las_horas_de_borde_del_cierre_inferido_no_se_evaluan():
    # un equipo que arranca una hora antes de abrir (07:00) o apaga una hora tarde (22:00 a 23:00) no es nocturno
    tarde = Cambio(f"{MIERCOLES} 22:00", f"{MIERCOLES} 22:45", sumar_kw=90.0)
    temprano = Cambio("2026-05-14 07:00", "2026-05-14 08:00", sumar_kw=90.0)
    df = local_sano(aire={"cambios": [tarde, temprano]})
    assert consumo_nocturno(df, calendario=SIN_FERIADOS) == []
    # pasando el horario a mano, el usuario decide: ahí sí se evalúa todo el cierre
    manual = consumo_nocturno(df, horario_cerrado=(22.0, 8.0), calendario=SIN_FERIADOS)
    assert len([h for h in manual if h.punto == "Aire"]) == 2


def test_el_horario_cerrado_informado_es_el_del_local_aunque_no_se_evalue_el_borde():
    resultado = analizar_anomalias(local_sano(), calendario=SIN_FERIADOS)
    assert resultado.horario_cerrado == pytest.approx((22.0, 8.0), abs=1.0)
