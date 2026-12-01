"""Evalúa el modo sin mediciones (solo recibos) contra anomalías inyectadas de verdad conocida. No usa ningún modelo.

Mide lo que el código determinista de las herramientas encuentra, no lo que escribe el modelo: sirve para saber qué se
puede prometer. Escribe `docs/evaluacion/resultados_recibos.json` y una tabla en pantalla.

    python scripts/evaluar_recibos.py [--semillas 100]
"""

import argparse
import json
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

from agente_energia.recibos.hallazgos import (  # noqa: E402
    hallazgos_de_calidad,
    hallazgos_de_consumo,
    hallazgos_de_precio,
    hallazgos_de_reactiva,
)
from agente_energia.recibos.leido import ReciboLeido  # noqa: E402
from agente_energia.recibos.mensual import meses_facturados  # noqa: E402
from agente_energia.sintetico.recibos import ConfigRecibos, recibos_sinteticos  # noqa: E402

SALIDA = RAIZ / "docs" / "evaluacion" / "resultados_recibos.json"
EVENTOS_INYECTADOS = dict(mes_con_salto=3, mes_con_precio_alto=5, mes_con_error=6, reactiva_desde=2)
SALTOS_A_PROBAR = (1.20, 1.25, 1.35, 1.45, 1.60, 1.80)


def encontrados(recibos) -> set[tuple[str, str | None]]:
    meses, _ = meses_facturados(recibos)
    hallazgos = [
        *hallazgos_de_consumo(meses),
        *hallazgos_de_precio(meses),
        *hallazgos_de_reactiva(meses),
        *hallazgos_de_calidad([ReciboLeido.desde_recibo(r) for r in recibos]),
    ]
    return {(h.tipo, h.mes) for h in hallazgos}


def evaluar_deteccion(semillas: int) -> dict:
    aciertos = falsos = perdidos = 0
    por_tipo: dict[str, list[int]] = {}
    for moneda in ("PEN", "USD"):
        for semilla in range(semillas):
            recibos, verdad = recibos_sinteticos(
                ConfigRecibos(meses=8, semilla=semilla, moneda_energia=moneda, **EVENTOS_INYECTADOS)
            )
            reales, hallados = set(verdad.eventos), encontrados(recibos)
            aciertos += len(reales & hallados)
            falsos += len(hallados - reales)
            perdidos += len(reales - hallados)
            for tipo, _ in verdad.eventos:
                por_tipo.setdefault(tipo, [0, 0])
                por_tipo[tipo][1] += 1
                por_tipo[tipo][0] += any(h[0] == tipo for h in reales & hallados)
    total = aciertos + falsos
    return {
        "corridas": 2 * semillas,
        "eventos_inyectados": aciertos + perdidos,
        "encontrados": aciertos,
        "hallazgos_falsos": falsos,
        "precision": aciertos / total if total else None,
        "recall": aciertos / (aciertos + perdidos),
        "recall_por_tipo": {tipo: a / n for tipo, (a, n) in sorted(por_tipo.items())},
    }


def evaluar_limpios(semillas: int) -> dict:
    falsos = 0
    for moneda in ("PEN", "USD"):
        for semilla in range(semillas):
            recibos, _ = recibos_sinteticos(
                ConfigRecibos(meses=12, semilla=semilla, moneda_energia=moneda, con_reactiva=False)
            )
            falsos += len(encontrados(recibos))
    return {"corridas": 2 * semillas, "meses_por_corrida": 12, "hallazgos_falsos": falsos}


def evaluar_sensibilidad(semillas: int) -> list[dict]:
    filas = []
    for salto in SALTOS_A_PROBAR:
        detectados = 0
        for semilla in range(semillas):
            recibos, _ = recibos_sinteticos(
                ConfigRecibos(meses=6, semilla=semilla, mes_con_salto=3, salto_de_consumo=salto, con_reactiva=False)
            )
            detectados += ("consumo_mensual_atipico", "2026-04") in encontrados(recibos)
        filas.append({"aumento_pct": round(100 * (salto - 1)), "detectado_pct": round(100 * detectados / semillas, 1)})
    return filas


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--semillas", type=int, default=100)
    semillas = parser.parse_args().semillas
    resultado = {
        "metodo": "recibos sintéticos con verdad conocida; solo herramientas deterministas, sin modelo de lenguaje",
        "criterio_de_anomalia": "energía diaria más de 30 % sobre el mes anterior (el criterio de referencia del reto)",
        "deteccion_con_todo_inyectado": evaluar_deteccion(semillas),
        "recibos_normales": evaluar_limpios(semillas),
        "sensibilidad_al_tamano_del_salto": evaluar_sensibilidad(semillas),
    }
    SALIDA.write_text(json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8")
    d = resultado["deteccion_con_todo_inyectado"]
    print(
        f"Con 4 tipos de anomalía inyectados ({d['corridas']} corridas, {d['eventos_inyectados']} eventos): "
        f"precisión {100 * d['precision']:.1f} %, recall {100 * d['recall']:.1f} %, {d['hallazgos_falsos']} falsos."
    )
    n = resultado["recibos_normales"]
    print(
        f"Recibos normales ({n['corridas']} locales de {n['meses_por_corrida']} meses): "
        f"{n['hallazgos_falsos']} falsas alarmas."
    )
    print("Sensibilidad (aumento del consumo del mes -> % de veces que se detecta):")
    for fila in resultado["sensibilidad_al_tamano_del_salto"]:
        print(f"  +{fila['aumento_pct']} % -> {fila['detectado_pct']} %")
    print(f"Escrito en {SALIDA}")


if __name__ == "__main__":
    main()
