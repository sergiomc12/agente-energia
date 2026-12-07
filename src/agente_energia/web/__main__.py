"""Arranque de la interfaz: `python -m agente_energia.web --bd local.duckdb` (ver `base_local`), `--demo`,
`--csv ruta [--config local.json]` o, sin mediciones, `--recibos ruta [--unifilar plano.dxf]`.

Por defecto se conversa: preguntas libres con continuidad. Con `--informe`, y siempre al grabar o repetir, cada
pregunta produce el informe del local.

El modelo se define con AGENTE_LLM_URL, AGENTE_LLM_MODELO y AGENTE_LLM_API_KEY (por defecto, un servidor local
compatible con OpenAI); el revisor puede usar otro con AGENTE_REVISOR_URL, AGENTE_REVISOR_MODELO y
AGENTE_REVISOR_API_KEY. Los datos del local no salen de la máquina salvo hacia esos servidores: si no son locales,
el arranque lo avisa.
"""

import argparse
import math
import sys
import threading
from pathlib import Path

from agente_energia.agente.casete import MAX_RETARDO_S, Casete, ClienteGrabador, ClienteReproductor
from agente_energia.agente.cliente import ClienteLLM, ClienteOpenAI
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.contexto_recibos import ContextoRecibos
from agente_energia.agente.precalentado import precalentar
from agente_energia.agente.unifilar_contexto import con_unifilar
from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.ahorro import Tarifa
from agente_energia.recibos.archivo import cargar_recibos, llamar_modelo_de
from agente_energia.recibos.leido import ReciboLeido
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.sintetico.plano import plano_del_local_sintetico
from agente_energia.sintetico.recibos import ConfigRecibos, recibos_sinteticos
from agente_energia.unifilar import leer_unifilar
from agente_energia.unifilar.dwg import convertidor_dwg_del_entorno
from agente_energia.unifilar.topologia import construir_topologia
from agente_energia.web.aplicacion import cargar_configuracion, construir_aplicacion
from agente_energia.web.servidor import PUERTO_POR_DEFECTO, validar_dominio_publico

DIAS_DEMO = 100
JERARQUIA_DEMO = {"S1 General": ("S1 Chiller", "S1 Alumbrado 1", "S1 Alumbrado 2")}
# precios inventados para la demostración: ninguna distribuidora real
TARIFA_DEMO = Tarifa(precio_kwh_punta=0.52, precio_kwh_fuera_punta=0.31, precio_kw_hp_mes=38.0, precio_kvarh=0.05)
NOMBRE_DEMO = "Local de demostración (datos sintéticos y tarifa de ejemplo)"
NOMBRE_DEMO_RECIBOS = "Local de demostración (solo recibos y plano sintéticos)"
# la demostración sin mediciones: 8 recibos con un salto de consumo, un salto de precio, un recibo que no cuadra
# y un exceso de reactiva sostenido que el banco de condensadores del plano ya debería compensar
CONFIG_DEMO_RECIBOS = ConfigRecibos(
    meses=8, mes_con_salto=3, mes_con_precio_alto=5, mes_con_error=6, reactiva_desde=2, semilla=7
)
TIMEOUT_DEL_MODELO_S = 900
MAX_TOKENS_EXTRACCION = 8000  # el modelo local razona antes de dar el JSON y 1 500 tokens lo cortarían


def _argumentos(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m agente_energia.web", description=__doc__)
    origen = parser.add_mutually_exclusive_group(required=True)
    origen.add_argument(
        "--demo", action="store_true", help="datos sintéticos de un local, con anomalías de verdad conocida"
    )
    origen.add_argument("--csv", help="ruta del CSV de consumo del local")
    origen.add_argument(
        "--bd",
        metavar="LOCAL.duckdb",
        help="base de datos del local, con sus lecturas, ajustes y plano (python -m agente_energia.base_local ingerir)",
    )
    origen.add_argument(
        "--recibos",
        metavar="RUTA",
        help="sin CSV: un recibo PDF, una carpeta de PDF (los lee el modelo) o un JSON de recibos ya "
        "estructurados; con --unifilar contrasta lo facturado con el plano",
    )
    origen.add_argument(
        "--demo-recibos",
        action="store_true",
        help="demostración del modo sin mediciones: recibos y plano sintéticos con anomalías de verdad conocida",
    )
    parser.add_argument("--config", help="JSON con jerarquía, facturas, tarifa, calendario y opciones de lectura")
    parser.add_argument(
        "--unifilar",
        metavar="PLANO.dxf",
        help="plano unifilar en DXF (un DWG se convierte antes con dwg2dxf): deriva la jerarquía de medidores y la "
        "potencia instalada; lo escrito en --config manda sobre el plano",
    )
    parser.add_argument(
        "--tipo-cambio",
        type=_tipo_de_cambio,
        help="con --recibos: soles por dólar del contrato; sin él, lo valorado en dólares no se compara con "
        "lo valorado en soles",
    )
    parser.add_argument(
        "--permitir-modelo-remoto",
        action="store_true",
        help="con --recibos en PDF: acepta que el texto de los recibos viaje a un modelo que no es local",
    )
    parser.add_argument("--nombre", help="nombre del local en pantalla")
    parser.add_argument("--puerto", type=int, default=PUERTO_POR_DEFECTO)
    parser.add_argument("--sin-revisor", action="store_true", help="no usar el revisor independiente")
    parser.add_argument(
        "--informe", action="store_true", help="sin conversación: cada pregunta produce el informe del local"
    )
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
    if args.unifilar and (args.demo or args.demo_recibos):
        parser.error("--unifilar necesita --csv o --recibos: la demostración trae sus propios datos sintéticos")
    if args.config and (args.recibos or args.demo_recibos):
        parser.error("--config es del modo con CSV: con --recibos use --unifilar y --tipo-cambio")
    if args.bd and (args.config or args.unifilar):
        parser.error("con --bd la configuración y el plano ya están en la base: ingrésalos con base_local ingerir")
    if args.tipo_cambio is not None and not args.recibos:
        parser.error("--tipo-cambio solo tiene sentido con --recibos")
    if args.dominio_publico:
        _exigir_solo_demostracion(parser, args)
    return args


def _tipo_de_cambio(texto: str) -> float:
    valor = float(texto)
    if not math.isfinite(valor) or valor <= 0:
        raise argparse.ArgumentTypeError(f"debe ser un número positivo (soles por dólar), no {texto!r}")
    return valor


def _segundos(texto: str) -> float:
    valor = float(texto)
    if not math.isfinite(valor) or not 0 <= valor <= MAX_RETARDO_S:
        raise argparse.ArgumentTypeError(f"debe ser un número de segundos entre 0 y {MAX_RETARDO_S:g}, no {texto!r}")
    return valor


def _exigir_solo_demostracion(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Lo que se publica en internet es la demostración grabada con datos sintéticos, nunca el análisis de un local."""
    if not ((args.demo or args.demo_recibos) and args.repetir):
        parser.error(
            "--dominio-publico exige --demo y --repetir: solo se expone la demostración grabada, nunca datos reales"
        )
    if args.trazas or args.config or args.unifilar:
        parser.error("--dominio-publico no admite --trazas, --config ni --unifilar")
    try:
        args.dominio_publico = validar_dominio_publico(args.dominio_publico)
    except ErrorDatos as error:
        parser.error(str(error).splitlines()[0])


def _plano_de_demostracion():
    return construir_topologia(plano_del_local_sintetico(), origen="plano de demostración")


def contexto_demo(nombre: str | None = None) -> ContextoLocal:
    """El local sintético de la demostración: mismos datos en cualquier máquina (semilla fija)."""
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=DIAS_DEMO, semilla=11))
    contexto = ContextoLocal.desde_crudo(
        crudo, nombre=nombre or NOMBRE_DEMO, jerarquia=JERARQUIA_DEMO, tarifa=TARIFA_DEMO
    )
    return con_unifilar(contexto, _plano_de_demostracion())


def contexto_demo_recibos(nombre: str | None = None) -> ContextoRecibos:
    """El local de la demostración sin mediciones: mismos recibos y plano en cualquier máquina (semilla fija)."""
    recibos, _ = recibos_sinteticos(CONFIG_DEMO_RECIBOS)
    lecturas = tuple(ReciboLeido.desde_recibo(r) for r in recibos)
    contexto = ContextoRecibos(lecturas, nombre=nombre or NOMBRE_DEMO_RECIBOS)
    return contexto.con_topologia(_plano_de_demostracion())


def _contexto_de_recibos(args: argparse.Namespace) -> ContextoRecibos:
    solo_json = Path(args.recibos).suffix.lower() == ".json"
    extractor = None
    if not solo_json:
        cliente = ClienteOpenAI.desde_entorno(timeout_s=TIMEOUT_DEL_MODELO_S, max_tokens=MAX_TOKENS_EXTRACCION)
        if not cliente.es_local and not args.permitir_modelo_remoto:
            raise ErrorDatos(
                f"ERROR: leer los PDF mandaría su texto completo a {cliente.url_visible}, que no es esta máquina.\n"
                "WHY: un recibo trae el nombre, la dirección y el consumo del cliente, y se enviaría antes de poder "
                "avisarte.\n"
                "FIX: usar un modelo local (AGENTE_LLM_URL), pasar los recibos ya estructurados en un JSON, o "
                "añadir --permitir-modelo-remoto si aceptas ese envío."
            )
        extractor = llamar_modelo_de(cliente)
    lecturas, avisos = cargar_recibos(args.recibos, extractor)
    for aviso in avisos:
        print(f"AVISO: {aviso}", file=sys.stderr)
    contexto = ContextoRecibos(
        lecturas, nombre=args.nombre or "local", tipo_cambio=args.tipo_cambio, avisos_de_carga=tuple(avisos)
    )
    if not args.unifilar:
        return contexto
    return contexto.con_topologia(leer_unifilar(args.unifilar, convertir_dwg=convertidor_dwg_del_entorno()))


def _contexto(args: argparse.Namespace) -> ContextoLocal | ContextoRecibos:
    if args.demo:
        return contexto_demo(args.nombre)
    if args.demo_recibos:
        return contexto_demo_recibos(args.nombre)
    if args.bd:
        from agente_energia.base_local import abrir_contexto  # duckdb es opcional: solo se pide si se usa

        return abrir_contexto(args.bd, nombre=args.nombre)
    if args.recibos:
        return _contexto_de_recibos(args)
    opciones = cargar_configuracion(args.config) if args.config else {}
    lectura = opciones.pop("lectura", None)
    plano_de_la_config = opciones.pop("unifilar", None)
    if args.nombre:
        opciones["nombre"] = args.nombre
    contexto = ContextoLocal.desde_csv(args.csv, lectura=lectura, **opciones)
    plano = args.unifilar or plano_de_la_config
    if not plano:
        return contexto
    return con_unifilar(contexto, leer_unifilar(plano, convertir_dwg=convertidor_dwg_del_entorno()))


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
        grabacion = Casete.abrir(args.grabar, sinteticos=args.demo or args.demo_recibos)
        return ClienteGrabador(cliente, grabacion), None if revisor is None else ClienteGrabador(revisor, grabacion)
    return cliente, revisor


def _lector_de_recibos(args: argparse.Namespace):
    """Lee los recibos PDF que se adjunten en el chat, o None si no se puede sin mandar su texto fuera de la máquina."""
    if args.repetir or args.grabar or args.dominio_publico:
        return None
    cliente = ClienteOpenAI.desde_entorno(timeout_s=TIMEOUT_DEL_MODELO_S, max_tokens=MAX_TOKENS_EXTRACCION)
    if not cliente.es_local and not args.permitir_modelo_remoto:
        return None
    extractor = llamar_modelo_de(cliente)
    return lambda ruta: cargar_recibos(ruta, extractor)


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
            conversacion=not (args.informe or args.grabar or args.repetir),
            convertir_dwg=convertidor_dwg_del_entorno(),
            leer_recibos=_lector_de_recibos(args),
        )
    except (ErrorDatos, FileNotFoundError, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    _avisar_si_no_es_local(cliente, revisor)
    if args.bd or args.csv:  # con datos reales las primeras consultas pesan: se hacen mientras se abre la página
        threading.Thread(target=precalentar, args=(contexto,), daemon=True).start()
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
