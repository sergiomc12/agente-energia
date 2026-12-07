"""Conversión de un plano DWG (formato propio de AutoCAD) a DXF con una herramienta externa, fuera del repo.

El repo no trae ningún lector de DWG: su licencia no es la nuestra. Si en la máquina hay un `dwg2dxf` (LibreDWG), se
usa; la ruta se da en la variable de entorno `AGENTE_DWG2DXF` o se busca en el PATH.
"""

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

VARIABLE_DEL_CONVERTIDOR = "AGENTE_DWG2DXF"
TIEMPO_MAXIMO_S = 180  # un plano de varios MB se convierte en ~1 s; más que esto es un convertidor colgado

ConvertirDwg = Callable[[Path, Path], None]


def convertidor_dwg_del_entorno() -> ConvertirDwg | None:
    """Una función `(dwg, dxf) -> None` con el `dwg2dxf` de la máquina, o None si no hay ninguno."""
    configurado = os.environ.get(VARIABLE_DEL_CONVERTIDOR)
    ejecutable = configurado if configurado else shutil.which("dwg2dxf")
    if not ejecutable or not Path(ejecutable).is_file():
        return None

    def convertir(origen: Path, destino: Path) -> None:
        # -y: sobrescribir sin preguntar. Las advertencias de LibreDWG van a stderr y no se muestran.
        subprocess.run(  # noqa: S603 - ejecutable elegido por quien administra la máquina, argumentos fijos
            [str(ejecutable), "-y", "-o", str(destino), str(origen)],
            capture_output=True,
            timeout=TIEMPO_MAXIMO_S,
            check=False,
        )

    return convertir
