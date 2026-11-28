"""Verifica las funcionalidades de feature_list.json ejecutando sus pruebas.

Una funcionalidad solo cuenta como VERIFICADA si su prueba pasa: nadie la marca a mano.
Uso:
    python scripts/verificar.py             # estado de cada funcionalidad
    python scripts/verificar.py --calidad   # además estilo (ruff) y cobertura mínima de 80 %
Termina con código 1 si alguna funcionalidad con prueba falla o si --calidad no se cumple.
"""

import json
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
COBERTURA_MINIMA = 80


def correr(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", *args], cwd=RAIZ, capture_output=True, text=True, check=False
    )


def estado(funcionalidad: dict) -> tuple[str, str]:
    """Devuelve (estado, detalle). El detalle solo se llena cuando falla."""
    prueba = funcionalidad["prueba"]
    if prueba is None:
        return "PENDIENTE", ""
    resultado = correr("pytest", *prueba, "-q", "-p", "no:cacheprovider")
    if resultado.returncode == 0:
        return "VERIFICADA", ""
    return "FALLA", "\n".join((resultado.stdout + resultado.stderr).strip().splitlines()[-15:])


def calidad() -> list[str]:
    problemas = []
    if correr("ruff", "check", ".").returncode != 0:
        problemas.append("ruff encontró problemas de estilo (python -m ruff check .)")
    cobertura = correr(
        "pytest", f"--cov-fail-under={COBERTURA_MINIMA}", "--cov=agente_energia", "-p", "no:cacheprovider"
    )
    if cobertura.returncode != 0:
        problemas.append(f"las pruebas fallan o la cobertura es menor que {COBERTURA_MINIMA} %")
    return problemas


def main() -> int:
    lista = json.loads((RAIZ / "feature_list.json").read_text(encoding="utf-8"))["funcionalidades"]
    resultados = [(f, *estado(f)) for f in lista]
    for f, resultado, detalle in resultados:
        print(f"{f['id']}  {resultado:<10}  {f['titulo']}")
        if detalle:
            print("    " + detalle.replace("\n", "\n    "))
    conteo = {e: sum(1 for _, r, _ in resultados if r == e) for e in ("VERIFICADA", "PENDIENTE", "FALLA")}
    print(
        f"\n{len(lista)} funcionalidades: {conteo['VERIFICADA']} verificadas, "
        f"{conteo['FALLA']} con falla, {conteo['PENDIENTE']} pendientes."
    )
    problemas = calidad() if "--calidad" in sys.argv else []
    for p in problemas:
        print(f"CALIDAD: {p}")
    return 1 if conteo["FALLA"] or problemas else 0


if __name__ == "__main__":
    sys.exit(main())
