"""Genera un ejemplo con datos sintéticos para probar el lector de unifilares sin datos de nadie.

Escribe en la carpeta indicada un CSV de mediciones de un local inventado (`local.csv`) y su plano (`plano.dxf`), y dice
cómo arrancar la interfaz con ellos. Necesita el extra «unifilar» (ezdxf).

Uso:
    python scripts/generar_ejemplo_unifilar.py salidas/ejemplo
    python -m agente_energia.web --csv salidas/ejemplo/local.csv --unifilar salidas/ejemplo/plano.dxf
"""

import sys
from pathlib import Path

from agente_energia.errores import ErrorDatos
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.sintetico.plano import escribir_plano_dxf, plano_del_local_sintetico

DIAS = 60


def generar_ejemplo(carpeta: str | Path) -> tuple[Path, Path]:
    carpeta = Path(carpeta)
    carpeta.mkdir(parents=True, exist_ok=True)
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=DIAS, semilla=11))
    csv = carpeta / "local.csv"
    crudo.to_csv(csv, index=False, encoding="utf-8")
    plano = escribir_plano_dxf(carpeta / "plano.dxf", plano_del_local_sintetico())
    return csv, plano


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("Uso: python scripts/generar_ejemplo_unifilar.py CARPETA_DE_SALIDA", file=sys.stderr)
        return 2
    try:
        csv, plano = generar_ejemplo(argv[0])
    except ErrorDatos as error:
        print(error, file=sys.stderr)
        return 2
    print(f"Listo (datos sintéticos): {csv} y {plano}")
    print(f"python -m agente_energia.web --csv {csv} --unifilar {plano}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
