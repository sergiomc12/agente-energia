"""Corre la evaluación: `python -m agente_energia.evaluacion [--sedes 3 --semillas 1 2 --repeticiones 2]`.

Compara la línea base estadística, el LLM solo y el agente con herramientas sobre locales sintéticos con anomalías de
verdad conocida. El modelo se define con AGENTE_LLM_URL, AGENTE_LLM_MODELO y AGENTE_LLM_API_KEY (por defecto, el
modelo local). Guarda `resultados.json` y `tabla.md` en la carpeta de salida (por defecto, `salidas/evaluacion`).
"""

import argparse
import sys
from pathlib import Path

from agente_energia.agente.cliente import ClienteOpenAI
from agente_energia.errores import ErrorDatos
from agente_energia.evaluacion.arnes import (
    evaluar,
    generar_casos,
    guardar_json,
    sistema_agente,
    sistema_linea_base,
    sistema_llm_solo,
    tabla_markdown,
)

TIMEOUT_DEL_MODELO_S = 1200
# El modelo local escribe su razonamiento dentro de la respuesta y deja la lista JSON al final. Medido el 29-nov-2026:
# con 1 500 tokens se cortaron 10 de 48 respuestas del modelo solo; con 3 000, 4 de 12 (dos locales, con sus dos
# repeticiones); con 8 000 ninguna (el modelo solo llegó a ~7 000 tokens de salida entre sus pedidos de un local).
MAX_TOKENS_DE_RESPUESTA = 8000


def _argumentos(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m agente_energia.evaluacion", description=__doc__)
    parser.add_argument("--sedes", type=int, default=3, help="locales sintéticos por semilla")
    parser.add_argument("--semillas", type=int, nargs="+", default=[1, 2])
    parser.add_argument("--dias", type=int, default=14)
    parser.add_argument("--repeticiones", type=int, default=2, help="veces que corre cada sistema con modelo")
    parser.add_argument(
        "--repeticiones-modelo-solo",
        type=int,
        default=None,
        help="veces que corre el modelo solo (por defecto, las de --repeticiones; 0 lo omite: es el sistema más lento)",
    )
    parser.add_argument("--solo-linea-base", action="store_true", help="sin modelo de lenguaje")
    parser.add_argument("--sin-revisor", action="store_true", help="el agente sin revisor independiente")
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=MAX_TOKENS_DE_RESPUESTA,
        help="tope de tokens por respuesta del modelo, igual para el modelo solo, el agente y el revisor",
    )
    parser.add_argument("--salida", default="salidas/evaluacion")
    return parser.parse_args(argv)


def repeticiones_modelo_solo(args: argparse.Namespace) -> int:
    return args.repeticiones if args.repeticiones_modelo_solo is None else args.repeticiones_modelo_solo


def main(argv: list[str] | None = None) -> int:
    args = _argumentos(sys.argv[1:] if argv is None else argv)
    sistemas = {"linea_base_estadistica": sistema_linea_base}
    if not args.solo_linea_base:
        try:
            opciones = {"timeout_s": TIMEOUT_DEL_MODELO_S, "max_tokens": args.max_tokens}
            cliente = ClienteOpenAI.desde_entorno(**opciones)
            revisor = None if args.sin_revisor else ClienteOpenAI.desde_entorno(prefijo="AGENTE_REVISOR", **opciones)
        except ErrorDatos as error:
            print(error, file=sys.stderr)
            return 2
        if repeticiones_modelo_solo(args) > 0:
            sistemas["llm_solo"] = sistema_llm_solo(cliente)
        sistemas["agente_con_herramientas"] = sistema_agente(cliente, revisor)
        print(f"Modelo: {cliente.modelo} en {cliente.url_visible}")
    casos = generar_casos(args.sedes, args.dias, tuple(args.semillas))
    repeticiones = {"llm_solo": repeticiones_modelo_solo(args), "agente_con_herramientas": args.repeticiones}
    print(f"{len(casos)} casos, sistemas: {', '.join(sistemas)}", flush=True)
    resultados = evaluar(sistemas, casos, repeticiones=repeticiones)
    carpeta = Path(args.salida)
    ruta_json = guardar_json(resultados, carpeta / "resultados.json")
    (carpeta / "tabla.md").write_text(tabla_markdown(resultados), encoding="utf-8")
    print(tabla_markdown(resultados))
    print(f"Guardado en {ruta_json.parent}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
