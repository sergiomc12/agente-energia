"""Punto de entrada del lector de unifilares: elige el lector según el formato del archivo."""

import tempfile
from pathlib import Path

from agente_energia.errores import ErrorDatos
from agente_energia.unifilar.dwg import ConvertirDwg
from agente_energia.unifilar.dxf import MAX_LARGO_TEXTO, leer_dxf
from agente_energia.unifilar.topologia import Topologia, construir_topologia

FORMATOS = ".dxf"


def _leer_dxf(ruta: Path, origen: str) -> Topologia:
    lectura = leer_dxf(ruta)
    avisos = ()
    if lectura.omitidos_por_largo:
        avisos = (
            f"Se omitieron {lectura.omitidos_por_largo} texto(s) de más de {MAX_LARGO_TEXTO} caracteres "
            "(notas o volcados, no rótulos de tablero).",
        )
    return construir_topologia(lectura.textos, origen=origen, avisos_previos=avisos)


def _leer_dwg(ruta: Path, convertir_dwg: ConvertirDwg) -> Topologia:
    if not ruta.is_file():
        raise ErrorDatos(
            f"ERROR: no existe {ruta.name!r}.\nWHY: sin el archivo no hay plano que leer.\nFIX: revisar la ruta."
        )
    with tempfile.TemporaryDirectory(prefix="plano_") as carpeta:
        destino = Path(carpeta) / "plano.dxf"
        convertir_dwg(ruta, destino)
        if not destino.is_file() or destino.stat().st_size == 0:
            raise ErrorDatos(
                f"ERROR: el convertidor no dejó un DXF a partir de {ruta.name!r}.\n"
                "WHY: el DWG puede estar dañado o ser de una versión que el convertidor no conoce.\n"
                "FIX: abrirlo en AutoCAD y exportarlo como DXF (Guardar como > DXF), y adjuntar ese DXF."
            )
        return _leer_dxf(destino, origen=ruta.name)


def leer_unifilar(ruta: str | Path, convertir_dwg: ConvertirDwg | None = None) -> Topologia:
    """La topología candidata de un plano DXF; lo que no se reconoce queda declarado en `estado` y `avisos`.

    Un DWG solo se lee con `convertir_dwg` (ver `unifilar.dwg`): se convierte a un DXF temporal y se lee ese.
    """
    ruta = Path(ruta)
    sufijo = ruta.suffix.lower()
    if sufijo == ".dxf":
        return _leer_dxf(ruta, origen=ruta.name)
    if sufijo == ".dwg" and convertir_dwg is not None:
        return _leer_dwg(ruta, convertir_dwg)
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
