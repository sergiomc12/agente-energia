"""Casos límite de la conciliación y de la ganancia padre-hijos, sacados de la revisión independiente de F13."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.conciliacion import (
    ModeloConciliacion,
    _avisos_del_ajuste_libre,
    _ganancia_diaria,
    conciliar,
    estimar_ganancia_padre,
)
from tests.test_conciliacion import datos_padre_hijos

MESES = pd.period_range("2026-04", periods=6, freq="M")


@pytest.fixture
def cuatro():
    rng = np.random.default_rng(11)
    base = {"A": 90_000, "B": 65_000, "C": 40_000, "D": 25_000}
    return pd.DataFrame({k: v + rng.normal(0, 0.07 * v, 6) for k, v in base.items()}, index=MESES)


@pytest.fixture
def dos():
    rng = np.random.default_rng(3)
    return pd.DataFrame({"A": 90_000 + rng.normal(0, 6_000, 6), "B": 65_000 + rng.normal(0, 5_000, 6)}, index=MESES)


# --- un solo medidor desviado entre varios ------------------------------------------------------------------------


def test_un_solo_medidor_desviado_entre_cuatro_se_aisla(cuatro):
    referencia = (cuatro["A"] + cuatro["B"] + 2 * cuatro["C"] + cuatro["D"]) * 1.02
    resultado = conciliar(cuatro, referencia, factor_perdidas=1.02)
    assert resultado.estado == "con_factor"
    assert resultado.elegido.factores == pytest.approx({"A": 1.0, "B": 1.0, "C": 2.0, "D": 1.0}, rel=0.02)


def test_un_factor_por_medidor_necesita_meses_de_sobra(cuatro):
    # con cuatro medidores y seis meses un ajuste libre se sobreajusta: solo se ofrece con al menos k + 2 meses
    referencia = (cuatro["A"] + 2 * cuatro["B"] + 0.8 * cuatro["C"] + cuatro["D"]) * 1.02
    corto = conciliar(cuatro.head(5), referencia.head(5), factor_perdidas=1.02)
    assert "factor por medidor" not in {m.nombre for m in corto.alternativas}
    largo = conciliar(cuatro, referencia, factor_perdidas=1.02)  # 6 meses = k + 2: ya se ofrece
    assert "factor por medidor" in {m.nombre for m in largo.alternativas}


def test_si_varias_explicaciones_ajustan_igual_se_avisa_que_no_se_sabe_cual_medidor(dos):
    colineal = dos.assign(B=dos["A"] * 0.7)
    resultado = conciliar(colineal, (colineal["A"] + 2 * colineal["B"]) * 1.02, factor_perdidas=1.02)
    assert any("varias explicaciones" in aviso for aviso in resultado.advertencias)


def test_un_factor_estimado_advierte_que_su_incertidumbre_real_supera_el_error_de_validacion(dos):
    # con datos reales la energía y la demanda pidieron factores distintos entre sí: el error mensual no mide eso
    resultado = conciliar(dos, (dos["A"] + 2 * dos["B"]) * 1.02, factor_perdidas=1.02)
    assert resultado.estado == "con_factor"
    assert any("otra magnitud" in aviso and "incertidumbre" in aviso for aviso in resultado.advertencias)


def test_un_local_consistente_no_recibe_el_aviso_de_contrastar_el_factor(dos):
    resultado = conciliar(dos, (dos["A"] + dos["B"]) * 1.02, factor_perdidas=1.02)
    assert resultado.estado == "consistente"
    assert not any("otra magnitud" in aviso for aviso in resultado.advertencias)


# --- factor de pérdidas ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("invalido", [1.5, 0.0, -1.0, float("nan")])
def test_un_factor_de_perdidas_absurdo_se_rechaza(dos, invalido):
    with pytest.raises(ErrorDatos) as error:
        conciliar(dos, dos["A"] + dos["B"], factor_perdidas=invalido)
    assert "factor_perdidas" in str(error.value) and "FIX" in str(error.value)


# --- meses usados, descartados y residuos -------------------------------------------------------------------------


def test_los_meses_con_datos_faltantes_se_informan(dos):
    con_hueco = dos.copy()
    con_hueco.iloc[2, 0] = np.nan
    resultado = conciliar(con_hueco, (dos["A"] + dos["B"]) * 1.02, factor_perdidas=1.02)
    assert str(MESES[2]) in resultado.meses_descartados
    assert len(resultado.meses_usados) == 5
    assert any(str(MESES[2]) in aviso for aviso in resultado.advertencias)


def test_un_mes_atipico_genera_aviso_aunque_el_conjunto_cuadre(dos):
    referencia = (dos["A"] + dos["B"]) * 1.02
    referencia.iloc[4] *= 1.12
    resultado = conciliar(dos, referencia, factor_perdidas=1.02)
    assert any("atípico" in aviso and str(MESES[4]) in aviso for aviso in resultado.advertencias)
    assert resultado.residuos_pct[str(MESES[4])] < -7.5  # el modelo queda por debajo de la factura inflada


def test_una_factura_desfasada_un_mes_se_senala(dos):
    desfasada = ((dos["A"] + dos["B"]) * 1.02).set_axis(MESES + 1)
    resultado = conciliar(dos, desfasada, factor_perdidas=1.02)
    assert any("desfase" in aviso for aviso in resultado.advertencias)


def test_una_factura_alineada_no_genera_aviso_de_desfase(dos):
    resultado = conciliar(dos, (dos["A"] + dos["B"]) * 1.02, factor_perdidas=1.02)
    assert not any("desfase" in aviso for aviso in resultado.advertencias)


# --- ganancia del padre con evidencia débil o datos degenerados -----------------------------------------------------


def datos_ruidosos(dias, ruido_diario, ganancia=0.8, semilla=2):
    """Padre con muy poca relación con los hijos: la ganancia estimada tiene un intervalo muy ancho."""
    rng = np.random.default_rng(semilla)
    bloques = []
    for d in range(dias):
        ts = pd.date_range(pd.Timestamp("2026-04-01") + pd.Timedelta(days=d, hours=11), periods=540, freq="min")
        nivel = rng.uniform(50, 90)
        for nombre, kw in (
            ("PADRE", ganancia * nivel + rng.normal(0, ruido_diario)),
            ("H1", nivel / 2),
            ("H2", nivel / 2),
        ):
            bloques.append(pd.DataFrame({"ts": ts, "punto": nombre, "kw": kw + rng.normal(0, 0.3, 540)}))
    return pd.concat(bloques, ignore_index=True)


def test_con_evidencia_debil_la_ganancia_no_se_da_por_consistente():
    # 22 días y mucho ruido: el intervalo incluye a la vez 1 y valores muy bajos; no se afirma ni una cosa ni otra
    resultado = estimar_ganancia_padre(datos_ruidosos(22, ruido_diario=14), "PADRE", ["H1", "H2"])
    assert resultado.interpretacion == "no_determinable" and resultado.motivo


def test_un_padre_clavado_en_cero_no_rompe():
    df = datos_padre_hijos(0.5, dias=30)
    df.loc[df["punto"] == "PADRE", "kw"] = 0.0
    resultado = estimar_ganancia_padre(df, "PADRE", ["H1", "H2"])
    assert resultado.interpretacion == "no_determinable"


def test_unos_hijos_constantes_no_rompen():
    df = datos_padre_hijos(0.5, dias=30)
    df.loc[df["punto"].isin(["H1", "H2"]), "kw"] = 50.0
    resultado = estimar_ganancia_padre(df, "PADRE", ["H1", "H2"])
    assert resultado.interpretacion == "no_determinable"


def test_un_padre_sin_ninguna_lectura_valida_no_rompe():
    df = datos_padre_hijos(0.5, dias=30)
    df.loc[df["punto"] == "PADRE", "kw"] = np.nan
    assert estimar_ganancia_padre(df, "PADRE", ["H1", "H2"]).interpretacion == "no_determinable"


def test_una_columna_inexistente_da_error_accionable():
    with pytest.raises(ErrorDatos) as error:
        estimar_ganancia_padre(datos_padre_hijos(0.5), "PADRE", ["H1", "H2"], columna="kw_inexistente")
    assert "kw_inexistente" in str(error.value) and "FIX" in str(error.value)


@pytest.mark.parametrize("paso_min", [5, 15])
def test_un_padre_con_cadencia_larga_tambien_se_evalua(paso_min):
    # 36 filas por día a 15 min: un mínimo fijo de 60 filas lo habría descartado todo
    resultado = estimar_ganancia_padre(datos_padre_hijos(0.5, dias=40, paso_min=paso_min), "PADRE", ["H1", "H2"])
    assert resultado.interpretacion == "padre_subestima"
    assert resultado.ganancia == pytest.approx(0.5, abs=0.1)


def test_los_minutos_perdidos_al_azar_en_cada_medidor_no_eliminan_los_dias():
    # 12 % de lecturas ausentes en cada punto, sin coincidir entre medidores: descartar toda fila con algún
    # medidor ausente dejaba ~68 % de las filas y, con un 80 % exigido, ningún día válido
    rng = np.random.default_rng(21)
    df = datos_padre_hijos(0.5, dias=40)
    df = df[rng.random(len(df)) > 0.12]
    resultado = estimar_ganancia_padre(df, "PADRE", ["H1", "H2"])
    assert resultado.n_dias == 40
    assert resultado.interpretacion == "padre_subestima"


def test_un_hijo_con_otra_cadencia_no_descarta_los_dias():
    df = datos_padre_hijos(0.5, dias=40)
    cada_cinco = df["punto"].eq("H2") & (df["ts"].dt.minute % 5 != 0)  # H2 mide cada 5 min, los demás cada minuto
    resultado = estimar_ganancia_padre(df[~cada_cinco], "PADRE", ["H1", "H2"])
    assert resultado.n_dias == 40


def modelo(nombre, factores, error):
    return ModeloConciliacion(nombre, factores, error, 0.0, error)


def test_si_el_ajuste_libre_ajusta_mejor_pero_con_un_factor_implausible_se_avisa():
    libre = modelo("factor por medidor", {"A": 1.0, "B": 0.02}, 0.4)
    simple = modelo("factor común", {"A": 1.2, "B": 1.2}, 1.3)
    avisos = _avisos_del_ajuste_libre(libre, simple)
    assert len(avisos) == 1 and "B" in avisos[0] and "ya está dentro" in avisos[0]


def test_si_el_ajuste_libre_no_ajusta_mejor_no_se_avisa():
    libre = modelo("factor por medidor", {"A": 1.0, "B": 0.02}, 1.6)
    simple = modelo("factor común", {"A": 1.2, "B": 1.2}, 1.3)
    assert _avisos_del_ajuste_libre(libre, simple) == []


def test_si_el_ajuste_libre_es_el_elegido_no_se_repite_el_aviso():
    libre = modelo("factor por medidor", {"A": 1.0, "B": 0.02}, 0.4)
    assert _avisos_del_ajuste_libre(libre, libre) == [] and _avisos_del_ajuste_libre(None, libre) == []


def test_el_factor_del_padre_solo_se_da_cuando_marca_de_menos():
    mayor = estimar_ganancia_padre(datos_padre_hijos(1.6), "PADRE", ["H1", "H2"])
    menor = estimar_ganancia_padre(datos_padre_hijos(0.5), "PADRE", ["H1", "H2"])
    assert np.isnan(mayor.factor_padre)
    assert menor.factor_padre == pytest.approx(2.0, rel=0.2)


# --- medidor sin energía, hijos inválidos, pocos días (2.ª revisión) -----------------------------------------------


def test_un_medidor_con_cero_energia_en_todos_los_meses_no_rompe_el_ajuste():
    # un contador congelado da 0 kWh cada mes; con meses de sobra el ajuste libre hacía 0/0 en la condición
    meses = pd.period_range("2026-04", periods=8, freq="M")
    rng = np.random.default_rng(4)
    a = 90_000 + rng.normal(0, 6_000, 8)
    b = 65_000 + rng.normal(0, 5_000, 8)
    entradas = pd.DataFrame({"A": a, "B": b, "C": np.zeros(8)}, index=meses)
    resultado = conciliar(entradas, pd.Series((a + b) * 1.02, index=meses), factor_perdidas=1.02)
    assert any("C" in aviso and "sin energía" in aviso for aviso in resultado.advertencias)


@pytest.mark.parametrize("hijos", [["H1", "H1", "H2"], ["PADRE", "H1", "H2"], []])
def test_una_lista_de_hijos_invalida_da_error_accionable(hijos):
    # un hijo repetido contaba doble y daba una ganancia de 0,11 sin avisar; el padre entre sus hijos reventaba
    with pytest.raises(ErrorDatos) as error:
        estimar_ganancia_padre(datos_padre_hijos(0.5, dias=30), "PADRE", hijos)
    assert "FIX" in str(error.value)


def test_con_dos_dias_la_ganancia_no_divide_por_cero():
    resultado = estimar_ganancia_padre(datos_padre_hijos(0.5, dias=2), "PADRE", ["H1", "H2"], min_dias=2)
    assert resultado.interpretacion == "no_determinable" and resultado.motivo


def serie_ar1(n, rho, rng):
    ruido = rng.normal(0, 1, n)
    serie = np.zeros(n)
    for t in range(1, n):
        serie[t] = rho * serie[t - 1] + ruido[t]
    return serie


def medias_diarias_autocorrelacionadas(ganancia, n, rho, rng):
    """Medias diarias de hijos y carga sin medir persistentes (clima, semanas): el caso que rompe el error OLS."""
    hijos = 60 + 10 * serie_ar1(n, rho, rng)
    sin_medir = 20 + 5 * serie_ar1(n, rho, rng)
    return hijos, ganancia * (hijos + sin_medir) + rng.normal(0, 0.5, n)


def test_con_dias_autocorrelacionados_un_padre_bien_calibrado_casi_nunca_sale_descalibrado():
    rng = np.random.default_rng(7)
    falsos = 0
    for _ in range(200):
        x, y = medias_diarias_autocorrelacionadas(1.0, 60, 0.8, rng)
        falsos += _ganancia_diaria(x, y).interpretacion in ("padre_subestima", "padre_mayor_que_hijos")
    assert falsos / 200 <= 0.07  # con el error estándar ordinario salía en ~13 % de las corridas


def test_con_dias_autocorrelacionados_un_padre_que_marca_la_mitad_se_sigue_detectando():
    rng = np.random.default_rng(8)
    detectados = 0
    for _ in range(100):
        x, y = medias_diarias_autocorrelacionadas(0.5, 120, 0.8, rng)
        detectados += _ganancia_diaria(x, y).interpretacion == "padre_subestima"
    assert detectados >= 90


def test_si_los_dias_equivalen_a_muy_pocos_independientes_no_se_afirma_nada():
    rng = np.random.default_rng(9)
    x, y = medias_diarias_autocorrelacionadas(1.0, 40, 0.97, rng)
    resultado = _ganancia_diaria(x, y)
    assert resultado.interpretacion == "no_determinable" and "independientes" in resultado.motivo
