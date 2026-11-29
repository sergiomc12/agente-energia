"""Textos y hallazgos de los detectores de contador plano y desviación sostenida.

Las explicaciones están en español claro para un gerente no técnico, con las cifras formateadas como se leen en
español (punto de miles, coma decimal). Las constantes de severidad son relativas a la energía normal del propio
punto, nunca kW absolutos.
"""

import pandas as pd

from agente_energia.herramientas.anomalias_contador import CorridaPlana, TramoSostenido
from agente_energia.herramientas.anomalias_perfil import BASE_MINIMA_KWH_DIA
from agente_energia.modelos import Hallazgo, Severidad

DURACION_PLANO_MEDIA_H = 1.0  # contador plano: desde 1 h es severidad media y desde 12 h alta
DURACION_PLANO_ALTA_H = 12.0
SOSTENIDA_ALTA_REL = 0.5  # tramo sostenido: la mitad de más o de menos durante al menos 3 días es severidad alta
SOSTENIDA_ALTA_DIAS_TRAMO = 3
SOSTENIDA_ALTA_DIAS_EQUIVALENTES = 3.0  # o tres días de energía normal en juego
SOSTENIDA_MEDIA_REL = 0.25
SOSTENIDA_MEDIA_DIAS_EQUIVALENTES = 1.0


def texto_num(valor: float, decimales: int = 0) -> str:
    """12345.6 -> «12.346» (punto de miles y coma decimal, como se lee en español)."""
    texto = f"{valor:,.{decimales}f}"
    return texto.replace(",", "\0").replace(".", ",").replace("\0", ".")


def texto_dia(t: pd.Timestamp) -> str:
    return t.strftime("%d/%m/%Y")


def texto_cuando(inicio: pd.Timestamp, fin: pd.Timestamp) -> str:
    if inicio.date() == fin.date():
        return f"el {texto_dia(inicio)}, de {inicio:%H:%M} a {fin:%H:%M}"
    if fin == inicio.normalize() + pd.Timedelta(days=1):
        return f"el {texto_dia(inicio)}, de {inicio:%H:%M} a 24:00"
    return f"del {texto_dia(inicio)} {inicio:%H:%M} al {texto_dia(fin)} {fin:%H:%M}"


def _severidad_plano(c: CorridaPlana) -> Severidad:
    nivel = 0 if c.duracion_h < DURACION_PLANO_MEDIA_H else (1 if c.duracion_h < DURACION_PLANO_ALTA_H else 2)
    nivel += 1 if c.recuperado == "no" else 0
    return ("baja", "media", "alta", "alta")[nivel]


def _explicar_plano(c: CorridaPlana) -> str:
    cierre = {
        "si": "Al reanudarse, el contador se puso al día, así que la energía total no se perdió.",
        "no": "Al reanudarse, el contador NO recuperó esa energía: se perdió del registro.",
        "no_determinable": "No hay lecturas posteriores para saber si el contador recuperó esa energía.",
    }[c.recuperado]
    return (
        f"El contador de energía de «{c.punto}» no avanzó durante {texto_num(c.duracion_h, 1)} h "
        f"({texto_cuando(c.inicio, c.fin)}) aunque la potencia indicaba carga "
        f"(unos {texto_num(c.potencia_media_kw)} kW): "
        f"unos {texto_num(c.kwh_no_registrados)} kWh no se registraron en ese momento. {cierre} "
        "Conviene revisar el medidor o su comunicación: con el contador congelado no se pueden facturar ni "
        "comparar los consumos de ese tramo."
    )


def hallazgo_plano(c: CorridaPlana) -> Hallazgo:
    evidencia: dict[str, float | int | str] = {
        "exceso_kwh": 0.0,
        "exceso_kw_max": 0.0,
        "duracion_h": round(c.duracion_h, 2),
        "kwh_en_punta": 0.0,
        "base_kw": 0.0,  # el contador implica 0 kW durante el tramo
        "observado_kw": round(c.potencia_media_kw, 2),
        "kwh_no_registrados": round(c.kwh_no_registrados, 2),
        "recuperado_al_reanudar": c.recuperado,
    }
    if c.salto_al_reanudar_kwh is not None:
        evidencia["kwh_salto_al_reanudar"] = round(c.salto_al_reanudar_kwh, 2)
    return Hallazgo(
        tipo="contador_plano",
        punto=c.punto,
        severidad=_severidad_plano(c),
        explicacion=_explicar_plano(c),
        evidencia=evidencia,
        inicio=c.inicio,
        fin=c.fin,
    )


def _base_casi_nula(t: TramoSostenido) -> bool:
    return t.kwh_dia_normal < BASE_MINIMA_KWH_DIA


def _severidad_sostenida(t: TramoSostenido) -> Severidad:
    if _base_casi_nula(t):  # contra una base casi nula no hay razón que medir: ni alta ni baja, a revisar
        return "media"
    relativa = abs(t.kwh_dia_observado - t.kwh_dia_normal) / t.kwh_dia_normal
    dias_equivalentes = max(t.exceso_kwh, t.deficit_kwh) / t.kwh_dia_normal
    if (relativa >= SOSTENIDA_ALTA_REL and t.dias >= SOSTENIDA_ALTA_DIAS_TRAMO) or (
        dias_equivalentes >= SOSTENIDA_ALTA_DIAS_EQUIVALENTES
    ):
        return "alta"
    if relativa >= SOSTENIDA_MEDIA_REL or dias_equivalentes >= SOSTENIDA_MEDIA_DIAS_EQUIVALENTES:
        return "media"
    return "baja"


def _explicar_sostenida(t: TramoSostenido) -> str:
    periodo = f"Del {t.inicio:%d/%m/%Y} al {(t.fin - pd.Timedelta(days=1)):%d/%m/%Y} ({t.dias} días con desviación)"
    if _base_casi_nula(t):
        cifras = (
            f"{texto_num(t.kwh_dia_observado)} kWh por día frente a una base casi nula (menos de "
            f"{texto_num(BASE_MINIMA_KWH_DIA, 1)} kWh por día)"
        )
        porcentaje = ""
    else:
        cifras = (
            f"{texto_num(t.kwh_dia_observado)} kWh por día frente a {texto_num(t.kwh_dia_normal)} kWh de un día normal"
        )
        cambio = 100 * (t.kwh_dia_observado - t.kwh_dia_normal) / t.kwh_dia_normal
        porcentaje = f" ({'+' if cambio > 0 else ''}{texto_num(cambio)} %)"
    if t.sentido == "alto":
        return (
            f"{periodo} «{t.punto}» consumió en promedio {cifras}{porcentaje}: unos {texto_num(t.exceso_kwh)} "
            "kWh de más en total. Conviene revisar qué cambió: equipos encendidos fuera de turno, horarios o ajustes."
        )
    return (
        f"{periodo} «{t.punto}» consumió en promedio {cifras}{porcentaje}: unos {texto_num(t.deficit_kwh)} kWh "
        "menos de lo habitual. Puede ser un equipo detenido o fuera de servicio; verificar si fue intencional."
    )


def hallazgo_sostenida(t: TramoSostenido) -> Hallazgo:
    evidencia: dict[str, float | int | str] = {
        "exceso_kwh": round(t.exceso_kwh, 2),
        "exceso_kw_max": round(t.exceso_kw_max, 2),
        "duracion_h": round((t.fin - t.inicio).total_seconds() / 3600, 2),
        "kwh_en_punta": round(t.kwh_en_punta, 2),
        "z_robusto": round(t.z_robusto, 2),
        "base_kw": round(t.kwh_dia_normal / 24, 2),
        "observado_kw": round(t.kwh_dia_observado / 24, 2),
        "kwh_dia_normal": round(t.kwh_dia_normal, 2),
        "kwh_dia_observado": round(t.kwh_dia_observado, 2),
        "deficit_kwh": round(t.deficit_kwh, 2),
        "dias": t.dias,
        "dias_tramo": t.dias_tramo,
        "sentido": t.sentido,
    }
    if not _base_casi_nula(t):
        evidencia["desviacion_pct"] = round(100 * (t.kwh_dia_observado - t.kwh_dia_normal) / t.kwh_dia_normal, 1)
    return Hallazgo(
        tipo="desviacion_sostenida",
        punto=t.punto,
        severidad=_severidad_sostenida(t),
        explicacion=_explicar_sostenida(t),
        evidencia=evidencia,
        inicio=t.inicio,
        fin=t.fin,
    )
