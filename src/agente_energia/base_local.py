"""Ingresa los datos de un local a su base de datos y arma el contexto del agente a partir de ella.

    python -m agente_energia.base_local ingerir --bd local.duckdb --csv lecturas.csv [--config c.json] [--plano p.dxf]
    python -m agente_energia.base_local estado --bd local.duckdb

Después, la interfaz lee de la base: `python -m agente_energia.web --bd local.duckdb`. Se pueden ingresar más CSV
cuando lleguen lecturas nuevas.
"""

import argparse
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.unifilar_contexto import con_unifilar
from agente_energia.datos.base import guardar, leer
from agente_energia.datos.carga import cargar_csv
from agente_energia.errores import ErrorDatos
from agente_energia.unifilar import leer_unifilar
from agente_energia.web.aplicacion import interpretar_configuracion, leer_json_de_configuracion


def ingerir(
    ruta_bd: str | Path,
    csv: str | Path,
    configuracion: str | Path | None = None,
    plano: str | Path | None = None,
) -> None:
    """Limpia un CSV y lo guarda en la base; la configuración y el plano, si se dan, reemplazan a los guardados."""
    datos, lectura = None, None
    if configuracion is not None:
        datos = leer_json_de_configuracion(configuracion)
        opciones = interpretar_configuracion(datos, Path(configuracion))  # se valida antes de guardar nada
        lectura = opciones.get("lectura")
        plano = plano or opciones.get("unifilar")
        datos = {clave: valor for clave, valor in datos.items() if clave not in ("lectura", "unifilar")}
    contenido_plano = None
    if plano is not None:
        leer_unifilar(plano)  # un plano que no se puede leer no entra a la base
        contenido_plano = (Path(plano).name, Path(plano).read_bytes())
    df, reporte = cargar_csv(csv, **dict(lectura or {}))
    guardar(ruta_bd, df, reporte, Path(csv).name, configuracion=datos, plano=contenido_plano)


def _topologia_guardada(nombre: str, contenido: bytes):
    with tempfile.TemporaryDirectory() as carpeta:
        ruta = Path(carpeta) / "plano.dxf"
        ruta.write_bytes(contenido)
        topologia = leer_unifilar(ruta)
    return replace(topologia, origen=Path(nombre).name)


def abrir_contexto(ruta_bd: str | Path, nombre: str | None = None) -> ContextoLocal:
    """El contexto del agente con lo que guarda la base: lecturas, ajustes del local y plano."""
    guardado = leer(ruta_bd)
    opciones = interpretar_configuracion(guardado.configuracion, Path(ruta_bd))
    opciones.pop("lectura", None)
    opciones.pop("unifilar", None)
    if nombre:
        opciones["nombre"] = nombre
    contexto = ContextoLocal(guardado.df, guardado.reporte, **opciones)
    return con_unifilar(contexto, _topologia_guardada(*guardado.plano)) if guardado.plano else contexto


def resumen_de_la_base(ruta_bd: str | Path) -> dict:
    guardado = leer(ruta_bd)
    return {
        "nombre": guardado.configuracion.get("nombre", "local"),
        "cargas": guardado.cargas,
        "lecturas": guardado.reporte.filas_utiles,
        "desde": str(guardado.reporte.desde),
        "hasta": str(guardado.reporte.hasta),
        "plano": guardado.plano[0] if guardado.plano else None,
        "medidores": list(guardado.reporte.puntos),
    }


def _argumentos(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m agente_energia.base_local", description=__doc__)
    ordenes = parser.add_subparsers(dest="orden", required=True)
    carga = ordenes.add_parser("ingerir", help="limpia un CSV y lo guarda en la base")
    carga.add_argument("--bd", required=True)
    carga.add_argument("--csv", required=True)
    carga.add_argument("--config", help="JSON con nombre, jerarquía, tarifa, facturas...")
    carga.add_argument("--plano", help="unifilar en DXF")
    estado = ordenes.add_parser("estado", help="describe lo que guarda la base")
    estado.add_argument("--bd", required=True)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _argumentos(sys.argv[1:] if argv is None else argv)
    try:
        if args.orden == "ingerir":
            ingerir(args.bd, args.csv, configuracion=args.config, plano=args.plano)
        for clave, valor in resumen_de_la_base(args.bd).items():
            print(f"{clave}: {', '.join(valor) if isinstance(valor, list) else valor}")
    except (ErrorDatos, FileNotFoundError, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
