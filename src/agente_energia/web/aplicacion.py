"""Arma la aplicación: el contexto del local, las herramientas reales, el modelo, el revisor y el servidor HTTP."""

import contextlib
import datetime
import json
import math
import secrets
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

from agente_energia.agente.casete import ClienteReproductor
from agente_energia.agente.catalogo import crear_registro, resumen_del_local
from agente_energia.agente.cliente import ClienteLLM
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.contexto_recibos import ContextoRecibos
from agente_energia.agente.flujo import analizar
from agente_energia.agente.traza import escribir_traza
from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.ahorro import Tarifa
from agente_energia.herramientas.energia import CalendarioPunta
from agente_energia.web.servidor import HOST_POR_DEFECTO, PUERTO_POR_DEFECTO, crear_servidor
from agente_energia.web.trabajos import MAX_SIMULTANEOS, GestorDeTrabajos

MAX_SIMULTANEOS_PUBLICO = 4  # la reproducción cuesta ~1 s de CPU por análisis: unos pocos a la vez caben de sobra

PREGUNTAS_SUGERIDAS = (
    "¿Dónde puedo ahorrar más energía en este local?",
    "¿Hay problemas en las mediciones que deba corregir antes de confiar en las cifras?",
    "¿Cuánto pago de más por energía reactiva y cómo lo evito?",
)
PREGUNTAS_SUGERIDAS_RECIBOS = (
    "¿Dónde puedo ahorrar más con lo que dicen mis recibos?",
    "¿En qué meses se disparó el consumo o el precio de la energía?",
    "¿Cuánto pago de más por energía reactiva y cómo lo evito?",
    "¿Algún recibo trae un error que deba reclamar al proveedor?",
)
CLAVES_DE_CONFIGURACION = (
    "nombre",
    "jerarquia",
    "facturas_kwh",
    "puntos_de_entrada",
    "factor_perdidas",
    "relaciones_tc",
    "tarifa",
    "capacidad_kvar",
    "punto_facturacion",
    "horario_cerrado",
    "feriados",
    "lectura",
    "unifilar",
)
OPCIONES_DE_LECTURA = ("mapeo", "dayfirst", "separador", "decimal", "codificacion", "punto_unico")
HORAS_DEL_DIA = 24


def _error(ruta: Path, que: str) -> ErrorDatos:
    return ErrorDatos(
        f"ERROR: la configuración {ruta} no es válida: {que}.\n"
        "WHY: sin ella no se conoce la jerarquía, la tarifa ni las facturas del local.\n"
        f"FIX: usar un objeto JSON con claves entre {', '.join(CLAVES_DE_CONFIGURACION)}."
    )


def _es_numero(valor: object) -> bool:
    return isinstance(valor, (int, float)) and not isinstance(valor, bool) and math.isfinite(valor)


def cargar_configuracion(ruta: str | Path) -> dict:
    """Lee el JSON con lo que no se puede inferir de las mediciones: jerarquía, facturas, tarifa, calendario...

    Devuelve las opciones de `ContextoLocal` y, aparte, `lectura` (opciones de `cargar_csv`) y `unifilar` (ruta del
    plano, resuelta respecto al JSON) si se dieron.
    """
    ruta = Path(ruta)
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except OSError:
        raise _error(ruta, "no se pudo leer el archivo") from None
    except ValueError:
        raise _error(ruta, "no es un JSON válido") from None
    if not isinstance(datos, dict):
        raise _error(ruta, "debe ser un objeto JSON")
    desconocidas = sorted(set(datos) - set(CLAVES_DE_CONFIGURACION))
    if desconocidas:
        raise _error(ruta, f"claves desconocidas: {', '.join(desconocidas)}")
    salida = {**_listas(ruta, datos), **_calidad_y_tarifa(ruta, datos), **_calendario(ruta, datos)}
    for clave in ("nombre", "facturas_kwh"):
        if clave in datos:
            salida[clave] = datos[clave]
    if "unifilar" in datos:
        if not isinstance(datos["unifilar"], str) or not datos["unifilar"]:
            raise _error(ruta, "«unifilar» debe ser la ruta de un plano .dxf (relativa a este archivo o absoluta)")
        if datos["unifilar"].startswith(("\\\\", "//")):
            raise _error(ruta, "«unifilar» no puede ser una ruta de red: copiar el plano a este equipo")
        salida["unifilar"] = str(ruta.parent / datos["unifilar"])
    return salida


def _listas(ruta: Path, datos: dict) -> dict:
    salida: dict = {}
    jerarquia = datos.get("jerarquia", {})
    if not isinstance(jerarquia, dict) or not all(isinstance(h, list) for h in jerarquia.values()):
        raise _error(ruta, "«jerarquia» debe ser {padre: [hijos]}")
    salida["jerarquia"] = {padre: tuple(hijos) for padre, hijos in jerarquia.items()}
    for clave in ("puntos_de_entrada", "relaciones_tc"):
        if clave in datos:
            if not isinstance(datos[clave], list):
                raise _error(ruta, f"«{clave}» debe ser una lista")
            salida[clave] = tuple(datos[clave])
    if "punto_facturacion" in datos:
        if not isinstance(datos["punto_facturacion"], str) or not datos["punto_facturacion"]:
            raise _error(ruta, "«punto_facturacion» debe ser el nombre de un punto")
        salida["punto_facturacion"] = datos["punto_facturacion"]
    if "factor_perdidas" in datos:
        if not _es_numero(datos["factor_perdidas"]):
            raise _error(ruta, "«factor_perdidas» debe ser un número")
        salida["factor_perdidas"] = datos["factor_perdidas"]
    return salida


def _calidad_y_tarifa(ruta: Path, datos: dict) -> dict:
    salida: dict = {}
    if "tarifa" in datos:
        if not isinstance(datos["tarifa"], dict):
            raise _error(ruta, "«tarifa» debe ser un objeto con los precios")
        try:
            salida["tarifa"] = Tarifa(**datos["tarifa"])
        except (ErrorDatos, TypeError) as error:
            raise _error(ruta, f"tarifa inválida ({str(error).splitlines()[0][:150]})") from None
    if "capacidad_kvar" in datos:
        capacidades = datos["capacidad_kvar"]
        if not isinstance(capacidades, dict) or not all(_es_numero(v) and v > 0 for v in capacidades.values()):
            raise _error(ruta, "«capacidad_kvar» debe ser {punto: kvar mayor que cero}")
        salida["capacidad_kvar"] = {str(k): float(v) for k, v in capacidades.items()}
    if "horario_cerrado" in datos:
        horas = datos["horario_cerrado"]
        if not (
            isinstance(horas, list)
            and len(horas) == 2
            and all(_es_numero(h) and 0 <= h <= HORAS_DEL_DIA for h in horas)
        ):
            raise _error(ruta, "«horario_cerrado» debe ser [desde, hasta] en horas entre 0 y 24")
        salida["horario_cerrado"] = (float(horas[0]), float(horas[1]))
    return salida


def _calendario(ruta: Path, datos: dict) -> dict:
    salida: dict = {}
    if "feriados" in datos:
        feriados = datos["feriados"]
        if not isinstance(feriados, list) or not all(_es_fecha(f) for f in feriados):
            raise _error(ruta, "«feriados» debe ser una lista de fechas AAAA-MM-DD")
        salida["calendario"] = CalendarioPunta(feriados=tuple(feriados))
    if "lectura" in datos:
        lectura = datos["lectura"]
        if not isinstance(lectura, dict) or set(lectura) - set(OPCIONES_DE_LECTURA):
            raise _error(ruta, f"«lectura» debe ser un objeto con claves entre {', '.join(OPCIONES_DE_LECTURA)}")
        salida["lectura"] = dict(lectura)
    return salida


def _es_fecha(valor: object) -> bool:
    if not isinstance(valor, str):
        return False
    try:
        datetime.date.fromisoformat(valor)
    except ValueError:
        return False
    return len(valor) == len("2026-01-01")


def _escribir_traza_si_se_pidio(carpeta: Path | None, resultado, pregunta: str) -> None:
    """Una traza por análisis, con un nombre que no depende de nada que escriban el modelo o el usuario."""
    if carpeta is None:
        return
    nombre = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}.jsonl"
    with contextlib.suppress(OSError):  # no poder escribir la traza no debe tumbar el análisis
        escribir_traza(resultado, Path(carpeta) / nombre, pregunta=pregunta)


def construir_aplicacion(
    contexto: ContextoLocal | ContextoRecibos,
    cliente: ClienteLLM,
    revisor: ClienteLLM | None,
    nombre_modelo: str,
    host: str = HOST_POR_DEFECTO,
    puerto: int = PUERTO_POR_DEFECTO,
    max_correcciones: int = 1,
    carpeta_trazas: Path | str | None = None,
    dominio_publico: str | None = None,
) -> ThreadingHTTPServer:
    """Servidor listo para `serve_forever`: cada pregunta corre el agente con las herramientas del contexto.

    Un `dominio_publico` solo se admite con una grabación reproducida (sin datos que salgan a ningún modelo). Como esas
    respuestas no cuestan GPU, varios visitantes pueden preguntar a la vez sin que uno ocupe el único cupo.
    """
    if dominio_publico is not None and not isinstance(cliente, ClienteReproductor):
        raise ErrorDatos(
            "ERROR: un dominio público solo se admite con una grabación reproducida.\n"
            "WHY: con un modelo real un visitante cualquiera gastaría GPU y vería datos del local.\n"
            "FIX: arrancar con --demo --repetir RUTA, o quitar --dominio-publico."
        )
    max_simultaneos = MAX_SIMULTANEOS_PUBLICO if dominio_publico is not None else MAX_SIMULTANEOS
    registro = crear_registro(contexto)
    resumen = resumen_del_local(contexto)

    def ejecutar(pregunta, observador):
        resultado = analizar(
            cliente, registro, pregunta, revisor=revisor, max_correcciones=max_correcciones, observador=observador
        )
        _escribir_traza_si_se_pidio(Path(carpeta_trazas) if carpeta_trazas else None, resultado, pregunta)
        return resultado

    estado = {
        "modelo": nombre_modelo,
        "revisor": revisor is not None,
        "preguntas_sugeridas": list(
            PREGUNTAS_SUGERIDAS_RECIBOS if isinstance(contexto, ContextoRecibos) else PREGUNTAS_SUGERIDAS
        ),
    }
    return crear_servidor(
        GestorDeTrabajos(ejecutar, max_simultaneos=max_simultaneos),
        lambda: resumen,
        estado,
        host=host,
        puerto=puerto,
        dominio_publico=dominio_publico,
    )
