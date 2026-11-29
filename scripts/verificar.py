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
REINTENTOS_POR_CRASH = 3
CODIGO_WINDOWS_DE_ERROR_FATAL = 0xC0000000  # NTSTATUS: violación de acceso (0xC0000005), corrupción (0xC0000409)...


def correr(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", *args], cwd=RAIZ, capture_output=True, text=True, check=False)


def es_crash_nativo(codigo: int) -> bool:
    """Un abort del intérprete (violación de acceso, corrupción de memoria), no una prueba fallida.

    pytest solo devuelve de 0 a 5; un código negativo (señal en Linux/macOS), 134/139 (abort/segfault en shells)
    o uno de error fatal de Windows (>= 0xC0000000) viene del entorno, no de una aserción.
    """
    return codigo < 0 or codigo >= CODIGO_WINDOWS_DE_ERROR_FATAL or codigo in (134, 139)


def correr_pytest(*args: str, ejecutar=correr) -> subprocess.CompletedProcess:
    """Corre pytest y, si el intérprete aborta (crash nativo del entorno), reintenta hasta tres veces.

    En algunas máquinas pandas/numpy abortan de forma intermitente; eso no es un veredicto sobre las pruebas.
    Una falla de prueba (código 1) nunca se reintenta.
    """
    for intento in range(1, REINTENTOS_POR_CRASH + 1):
        resultado = ejecutar("pytest", *args)
        if not es_crash_nativo(resultado.returncode):
            return resultado
        print(
            f"AVISO: pytest abortó con un crash nativo (código {resultado.returncode:#x}); "
            f"intento {intento} de {REINTENTOS_POR_CRASH}.",
            file=sys.stderr,
        )
    return resultado


def estado(funcionalidad: dict, ejecutar=correr) -> tuple[str, str]:
    """Devuelve (estado, detalle). El detalle solo se llena cuando falla."""
    prueba = funcionalidad["prueba"]
    if not prueba:  # None o lista vacía: sin pruebas propias pytest correría toda la suite y la daría por verificada
        return "PENDIENTE", ""
    resultado = correr_pytest(*prueba, "-q", "-p", "no:cacheprovider", ejecutar=ejecutar)
    if resultado.returncode == 0:
        return "VERIFICADA", ""
    if es_crash_nativo(resultado.returncode):
        return "FALLA", (
            f"El intérprete abortó (crash nativo {resultado.returncode:#x}) en {REINTENTOS_POR_CRASH} intentos: "
            "es un problema del entorno (pandas/numpy), no una prueba fallida; ver AGENTS.md."
        )
    return "FALLA", "\n".join((resultado.stdout + resultado.stderr).strip().splitlines()[-15:])


def calidad() -> list[str]:
    problemas = []
    if correr("ruff", "check", ".").returncode != 0:
        problemas.append("ruff encontró problemas de estilo (python -m ruff check .)")
    cobertura = correr_pytest(f"--cov-fail-under={COBERTURA_MINIMA}", "--cov=agente_energia", "-p", "no:cacheprovider")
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
