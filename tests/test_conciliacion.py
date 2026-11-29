"""Conciliación contra la factura y ganancia de un medidor padre frente a sus hijos (F13)."""

import numpy as np
import pandas as pd
import pytest

from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.conciliacion import conciliar, estimar_ganancia_padre

MESES = pd.period_range("2026-04", periods=6, freq="M")


@pytest.fixture
def entradas():
    rng = np.random.default_rng(3)
    return pd.DataFrame({"A": 90_000 + rng.normal(0, 6_000, 6), "B": 65_000 + rng.normal(0, 5_000, 6)}, index=MESES)


def factura(serie, perdidas=1.02):
    return serie * perdidas


def test_un_local_cuyos_medidores_cuadran_es_consistente(entradas):
    resultado = conciliar(entradas, factura(entradas["A"] + entradas["B"]), factor_perdidas=1.02)
    assert resultado.estado == "consistente"
    assert resultado.elegido.factores == {"A": 1.0, "B": 1.0}


def test_recupera_un_medidor_que_marca_la_mitad(entradas):
    resultado = conciliar(entradas, factura(entradas["A"] + 2 * entradas["B"]), factor_perdidas=1.02)
    assert resultado.estado == "con_factor"
    assert resultado.elegido.factores["A"] == pytest.approx(1.0, rel=0.02)
    assert resultado.elegido.factores["B"] == pytest.approx(2.0, rel=0.02)
    assert resultado.elegido.error_validacion_pct < 1.0


def test_un_factor_comun_a_todos_los_medidores_se_prefiere_al_individual(entradas):
    resultado = conciliar(entradas, factura(1.5 * (entradas["A"] + entradas["B"])), factor_perdidas=1.02)
    assert resultado.estado == "con_factor"
    assert resultado.elegido.nombre == "factor común"
    assert resultado.elegido.factores["A"] == pytest.approx(1.5, rel=0.02)


def test_con_un_solo_medidor_estima_su_factor(entradas):
    resultado = conciliar(entradas[["A"]], factura(2 * entradas["A"]), factor_perdidas=1.02)
    assert resultado.estado == "con_factor" and resultado.elegido.factores["A"] == pytest.approx(2.0, rel=0.02)


def test_una_factura_sin_relacion_con_los_medidores_no_es_determinable(entradas):
    rng = np.random.default_rng(99)
    ruido = pd.Series(rng.uniform(100_000, 300_000, 6), index=MESES)
    assert conciliar(entradas, ruido).estado == "no_determinable"


def test_con_menos_de_tres_meses_no_es_determinable(entradas):
    resultado = conciliar(entradas.head(2), factura(entradas["A"] + entradas["B"]).head(2))
    assert resultado.estado == "no_determinable"
    assert any("meses" in aviso for aviso in resultado.advertencias)


def test_se_alinean_los_meses_comunes(entradas):
    referencia = factura(entradas["A"] + entradas["B"], perdidas=1.0)
    extra = pd.Series([1.0], index=pd.period_range("2026-12", periods=1, freq="M"))
    assert conciliar(entradas, pd.concat([referencia, extra]), factor_perdidas=1.0).estado == "consistente"


def test_la_causa_probable_cita_la_relacion_de_transformadores_de_corriente(entradas):
    objetivo = 1250 / 630
    resultado = conciliar(
        entradas,
        factura(entradas["A"] + objetivo * entradas["B"]),
        factor_perdidas=1.02,
        relaciones_tc=(1250, 630, 2000),
    )
    assert any("1250/630" in causa for causa in resultado.causas_probables)


def test_sin_relaciones_conocidas_ofrece_causas_genericas(entradas):
    resultado = conciliar(entradas, factura(entradas["A"] + 2 * entradas["B"]), factor_perdidas=1.02)
    assert resultado.causas_probables and all(isinstance(c, str) for c in resultado.causas_probables)


def test_medidores_proporcionales_no_permiten_factores_individuales(entradas):
    colineal = entradas.assign(B=entradas["A"] * 0.7)
    resultado = conciliar(colineal, factura(colineal["A"] + 2 * colineal["B"]), factor_perdidas=1.02)
    assert any("colineal" in aviso for aviso in resultado.advertencias)
    assert resultado.elegido.nombre != "factor por medidor"


def test_las_alternativas_incluyen_todos_los_modelos_con_su_error(entradas):
    resultado = conciliar(entradas, factura(entradas["A"] + 2 * entradas["B"]), factor_perdidas=1.02)
    nombres = {m.nombre for m in resultado.alternativas}
    assert {"sin factores", "factor común", "factor por medidor"} <= nombres


def test_no_modifica_las_entradas(entradas):
    referencia = factura(entradas["A"] + entradas["B"])
    copia_e, copia_r = entradas.copy(deep=True), referencia.copy(deep=True)
    conciliar(entradas, referencia)
    pd.testing.assert_frame_equal(entradas, copia_e)
    pd.testing.assert_series_equal(referencia, copia_r)


def test_rechaza_una_factura_con_valores_no_positivos(entradas):
    with pytest.raises(ErrorDatos) as error:
        conciliar(entradas, pd.Series(0.0, index=MESES))
    assert "FIX" in str(error.value)


def datos_padre_hijos(ganancia, dias=40, semilla=5, paso_min=1):
    """Padre = ganancia x (hijos medidos + carga sin medir), de 11 a 19 h, con nivel distinto cada día."""
    rng = np.random.default_rng(semilla)
    n = 540 // paso_min
    bloques = []
    for d in range(dias):
        ts = pd.date_range(
            pd.Timestamp("2026-04-01") + pd.Timedelta(days=d, hours=11), periods=n, freq=f"{paso_min}min"
        )
        h1 = rng.uniform(50, 90) + rng.normal(0, 1, n)
        h2 = rng.uniform(20, 60) + rng.normal(0, 1, n)
        sin_medir = rng.uniform(10, 30) + rng.normal(0, 1, n)
        padre = ganancia * (h1 + h2 + sin_medir) + rng.normal(0, 0.5, n)
        for nombre, kw in (("PADRE", padre), ("H1", h1), ("H2", h2)):
            bloques.append(pd.DataFrame({"ts": ts, "punto": nombre, "kw": kw}))
    return pd.concat(bloques, ignore_index=True)


def test_un_padre_que_marca_la_mitad_se_detecta():
    resultado = estimar_ganancia_padre(datos_padre_hijos(0.5), "PADRE", ["H1", "H2"])
    assert resultado.ganancia == pytest.approx(0.5, abs=0.08)
    assert resultado.factor_padre == pytest.approx(2.0, rel=0.2)
    assert resultado.interpretacion == "padre_subestima"


def test_un_padre_bien_calibrado_es_consistente():
    # «consistente» exige que todo el intervalo de confianza quede dentro de 1 +/- 0,10: hace falta evidencia
    resultado = estimar_ganancia_padre(datos_padre_hijos(1.0, dias=90), "PADRE", ["H1", "H2"])
    assert resultado.ganancia == pytest.approx(1.0, abs=0.1)
    assert resultado.interpretacion == "consistente"


def test_un_padre_que_marca_de_mas_que_sus_hijos_se_detecta():
    resultado = estimar_ganancia_padre(datos_padre_hijos(1.6), "PADRE", ["H1", "H2"])
    assert resultado.interpretacion == "padre_mayor_que_hijos"


def test_con_pocos_dias_no_es_determinable():
    resultado = estimar_ganancia_padre(datos_padre_hijos(0.5, dias=8), "PADRE", ["H1", "H2"])
    assert resultado.interpretacion == "no_determinable"


def test_un_punto_inexistente_da_error_accionable():
    with pytest.raises(ErrorDatos) as error:
        estimar_ganancia_padre(datos_padre_hijos(0.5), "PADRE", ["H1", "NO_EXISTE"])
    assert "NO_EXISTE" in str(error.value) and "FIX" in str(error.value)


def test_un_factor_implausible_avisa_que_la_carga_podria_estar_contada_dos_veces(entradas):
    # B cuelga de A: la factura solo ve A, así que el ajuste le da a B un factor cercano a cero
    resultado = conciliar(entradas, factura(entradas["A"]), factor_perdidas=1.02)
    assert any("ya está dentro" in aviso and "B" in aviso for aviso in resultado.advertencias)


def test_un_factor_razonable_no_genera_aviso_de_implausibilidad(entradas):
    resultado = conciliar(entradas, factura(entradas["A"] + 2 * entradas["B"]), factor_perdidas=1.02)
    assert not any("implausible" in aviso for aviso in resultado.advertencias)
