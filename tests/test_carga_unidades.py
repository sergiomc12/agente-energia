"""El cargador resuelve las unidades con los datos y deja constancia; los nombres de aparato son un respaldo."""

import numpy as np
import pytest

from agente_energia.datos.carga import normalizar
from agente_energia.datos.esquema import DispositivoDesconocido
from tests.conftest import DISP_4000A, fila

TENSION = 390.0


def filas_aparato(dispositivo, p_a_kw, q_a_kvar, contador_a_kwh=1.0, n=400, paso_min=1, punto="A"):
    """Filas crudas coherentes con unos factores de conversión dados."""
    filas, acumulado = [], 1000.0 / contador_a_kwh  # el contador crudo está en las unidades del aparato
    for i in range(n):
        p_kw = 60.0 + (i % 50)
        q_kvar = 0.5 * p_kw
        corriente = np.hypot(p_kw, q_kvar) * 1000 / (np.sqrt(3) * TENSION)
        acumulado += p_kw * paso_min / 60 / contador_a_kwh
        minutos = i * paso_min
        filas.append(
            fila(
                "2026-04-01",
                f"{minutos // 60 % 24:02d}:{minutos % 60:02d}",
                punto,
                dispositivo,
                p=p_kw / p_a_kw,
                q=q_kvar / q_a_kvar,
                kwh=acumulado,
                **{
                    "Voltaje entre RS": TENSION,
                    "Voltaje entre ST": TENSION,
                    "Voltaje entre RT": TENSION,
                    "Corriente de la fase R": corriente,
                    "Corriente de la fase S": corriente,
                    "Corriente de la fase T": corriente,
                },
            )
        )
    return filas


def test_un_aparato_desconocido_se_resuelve_con_los_datos(crudo):
    salida, reporte = normalizar(crudo(filas_aparato("Medidor ACME 9000", 1000.0, 1.0)))
    assert reporte.unidades["Medidor ACME 9000"].p_a_kw == 1000.0
    assert salida.kw.iloc[0] == pytest.approx(60.0)
    assert salida.kvar.iloc[0] == pytest.approx(30.0)


def test_cuando_el_nombre_dice_una_cosa_y_los_datos_otra_manda_la_fisica_y_se_avisa(crudo):
    # el nombre «4000A» sugiere MW, pero los datos están en kW
    salida, reporte = normalizar(crudo(filas_aparato(DISP_4000A, 1.0, 0.001)))
    assert reporte.unidades[DISP_4000A].p_a_kw == 1.0
    assert salida.kw.iloc[0] == pytest.approx(60.0)
    assert any("difiere" in aviso and "4000A" in aviso for aviso in reporte.advertencias)


def test_un_nombre_conocido_con_pocos_datos_usa_la_regla_y_avisa(crudo):
    _, reporte = normalizar(crudo(filas_aparato(DISP_4000A, 1000.0, 1.0, n=5)))
    assert reporte.unidades[DISP_4000A].p_a_kw == 1000.0
    assert reporte.unidades[DISP_4000A].confianza == "baja"
    assert any("no se pudieron verificar" in aviso for aviso in reporte.advertencias)


def test_un_aparato_desconocido_sin_datos_suficientes_falla_con_mensaje_accionable(crudo):
    with pytest.raises(DispositivoDesconocido) as error:
        normalizar(crudo(filas_aparato("Medidor ACME 9000", 1000.0, 1.0, n=5)))
    assert "FIX" in str(error.value) and "Medidor ACME 9000" in str(error.value)


def test_un_contador_en_wh_se_lleva_a_kwh(crudo):
    esperado, _ = normalizar(crudo(filas_aparato("Medidor ACME 9000", 1.0, 0.001, contador_a_kwh=1.0)))
    en_wh, reporte = normalizar(crudo(filas_aparato("Medidor ACME 9000", 1.0, 0.001, contador_a_kwh=0.001)))
    assert reporte.unidades["Medidor ACME 9000"].contador_a_kwh == 0.001
    assert en_wh.kwh_adelante.to_numpy() == pytest.approx(esperado.kwh_adelante.to_numpy())


def test_cada_aparato_recibe_sus_propios_factores(crudo):
    filas = filas_aparato("Aparato en MW", 1000.0, 1.0, punto="A") + filas_aparato(
        "Aparato en kW", 1.0, 0.001, punto="B"
    )
    salida, reporte = normalizar(crudo(filas))
    assert reporte.unidades["Aparato en MW"].p_a_kw == 1000.0 and reporte.unidades["Aparato en kW"].p_a_kw == 1.0
    assert salida.groupby("punto").kw.first().to_dict() == pytest.approx({"A": 60.0, "B": 60.0})


def test_el_reporte_incluye_la_cadencia(crudo):
    _, un_minuto = normalizar(crudo(filas_aparato("Medidor ACME 9000", 1000.0, 1.0)))
    _, cinco_minutos = normalizar(crudo(filas_aparato("Medidor ACME 9000", 1000.0, 1.0, paso_min=5)))
    assert un_minuto.cadencia_min == 1.0 and cinco_minutos.cadencia_min == 5.0
