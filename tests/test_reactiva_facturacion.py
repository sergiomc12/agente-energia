"""La factura cobra la reactiva sobre el total del local: valorar cada medidor por separado infla el ahorro.

El local de prueba tiene dos medidores principales. «Motores» tiene mucha reactiva y poca activa; «Tienda», mucha
activa y ninguna reactiva, así que sobre la suma el exceso es mucho menor que el de «Motores» solo.
"""

import numpy as np
import pandas as pd
import pytest

from agente_energia.agente.catalogo import crear_registro
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.datos.carga import ReporteCarga
from agente_energia.herramientas.ahorro import Tarifa

SUMA = "Suma de medidores principales"
TARIFA = Tarifa(precio_kwh_punta=0.5, precio_kwh_fuera_punta=0.3, precio_kw_hp_mes=30.0, precio_kvarh=0.05)
# (kW, kvar) constantes
CARGAS = {"Motores": (100.0, 100.0), "Chiller": (60.0, 60.0), "Tienda": (150.0, 0.0), "Luces": (150.0, 0.0)}
JERARQUIA = {"Motores": ("Chiller",), "Tienda": ("Luces",)}


def local(**opciones) -> ContextoLocal:
    indice = pd.date_range("2026-04-01", "2026-06-30 23:00", freq="h")
    bloques = []
    for punto, (kw, kvar) in CARGAS.items():
        horas = np.arange(len(indice), dtype=float)
        bloques.append(
            pd.DataFrame(
                {
                    "ts": indice,
                    "punto": punto,
                    "tablero": "T",
                    "dispositivo": "medidor",
                    "kw": kw,
                    "kvar": kvar,
                    "kwh_adelante": 1000.0 + horas * kw,
                    "kvarh_adelante": 1000.0 + horas * kvar,
                    "kvarh_atras": 1000.0,
                }
            )
        )
    df = pd.concat(bloques, ignore_index=True).sort_values(["punto", "ts"]).reset_index(drop=True)
    df = df.assign(**dict.fromkeys(("v_rs", "v_st", "v_rt", "i_r", "i_s", "i_t"), np.nan))
    reporte = ReporteCarga(len(df), len(df), 0, 0, 0, indice[0], indice[-1], tuple(sorted(CARGAS)), 60.0)
    opciones.setdefault("jerarquia", JERARQUIA)
    return ContextoLocal(df, reporte, nombre="prueba", tarifa=TARIFA, **opciones)


def correr(contexto, nombre):
    resultado = crear_registro(contexto).ejecutar(nombre, {})
    assert resultado.ok, resultado.error
    return resultado.contenido


def de_reactiva(contexto) -> list[dict]:
    return [a for a in correr(contexto, "priorizar_acciones")["acciones"] if a["tipo"] == "exceso_reactiva"]


def test_sin_punto_de_facturacion_la_reactiva_se_valora_sobre_la_suma_de_los_principales():
    acciones = de_reactiva(local())
    assert [a["punto"] for a in acciones] == [SUMA], "ni cada principal ni los submedidores por separado"
    # inductiva 100 kW·h/h contra el 30 % de la activa de los DOS principales (250): exceso 25 kvarh por hora
    assert acciones[0]["ahorro_soles_mes"]["sin_igv"] == pytest.approx(25 * 24 * 30.3 * 0.05, rel=0.03)
    assert "Motores" in acciones[0]["supuestos"][0] and "Tienda" in acciones[0]["supuestos"][0]
    assert "Motores" in acciones[0]["que_hacer"], "dice de dónde viene la reactiva"


def test_el_analisis_de_reactiva_dice_sobre_que_se_evaluo():
    r = correr(local(), "analizar_reactiva")
    assert "Motores" in str(r["evaluado_sobre"]) and "Tienda" in str(r["evaluado_sobre"])
    assert [h["punto"] for h in r["hallazgos"] if h["tipo"] == "exceso_reactiva"] == [SUMA]


def test_con_punto_de_facturacion_configurado_manda_ese():
    assert [a["punto"] for a in de_reactiva(local(punto_facturacion="Motores"))] == ["Motores"]


def test_sin_jerarquia_no_se_suman_medidores_que_podrian_contenerse():
    puntos = {a["punto"] for a in de_reactiva(local(jerarquia={}))}
    assert SUMA not in puntos and puntos == {"Motores", "Chiller"}
