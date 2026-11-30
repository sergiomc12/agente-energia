"""Arranque de la interfaz: `python -m agente_energia.web --demo` o `--csv ruta [--config local.json]`.

El modelo se define con AGENTE_LLM_URL, AGENTE_LLM_MODELO y AGENTE_LLM_API_KEY (por defecto, un servidor local
compatible con OpenAI); el revisor puede usar otro con AGENTE_REVISOR_URL, AGENTE_REVISOR_MODELO y
AGENTE_REVISOR_API_KEY. Los datos del local no salen de la máquina salvo hacia esos servidores: si no son locales,
el arranque lo avisa.
"""

import argparse
import math
import sys
from pathlib import Path

from agente_energia.agente.casete import MAX_RETARDO_S, Casete, ClienteGrabador, ClienteReproductor
from agente_energia.agente.cliente import ClienteLLM, ClienteOpenAI
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.ahorro import Tarifa
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.web.aplicacion import cargar_configuracion, construir_aplicacion
from agente_energia.web.servidor import PUERTO_POR_DEFECTO, validar_dominio_publico

DIAS_DEMO = 100
JERARQUIA_DEMO = {"S1 General": ("S1 Chiller", "S1 Alumbrado 1", "S1 Alumbrado 2")}
# precios inventados para la demostración: ninguna distribuidora real
TARIFA_DEMO = Tarifa(precio_kwh_punta=0.52, precio_kwh_fuera_punta=0.31, precio_kw_hp_mes=38.0, precio_kvarh=0.05)
NOMBRE_DEMO = "Local de demostración (datos sintéticos y tarifa de ejemplo)"
TIMEOUT_DEL_MODELO_S = 900


def _argumentos(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m agente_energia.web", description=__doc__)
    origen = parser.add_mutually_exclusive_group(required=True)
    origen.add_argument(
        "--demo", action="store_true", help="datos sintéticos de un local, con anomalías de verdad conocida"
    )
    origen.add_argument("--csv", help="ruta del CSV de consumo del local")
    parser.add_argument("--config", help="JSON con jerarquía, facturas, tarifa, calendario y opciones de lectura")
    parser.add_argument("--nombre", help="nombre del local en pantalla")
    parser.add_argument("--puerto", type=int, default=PUERTO_POR_DEFECTO)
    parser.add_argument("--sin-revisor", action="store_true", help="no usar el revisor independiente")
    parser.add_argument(
        "--trazas", help="carpeta donde guardar una traza JSONL por análisis (contiene datos del local)"
    )
    casete = parser.add_mutually_exclusive_group()
    casete.add_argument("--grabar", metavar="RUTA", help="usa el modelo real y graba sus respuestas en este archivo")
    casete.add_argument(
        "--repetir",
        metavar="RUTA",
        help="sin modelo: reproduce una grabación; las herramientas y el verificador de cifras corren de verdad",
    )
    parser.add_argument(
        "--retardo-demo",
        type=_segundos,
        default=0.0,
        help=f"con --repetir, segundos de espera por respuesta (0 a {MAX_RETARDO_S:g}) para imitar el ritmo real",
    )
    parser.add_argument(
        "--dominio-publico",
        metavar="DOMINIO",
        help="con --demo --repetir, detrás de un proxy con HTTPS: único nombre extra aceptado en Host y Origin",
    )
    args = parser.parse_args(argv)
    if args.retardo_demo and not args.repetir:
        parser.error("--retardo-demo solo tiene sentido con --repetir")
    if args.dominio_publico:
        _exigir_solo_demostracion(parser, args)
    return args


def _segundos(texto: str) -> float:
    valor = float(texto)
    if not math.isfinite(valor) or not 0 <= valor <= MAX_RETARDO_S:
        raise argparse.ArgumentTypeError(f"debe ser un número de segundos entre 0 y {MAX_RETARDO_S:g}, no {texto!r}")
    return valor


def _exigir_solo_demostracion(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Lo que se publica en internet es la demostración grabada con datos sintéticos, nunca el análisis de un local."""
    if not (args.demo and args.repetir):
        parser.error(
            "--dominio-publico exige --demo y --repetir: solo se expone la demostración grabada, nunca datos reales"
        )
    if args.trazas or args.config:
        parser.error("--dominio-publico no admite --trazas ni --config")
    try:
        args.dominio_publico = validar_dominio_publico(args.dominio_publico)
    except ErrorDatos as error:
        parser.error(str(error).splitlines()[0])


def contexto_demo(nombre: str | None = None) -> ContextoLocal:
    """El local sintético de la demostración: mismos datos en cualquier máquina (semilla fija)."""
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=DIAS_DEMO, semilla=11))
    return ContextoLocal.desde_crudo(crudo, nombre=nombre or NOMBRE_DEMO, jerarquia=JERARQUIA_DEMO, tarifa=TARIFA_DEMO)


def _contexto(args: argparse.Namespace) -> ContextoLocal:
    if args.demo:
        return contexto_demo(args.nombre)
    opciones = cargar_configuracion(args.config) if args.config else {}
    lectura = opciones.pop("lectura", None)
    if args.nombre:
        opciones["nombre"] = args.nombre
    return ContextoLocal.desde_csv(args.csv, lectura=lectura, **opciones)


def _avisar_si_no_es_local(*clientes: ClienteOpenAI | None) -> None:
    for cliente in clientes:
        if cliente is not None and not cliente.es_local:
            print(
                f"AVISO: los datos del local se enviarán a {cliente.url_visible} (el modelo no corre en esta máquina)."
            )


def _clientes(args: argparse.Namespace) -> tuple[ClienteLLM, ClienteLLM | None]:
    """El modelo y el revisor: el real, el real grabando sus respuestas, o una grabación sin modelo."""
    if args.repetir:
        grabacion = Casete.cargar(args.repetir)
        if args.dominio_publico and not grabacion.sinteticos:
            raise ErrorDatos(
                f"ERROR: la grabación {Path(args.repetir).name!r} no está marcada como hecha con datos sintéticos.\n"
                "WHY: una demostración pública solo puede reproducir lo que se grabó con los datos de demostración.\n"
                "FIX: volver a grabarla con --demo --grabar RUTA."
            )
        reproductor = ClienteReproductor(grabacion, retardo_s=args.retardo_demo)
        return reproductor, None if args.sin_revisor else reproductor
    cliente = ClienteOpenAI.desde_entorno(timeout_s=TIMEOUT_DEL_MODELO_S)
    revisor = (
        None
        if args.sin_revisor
        else ClienteOpenAI.desde_entorno(prefijo="AGENTE_REVISOR", timeout_s=TIMEOUT_DEL_MODELO_S)
    )
    if args.grabar:
        grabacion = Casete.abrir(args.grabar, sinteticos=args.demo)
        return ClienteGrabador(cliente, grabacion), None if revisor is None else ClienteGrabador(revisor, grabacion)
    return cliente, revisor


def main(argv: list[str] | None = None) -> int:
    args = _argumentos(sys.argv[1:] if argv is None else argv)
    try:
        contexto = _contexto(args)
        cliente, revisor = _clientes(args)
        httpd = construir_aplicacion(
            contexto,
            cliente,
            revisor,
            nombre_modelo=f"{cliente.modelo} (respuestas grabadas)" if args.repetir else cliente.modelo,
            puerto=args.puerto,
            carpeta_trazas=args.trazas,
            dominio_publico=args.dominio_publico,
        )
    except (ErrorDatos, FileNotFoundError, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    _avisar_si_no_es_local(cliente, revisor)
    print(
        f"Interfaz en http://127.0.0.1:{httpd.server_address[1]}  (modelo: {cliente.modelo} en {cliente.url_visible})"
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrando.")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
