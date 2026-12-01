"""Punto de entrada del lector de unifilares: elige el lector según el formato del archivo."""

from pathlib import Path

from agente_energia.errores import ErrorDatos
from agente_energia.unifilar.dxf import MAX_LARGO_TEXTO, leer_dxf
from agente_energia.unifilar.topologia import Topologia, construir_topologia

FORMATOS = ".dxf"


def leer_unifilar(ruta: str | Path) -> Topologia:
    """La topología candidata de un plano DXF; lo que no se reconoce queda declarado en `estado` y `avisos`."""
    ruta = Path(ruta)
    sufijo = ruta.suffix.lower()
    if sufijo == ".dxf":
        lectura = leer_dxf(ruta)
        avisos = ()
        if lectura.omitidos_por_largo:
            avisos = (
                f"Se omitieron {lectura.omitidos_por_largo} texto(s) de más de {MAX_LARGO_TEXTO} caracteres "
                "(notas o volcados, no rótulos de tablero).",
            )
        return construir_topologia(lectura.textos, origen=ruta.name, avisos_previos=avisos)
    if sufijo == ".dwg":
        raise ErrorDatos(
            f"ERROR: {ruta.name!r} es un DWG, el formato propio de AutoCAD.\n"
            "WHY: un DWG no se puede leer sin una herramienta externa con otra licencia, y no se incluye en el repo.\n"
            "FIX: convertirlo a DXF antes (por ejemplo con LibreDWG: dwg2dxf -y -o plano.dxf plano.dwg) o exportarlo "
            "como DXF desde AutoCAD."
        )
    raise ErrorDatos(
        f"ERROR: el formato {sufijo or '(sin extensión)'} no está soportado como plano.\n"
        f"WHY: por ahora solo se lee con determinismo el formato {FORMATOS}.\n"
        "FIX: exportar el plano a DXF, o dar la jerarquía de medidores a mano en la configuración (clave «jerarquia»)."
    )
