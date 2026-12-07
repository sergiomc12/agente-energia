"""La portada: cómo está el local antes de preguntar nada.

Sale de las mismas herramientas que usa el agente (sin el modelo), así que ninguna cifra de la portada puede diferir de
la que luego responda la conversación. Los textos de cada tarjeta los escribe el código a partir de sus resultados.
"""

import sys
import threading
from collections.abc import Callable, Mapping, Sequence

import pandas as pd

from agente_energia.agente.registro import Registro
from agente_energia.agente.salidas import una_linea
from agente_energia.formato import numero_es

CALCULANDO = {"estado": "calculando"}
NO_DISPONIBLE = {"estado": "no_disponible"}
PREGUNTA_MEDICION = "¿Hay problemas en las mediciones que deba corregir antes de confiar en las cifras?"
PREGUNTA_REACTIVA = "¿Cuánto pago de más por energía reactiva y cómo lo evito?"
PREGUNTA_AHORRO = "¿Dónde puedo ahorrar más energía en este local?"
PREGUNTA_PROYECCION = "¿Cuánto voy a consumir el próximo mes?"
TITULOS_DE_AHORRO = {
    "exceso_reactiva": "Energía reactiva de más",
    "desviacion_sostenida": "Consumo fuera de lo normal",
}
NIVEL_GRAVE = "grave"
NIVEL_AVISO = "aviso"


def _ejecutar(registro: Registro, nombre: str, argumentos: dict | None = None) -> dict:
    """El resultado de una herramienta, o vacío si el local no la tiene o falla: la portada muestra lo que haya."""
    if nombre not in registro.nombres:
        return {}
    resultado = registro.ejecutar(nombre, argumentos or {})
    return resultado.contenido if resultado.ok and resultado.contenido else {}


def _dia(fecha: str, exclusiva: bool = False) -> str:
    momento = pd.Timestamp(fecha)
    if exclusiva:  # el fin de un tramo es el instante siguiente al último día
        momento -= pd.Timedelta(minutes=1)
    return momento.strftime("%d/%m")


CAMPOS_DEL_PLANO = ("tablero", "cuelga_de", "potencia_instalada_kw", "proteccion_a", "factor_de_demanda_pct")


def _detalle_del_medidor(registro: Registro, nombre: str, meses: list[str]) -> dict:
    """Reparto en punta, días con datos y demanda máxima del medidor, tal como los dan sus herramientas."""
    por_mes = {f["mes"]: f for f in _ejecutar(registro, "energia_mensual", {"punto": nombre}).get("meses", [])}
    filas = [por_mes.get(mes, {}) for mes in meses]
    demanda = _ejecutar(registro, "demanda_maxima", {"punto": nombre})
    return {
        "kwh_en_punta": [f.get("kwh_en_punta") for f in filas],
        "kwh_fuera_de_punta": [f.get("kwh_fuera_de_punta") for f in filas],
        "pct_en_punta": [f.get("pct_en_punta") for f in filas],
        "dias_con_datos": [f.get("dias_con_datos") for f in filas],
        "demanda_maxima": (
            {"kw": demanda["demanda_maxima_kw"], "cuando": demanda.get("intervalo_termina")}
            if demanda.get("demanda_maxima_kw") is not None
            else None
        ),
    }


def _filas_del_plano(topologia: dict) -> dict[str, dict]:
    """Los datos de diseño de cada tablero del plano que tiene medidor, por el nombre del medidor."""
    filas: dict[str, dict] = {}
    for fila in topologia.get("tableros") or []:
        if fila.get("punto_de_medicion"):
            filas.setdefault(una_linea(fila["punto_de_medicion"]), {c: fila.get(c) for c in CAMPOS_DEL_PLANO})
    return filas


def _plano(topologia: dict) -> dict | None:
    if not topologia.get("tableros"):
        return None
    return {
        "origen": topologia.get("origen"),
        "bancos_condensadores": topologia.get("bancos_condensadores") or [],
        "relaciones_tc_primario_a": topologia.get("relaciones_tc_primario_a") or [],
        "tableros_en_el_plano": topologia.get("total_tableros"),
        "tableros_sin_medidor": len(topologia.get("sin_pareja_en_el_plano") or []),
    }


def _medidores(
    registro: Registro, mensual: list, principales: Sequence[str], jerarquia: Mapping, topologia: dict
) -> list[dict]:
    nombres = list(mensual[0]["kwh_por_punto"])
    meses = [mes["mes"] for mes in mensual]
    del_plano = _filas_del_plano(topologia)
    padre_de = {hijo: padre for padre, hijos in jerarquia.items() for hijo in hijos}
    en_unifilar = set(jerarquia) | set(padre_de) | set(principales)
    medidores = []
    for nombre in nombres:
        medidor = {
            "nombre": nombre,
            "padre": padre_de.get(nombre),
            "principal": nombre in principales,
            "en_unifilar": nombre in en_unifilar,
            "kwh": [mes["kwh_por_punto"].get(nombre) for mes in mensual],
            **_detalle_del_medidor(registro, nombre, meses),
            "plano": del_plano.get(una_linea(nombre)),
        }
        medidores.append(medidor)
    return medidores


def _tarjeta_de_medicion(cruces: list) -> dict | None:
    if not cruces:
        return None
    cruce = cruces[0]
    return {
        "tipo": "medicion",
        "punto": cruce["punto"],
        "titulo": "Un general mide menos que sus tableros",
        "cifra": f"{numero_es(cruce['el_general_marca_de_menos_pct'], 1)} %",
        "detalle": (
            f"«{cruce['punto']}» registra {numero_es(cruce['kwh_del_general'])} kWh y lo que cuelga de él suma "
            f"{numero_es(cruce['kwh_de_sus_submedidores'])} kWh. Hay que revisarlo antes de confiar en esa cifra."
        ),
        "pregunta": PREGUNTA_MEDICION,
    }


def _tarjeta_de_ahorro(priorizadas: dict) -> dict | None:
    acciones = priorizadas.get("acciones") or []
    if not acciones:
        return None
    accion = acciones[0]
    anual, evento = accion.get("ahorro_soles_anio"), accion.get("ahorro_soles_evento")
    if anual:
        cifra, alcance = f"S/ {numero_es(anual['con_igv'])}", "al año con IGV, si se repite"
    elif evento:
        cifra, alcance = f"S/ {numero_es(evento['con_igv'])}", "con IGV en el periodo analizado"
    elif priorizadas.get("sin_tarifa"):
        cifra, alcance = "Sin tarifa", "no se puede valorar en soles"
    else:
        cifra, alcance = "Sin monto", "esta acción no tiene un ahorro calculado en soles"
    reactiva = accion.get("tipo") == "exceso_reactiva"
    return {
        "tipo": "ahorro",
        "punto": accion["punto"],
        "titulo": TITULOS_DE_AHORRO.get(accion.get("tipo"), "Lo que más conviene atender"),
        "cifra": cifra,
        "alcance": alcance,
        "detalle": accion["que_hacer"],
        "confianza": accion.get("confianza"),
        "pregunta": PREGUNTA_REACTIVA if reactiva else PREGUNTA_AHORRO,
    }


def _tarjeta_de_anomalia(hallazgos: list, priorizadas: dict) -> dict | None:
    graves = [h for h in hallazgos if h.get("severidad") == "alta"] or hallazgos
    if not graves:
        return None
    hallazgo = graves[0]
    punto, evidencia = hallazgo["punto"], hallazgo.get("evidencia") or {}
    desde, hasta = _dia(hallazgo["inicio"]), _dia(hallazgo["fin"], exclusiva=True)
    tarjeta = {
        "tipo": "anomalia",
        "punto": punto,
        "titulo": "Consumo fuera de lo normal",
        "cifra": f"{desde} – {hasta}",
        "detalle": hallazgo["explicacion"],
        "pregunta": f"¿Qué pasó en «{punto}» entre el {desde} y el {hasta}?",
    }
    if all(evidencia.get(clave) is not None for clave in ("desviacion_pct", "kwh_dia_normal", "kwh_dia_observado")):
        signo = "+" if evidencia.get("sentido") != "bajo" else "−"
        tarjeta["cifra"] = f"{signo}{numero_es(abs(evidencia['desviacion_pct']))} %"
        tarjeta["detalle"] = (
            f"«{punto}», del {desde} al {hasta}: {numero_es(evidencia['kwh_dia_observado'])} kWh por día frente a "
            f"{numero_es(evidencia['kwh_dia_normal'])} de un día normal."
        )
    for accion in priorizadas.get("acciones") or []:
        # las acciones traen el nombre en una sola línea; el hallazgo, tal como viene en los datos
        mismo_hecho = una_linea(accion["punto"]) == una_linea(punto) and accion.get("inicio") == hallazgo["inicio"]
        if mismo_hecho and accion.get("ahorro_soles_evento"):
            tarjeta["alcance"] = f"S/ {numero_es(accion['ahorro_soles_evento']['con_igv'])} con IGV en ese tramo"
            break
    return tarjeta


def _tarjeta_de_proyeccion(proyeccion: dict) -> dict | None:
    medidores = [m for m in proyeccion.get("medidores") or [] if m.get("kwh_proyectado") is not None]
    if not medidores:
        return None
    primero = medidores[0]
    resto = "; ".join(f"{m['punto']}: {numero_es(m['kwh_proyectado'])} kWh" for m in medidores[1:])
    if primero.get("kwh_minimo_estimado") is None:
        detalle = f"«{primero['punto']}»: sin rango, no hay meses anteriores con los que medir el error."
    else:
        detalle = f"«{primero['punto']}», entre {numero_es(primero['kwh_minimo_estimado'])} y "
        detalle += f"{numero_es(primero['kwh_maximo_estimado'])} kWh."
    detalle += (f" {primero['advertencia']}" if primero.get("advertencia") else "") + (f" {resto}." if resto else "")
    return {
        "tipo": "proyeccion",
        "punto": primero["punto"],
        "titulo": f"Estimado para {proyeccion.get('mes_proyectado_es') or proyeccion['mes_proyectado']}",
        "cifra": f"{numero_es(primero['kwh_proyectado'])} kWh",
        "alcance": "estimación, no es una garantía",
        "detalle": detalle,
        "pregunta": PREGUNTA_PROYECCION,
    }


def _alertas(cruces: list, hallazgos: list) -> dict:
    alertas = {}
    for hallazgo in hallazgos:
        if hallazgo.get("severidad") == "alta" and hallazgo["punto"] not in alertas:
            desde, hasta = _dia(hallazgo["inicio"]), _dia(hallazgo["fin"], exclusiva=True)
            alertas[hallazgo["punto"]] = {"nivel": NIVEL_AVISO, "texto": f"Fuera de lo normal del {desde} al {hasta}."}
    for cruce in cruces:  # una medición que no cuadra pesa más que cualquier consumo raro
        texto = f"Mide {numero_es(cruce['el_general_marca_de_menos_pct'], 1)} % menos que lo que cuelga de él."
        alertas[cruce["punto"]] = {"nivel": NIVEL_GRAVE, "texto": texto}
    return alertas


def _proyeccion(proyeccion: dict, nombres: Sequence[str]) -> dict | None:
    if not proyeccion.get("medidores"):
        return None
    en_los_datos = {una_linea(nombre): nombre for nombre in nombres}
    return {
        "mes": proyeccion["mes_proyectado"],
        "medidores": [
            {
                "nombre": en_los_datos.get(una_linea(m["punto"]), m["punto"]),
                "kwh": m["kwh_proyectado"],
                "minimo": m.get("kwh_minimo_estimado"),
                "maximo": m.get("kwh_maximo_estimado"),
            }
            for m in proyeccion["medidores"]
            if m.get("kwh_proyectado") is not None
        ],
    }


def construir_panorama(registro: Registro, resumen: Mapping, jerarquia: Mapping | None) -> dict:
    mensual = _ejecutar(registro, "energia_mensual").get("meses")
    if not mensual:
        return NO_DISPONIBLE
    anomalias = _ejecutar(registro, "detectar_anomalias")
    priorizadas = _ejecutar(registro, "priorizar_acciones")
    proyeccion = _ejecutar(registro, "proyectar_consumo")
    cruces = anomalias.get("inconsistencias_entre_medidores") or []
    hallazgos = anomalias.get("hallazgos") or []
    tarjetas = (
        _tarjeta_de_medicion(cruces),
        _tarjeta_de_ahorro(priorizadas),
        _tarjeta_de_anomalia(hallazgos, priorizadas),
        _tarjeta_de_proyeccion(proyeccion),
    )
    principales = resumen.get("medidores_principales") or []
    topologia = _ejecutar(registro, "topologia_del_local")
    return {
        "estado": "listo",
        "meses": [mes["mes"] for mes in mensual],
        "medidores": _medidores(registro, mensual, principales, jerarquia or {}, topologia),
        "plano": _plano(topologia),
        "hallazgos": [t for t in tarjetas if t],
        "alertas": _alertas(cruces, hallazgos),
        "proyeccion": _proyeccion(proyeccion, list(mensual[0]["kwh_por_punto"])),
    }


class Panorama:
    """Calcula la portada una sola vez y en segundo plano: con un año de datos tarda y la página no debe esperar."""

    def __init__(self, calcular: Callable[[], dict]):
        self._calcular = calcular
        self._cerrojo = threading.Lock()
        self._resultado: dict | None = None
        self._en_marcha = False

    def __call__(self) -> dict:
        with self._cerrojo:
            if self._resultado is not None:
                return self._resultado
            if not self._en_marcha:
                self._en_marcha = True
                threading.Thread(target=self._correr, daemon=True).start()
        return CALCULANDO

    def _correr(self) -> None:
        try:
            resultado = self._calcular()
        except Exception as error:  # la portada es un extra: si falla, la conversación sigue funcionando
            print(
                f"ERROR: no se pudo armar la portada ({type(error).__name__}: {error}).\n"
                "WHY: alguna herramienta devolvió algo que la portada no esperaba.\n"
                "FIX: la página funciona sin portada; correr tests/test_web_panorama.py con esos datos.",
                file=sys.stderr,
            )
            resultado = NO_DISPONIBLE
        with self._cerrojo:
            self._resultado = resultado
