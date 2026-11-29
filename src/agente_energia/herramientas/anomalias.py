"""Detección de anomalías contra la base de cada punto: consumo nocturno, pico en hora punta, contador plano y
desviación sostenida.

Ningún detector usa un umbral fijo en kW: cada punto se mide contra SU propia base (mediana y MAD robustos de los
demás días de su mismo tipo de día, por hora del día). Con menos de `min_dias_base` (7) días de un tipo no hay base:
se devuelve vacío para esos días y se AVISA (`AvisoAnomalias`), nunca se adivina; igual con un punto sin lecturas, sin
consumo o con la cadencia demasiado lenta. Las lecturas ausentes (huecos, falsos ceros ya marcados como NaN por el
cargador) no cuentan ni como consumo ni como ahorro, y los días de los bordes de los datos, a medias, no se evalúan.

Un hecho que ocurre aguas abajo se ve también en los medidores de aguas arriba (un chiller encendido de madrugada
sube al medidor general que lo contiene): se informa en cada punto donde se mide; reconciliar la jerarquía (¿es el
mismo hecho?) es trabajo del unifilar, no de este módulo.

Contrato de `Hallazgo.evidencia` (lo lee `ahorro.py`); todas las energías en kWh y las potencias en kW:
- `exceso_kwh`: energía sobre la base en todo el evento (0 si el hallazgo no es un exceso: contador plano o
  desviación «bajo»).
- `exceso_kw_max`: mayor exceso de potencia sobre la base (en `desviacion_sostenida`, el mayor entre el exceso diario
  como potencia media y el de los excesos de horas que el tramo absorbió).
- `duracion_h`: duración del evento en horas (si el mismo patrón se repite en días cercanos, la suma de sus rachas:
  `eventos` dice cuántas y `inicio`/`fin` abarcan de la primera a la última; en `desviacion_sostenida`, el tramo).
- `kwh_en_punta`: parte del exceso que cayó en hora punta (según el calendario dado).
- `z_robusto`: desviaciones robustas (distancia a la mediana entre 1,4826 * MAD, con un piso) en su punto más alto;
  no aplica al contador plano.
- `base_kw` y `observado_kw`: potencia media normal y observada durante el evento (en el contador plano, 0 es lo que
  implica el contador y el observado es la potencia que indicaban las lecturas).
`inicio` y `fin` son marcas de tiempo reales. Claves propias: `consumo_nocturno` y `pico_hora_punta`: `eventos` (cuántas
rachas forman el patrón); `contador_plano`: `kwh_no_registrados`, `recuperado_al_reanudar` («si», «no» o
«no_determinable») y `kwh_salto_al_reanudar`; `desviacion_sostenida`: `sentido` («alto» o «bajo»), `dias`,
`dias_tramo`, `kwh_dia_normal`, `kwh_dia_observado`, `deficit_kwh`, `eventos_absorbidos` (si el tramo incluyó excesos
de horas) y `desviacion_pct` (ausente si la base es casi nula: el porcentaje no tendría sentido).
"""

import math
import warnings
from dataclasses import dataclass
from typing import NamedTuple

import numpy as np
import pandas as pd

from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.anomalias_contador import (
    MAX_SALTO_ENTRE_DIAS,
    corridas_planas,
    energia_diaria,
    tramos_sostenidos,
)
from agente_energia.herramientas.anomalias_perfil import (
    FACTOR_RUIDO_TIPICO,
    MIN_DIAS_BASE,
    VECINOS_SIGMA,
    AvisoAnomalias,
    Base,
    Perfil,
    aviso_de_calendario,
    avisos_de_base_insuficiente,
    base_robusta,
    construir_perfil,
    exigir_en_rango,
    exigir_horario_cerrado,
    exigir_parametros,
    exigir_tabla,
    inferir_horario_cerrado,
    mascara_de_horario,
    nanmedia,
    nanmediana,
    sin_horas_de_borde,
    tramos_consecutivos,
)
from agente_energia.herramientas.anomalias_textos import (
    hallazgo_plano,
    hallazgo_sostenida,
    texto_cuando,
    texto_dia,
    texto_num,
)
from agente_energia.herramientas.energia import CALENDARIO_2026, CalendarioPunta, es_hora_punta
from agente_energia.modelos import Hallazgo, Severidad

UMBRAL_Z = 5.0  # desviaciones robustas sobre la base de un tramo de 15 min para llamarlo anómalo
UMBRAL_Z_SOSTENIDA = 3.5  # igual, para la energía de un día (hay mucho menos ruido que en un tramo de 15 min)
DESVIACION_RELATIVA_MINIMA = 0.15  # y un día debe apartarse al menos 15 % de su energía normal
DURACION_NOCTURNO_MIN = 30
DURACION_PICO_MIN = 15  # la demanda facturada se mide en intervalos de 15 min: un solo intervalo ya cuenta
HUECOS_TOLERADOS = 1  # un tramo suelto bajo el umbral no parte un evento en dos
MIN_DIAS_TRAMO = 2
CARGA_MINIMA = 0.05  # contador plano: la potencia debe pasar del 5 % de la potencia alta (p95) del punto
RESOLUCIONES_MINIMAS = 20  # contador plano: la energía no contada debe ser al menos 20 pasos del contador
DURACION_PLANO_MIN = 30
UMBRAL_ALTA_REL = 0.5  # exceso de potencia / potencia alta del punto
UMBRAL_MEDIA_REL = 0.2
UMBRAL_ALTA_DIAS = 0.5  # exceso de energía / energía de un día típico del punto
UMBRAL_MEDIA_DIAS = 0.1
CARGA_MINIMA_RANGO = (0.001, 1.0)
COLUMNAS_CORRIENTE_TENSION = ("i_r", "i_s", "i_t", "v_rs", "v_st", "v_rt")
ORDEN_SEVERIDAD: dict[str, int] = {"alta": 0, "media": 1, "baja": 2}
TIPOS_DE_EXCESO = ("consumo_nocturno", "pico_hora_punta")
TIPOS_QUE_DEPENDEN_DE_LA_MEDICION = (*TIPOS_DE_EXCESO, "desviacion_sostenida")


@dataclass(frozen=True)
class ResultadoAnomalias:
    hallazgos: tuple[Hallazgo, ...]
    avisos: tuple[str, ...]  # lo que no se pudo determinar y por qué
    horario_cerrado: tuple[float, float] | None  # (desde, hasta) en horas, dado o inferido; None si no se pudo
    puntos_no_determinables: tuple[str, ...]  # puntos que algún detector no pudo evaluar


class _Salida(NamedTuple):
    hallazgos: list[Hallazgo]
    avisos: list[str]
    omitidos: list[str]


class _SalidaEventos(NamedTuple):
    eventos: list["_Evento"]
    avisos: list[str]
    omitidos: list[str]


@dataclass(frozen=True)
class _Contexto:
    perfiles: tuple[Perfil, ...]
    bases: dict[str, Base]
    avisos: tuple[str, ...]
    omitidos: tuple[str, ...]
    min_dias_base: int
    calendario: CalendarioPunta

    @property
    def por_punto(self) -> dict[str, Perfil]:
        return {p.punto: p for p in self.perfiles}


# --- formato en español ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Evento:
    """Una racha de tramos sobre la base, con sus medidas; varios con el mismo patrón forman un solo hallazgo."""

    tipo: str
    punto: str
    inicio: pd.Timestamp
    fin: pd.Timestamp
    medidas: dict[str, float]


def _minuto_del_dia(t: pd.Timestamp) -> int:
    return t.hour * 60 + t.minute


def _franja(eventos: list[_Evento]) -> str:
    """La franja horaria típica (mediana de las horas de inicio, en tiempo circular, y de las duraciones)."""
    referencia = _minuto_del_dia(eventos[0].inicio)
    desfases = [((_minuto_del_dia(e.inicio) - referencia + 720) % 1440) - 720 for e in eventos]
    inicio = (referencia + float(np.median(desfases))) % 1440
    duracion = float(np.median([(e.fin - e.inicio).total_seconds() / 60 for e in eventos]))
    fin = (inicio + duracion) % 1440
    return f"de {int(inicio // 60):02d}:{int(inicio % 60):02d} a {int(fin // 60):02d}:{int(fin % 60):02d}"


def _explicar_exceso(tipo: str, punto: str, eventos: list[_Evento], m: dict) -> str:
    inicio, fin = eventos[0].inicio, eventos[-1].fin
    repeticiones = len(eventos)
    cuando = (
        texto_cuando(inicio, fin)
        if repeticiones == 1
        else (
            f"se repitió {repeticiones} veces entre el {texto_dia(inicio)} y el {texto_dia(fin)}, "
            f"normalmente {_franja(eventos)}"
        )
    )
    duracion = texto_num(m["duracion_h"], 1)
    en_total = " en total" if repeticiones > 1 else ""
    comun = (
        f"usó en promedio {texto_num(m['observado_kw'])} kW cuando lo normal en ese horario es "
        f"{texto_num(m['base_kw'])} kW (hasta {texto_num(m['exceso_kw_max'])} kW de más), "
        f"unos {texto_num(m['exceso_kwh'])} kWh de más{en_total}."
    )
    if tipo == "consumo_nocturno":
        return (
            f"«{punto}» consumió fuera del horario normal: {cuando} ({duracion} h) {comun} "
            "Conviene revisar si un equipo quedó encendido por error o con el horario mal programado."
        )
    return (
        f"«{punto}» subió en hora punta: {cuando} ({duracion} h) {comun} Ese tramo del día es el más caro y su "
        f"demanda máxima pesa en la factura ({texto_num(m['kwh_en_punta'])} kWh de ese exceso cayeron en punta): "
        "conviene revisar qué equipo arrancó y si se puede escalonar."
    )


# --- eventos sobre el perfil (consumo nocturno y pico en hora punta) ------------------------------


def _kwh_dia_tipico(perfil: Perfil) -> float:
    tipico = float(nanmediana(nanmedia(perfil.matriz, axis=1), axis=0)) * 24
    return tipico if tipico > 0 else perfil.escala_kw * 12


def _severidad_exceso(m: dict, perfil: Perfil) -> Severidad:
    relativo = m["exceso_kw_max"] / perfil.escala_kw
    dias = m["exceso_kwh"] / _kwh_dia_tipico(perfil)
    if relativo >= UMBRAL_ALTA_REL or dias >= UMBRAL_ALTA_DIAS:
        return "alta"
    if relativo >= UMBRAL_MEDIA_REL or dias >= UMBRAL_MEDIA_DIAS:
        return "media"
    return "baja"


def _medidas_del_evento(perfil: Perfil, base: Base, z: np.ndarray, en_punta: np.ndarray, i0: int, i1: int) -> dict:
    corte = slice(i0, i1 + 1)
    observado = perfil.matriz.ravel()[corte]
    normal = base.mediana.ravel()[corte]
    exceso = np.clip(observado - normal, 0.0, None)
    horas = perfil.ancho_min / 60
    return {
        "exceso_kwh": float(np.nansum(exceso) * horas),
        "exceso_kw_max": float(np.nanmax(exceso)),
        "duracion_h": (i1 - i0 + 1) * horas,
        "kwh_en_punta": float(np.nansum(exceso[en_punta[corte]]) * horas),
        "z_robusto": float(np.nanmax(z[corte])),
        "base_kw": float(np.nanmean(normal)),
        "observado_kw": float(np.nanmean(observado)),
    }


def _misma_franja(a: _Evento, b: _Evento) -> bool:
    """Si dos eventos ocupan horas del día que se solapan; el día es un ciclo (23:30-02:30 se parece a 00:30-02:30)."""
    inicio_a, inicio_b = _minuto_del_dia(a.inicio), _minuto_del_dia(b.inicio)
    largo_a = (a.fin - a.inicio).total_seconds() / 60
    largo_b = (b.fin - b.inicio).total_seconds() / 60
    return any(
        inicio_a < inicio_b + desfase + largo_b and inicio_b + desfase < inicio_a + largo_a
        for desfase in (-1440, 0, 1440)
    )


def _agrupar_recurrentes(eventos: list[_Evento]) -> list[list[_Evento]]:
    """Une los eventos de un punto que se repiten en días cercanos a la misma hora: una causa, un hallazgo.

    Dos eventos son del mismo patrón si empiezan con a lo sumo `MAX_SALTO_ENTRE_DIAS` días de diferencia y sus
    franjas horarias se solapan. Sin esto, un alumbrado encendido de madrugada durante semanas daría un hallazgo
    por noche.
    """
    grupos: list[list[_Evento]] = []
    for evento in sorted(eventos, key=lambda e: e.inicio):
        for grupo in reversed(grupos):
            dias = (evento.inicio.normalize() - grupo[-1].inicio.normalize()).days
            if dias <= MAX_SALTO_ENTRE_DIAS and _misma_franja(grupo[-1], evento):
                grupo.append(evento)
                break
        else:
            grupos.append([evento])
    return grupos


def _medidas_del_grupo(eventos: list[_Evento]) -> dict:
    horas = np.array([e.medidas["duracion_h"] for e in eventos])

    def ponderada(clave: str) -> float:
        return float(np.average([e.medidas[clave] for e in eventos], weights=horas))

    return {
        "exceso_kwh": sum(e.medidas["exceso_kwh"] for e in eventos),
        "exceso_kw_max": max(e.medidas["exceso_kw_max"] for e in eventos),
        "duracion_h": float(horas.sum()),
        "kwh_en_punta": sum(e.medidas["kwh_en_punta"] for e in eventos),
        "z_robusto": max(e.medidas["z_robusto"] for e in eventos),
        "base_kw": ponderada("base_kw"),
        "observado_kw": ponderada("observado_kw"),
    }


def _hallazgo_de_grupo(tipo: str, perfil: Perfil, eventos: list[_Evento]) -> Hallazgo:
    medidas = _medidas_del_grupo(eventos)
    evidencia: dict[str, float | int | str] = {clave: round(valor, 2) for clave, valor in medidas.items()}
    evidencia["eventos"] = len(eventos)
    return Hallazgo(
        tipo=tipo,
        punto=perfil.punto,
        severidad=_severidad_exceso(medidas, perfil),
        explicacion=_explicar_exceso(tipo, perfil.punto, eventos, medidas),
        evidencia=evidencia,
        inicio=eventos[0].inicio,
        fin=eventos[-1].fin,
    )


def _eventos_crudos(
    tipo: str,
    perfil: Perfil,
    base: Base,
    ventana: np.ndarray,
    calendario: CalendarioPunta,
    umbral_z: float,
    duracion_minima_min: float,
) -> list[_Evento]:
    """Cada racha de tramos de la ventana que pasa `umbral_z` sigmas robustas sobre la base, sin agrupar."""
    with np.errstate(invalid="ignore", divide="ignore"):
        z = (perfil.matriz.ravel() - base.mediana.ravel()) / base.sigma.ravel()
        marcados = ventana & (z >= umbral_z)
    rachas = tramos_consecutivos(marcados, math.ceil(duracion_minima_min / perfil.ancho_min), HUECOS_TOLERADOS)
    if not rachas:
        return []
    marcas = perfil.marcas()
    en_punta = es_hora_punta(marcas, calendario)
    ancho = pd.Timedelta(minutes=perfil.ancho_min)
    return [
        _Evento(
            tipo,
            perfil.punto,
            marcas[i0],
            marcas[i1] + ancho,
            _medidas_del_evento(perfil, base, z, en_punta, i0, i1),
        )
        for i0, i1 in rachas
    ]


def _hallazgos_de_eventos(eventos: list[_Evento], perfiles: dict[str, Perfil]) -> list[Hallazgo]:
    """Un hallazgo por patrón: los eventos de un mismo tipo y punto que se repiten en días cercanos se unen."""
    por_clave: dict[tuple[str, str], list[_Evento]] = {}
    for evento in eventos:
        por_clave.setdefault((evento.tipo, evento.punto), []).append(evento)
    return [
        _hallazgo_de_grupo(tipo, perfiles[punto], grupo)
        for (tipo, punto), propios in por_clave.items()
        for grupo in _agrupar_recurrentes(propios)
    ]


def _base_del_perfil(perfil: Perfil, min_dias_base: int) -> Base:
    return base_robusta(
        perfil.matriz,
        perfil.tipos,
        min_dias_base,
        perfil.piso_sigma_kw(),
        vecinos=VECINOS_SIGMA,
        factor_ruido=FACTOR_RUIDO_TIPICO,
    )


def _contexto(df: pd.DataFrame, calendario: CalendarioPunta, min_dias_base: int, con_bases: bool) -> _Contexto:
    """Perfiles de todos los puntos (y, si se piden, sus bases) con los avisos de lo que no se pudo evaluar."""
    perfiles, bases, avisos, omitidos = [], {}, [], []
    insuficientes: dict[str, dict[str, int]] = {}
    for punto, grupo in df.groupby("punto", sort=True):
        perfil, motivo = construir_perfil(str(punto), grupo, calendario)
        if perfil is None:
            if con_bases:  # sin perfil la desviación sostenida aún puede usar el contador
                avisos.append(str(motivo))
                omitidos.append(str(punto))
            continue
        perfiles.append(perfil)
        if not con_bases:
            continue
        if not perfil.con_carga:
            avisos.append(
                f"El punto {perfil.punto!r} no registra consumo (potencia nula en todo el periodo): no determinable."
            )
            omitidos.append(perfil.punto)
            continue
        bases[perfil.punto] = _base_del_perfil(perfil, min_dias_base)
        if bases[perfil.punto].dias_por_tipo_insuficiente:
            insuficientes[perfil.punto] = bases[perfil.punto].dias_por_tipo_insuficiente
        if np.isnan(bases[perfil.punto].mediana).all():
            omitidos.append(perfil.punto)
    avisos += avisos_de_base_insuficiente(insuficientes, min_dias_base)
    if perfiles:
        aviso = aviso_de_calendario(min(p.dias[0] for p in perfiles), max(p.dias[-1] for p in perfiles), calendario)
        avisos += [aviso] if aviso else []
    return _Contexto(tuple(perfiles), bases, tuple(avisos), tuple(dict.fromkeys(omitidos)), min_dias_base, calendario)


def _nocturno(
    ctx: _Contexto, horario: tuple[float, float] | None, umbral_z: float, duracion_minima_min: float
) -> tuple[_SalidaEventos, tuple[float, float] | None]:
    avisos = list(ctx.avisos)
    evaluado = horario
    if horario is None:
        horario, motivo = inferir_horario_cerrado(list(ctx.perfiles), ctx.min_dias_base)
        if horario is None:
            avisos.append(
                f"No se pudo inferir el horario cerrado del local ({motivo}): no se busca consumo nocturno. "
                "Indíquelo con horario_cerrado=(desde, hasta), por ejemplo (22, 6)."
            )
            return _SalidaEventos([], avisos, list(ctx.omitidos)), None
        evaluado = sin_horas_de_borde(horario)  # el cierre y la apertura varían: no se opina en esas horas
    eventos: list[_Evento] = []
    for perfil in ctx.perfiles:
        if perfil.punto not in ctx.bases:
            continue
        ventana = np.tile(mascara_de_horario(perfil.ancho_min, evaluado), len(perfil.dias))
        eventos += _eventos_crudos(
            "consumo_nocturno", perfil, ctx.bases[perfil.punto], ventana, ctx.calendario, umbral_z, duracion_minima_min
        )
    return _SalidaEventos(eventos, avisos, list(ctx.omitidos)), horario


def _pico(ctx: _Contexto, umbral_z: float, duracion_minima_min: float) -> _SalidaEventos:
    eventos: list[_Evento] = []
    for perfil in ctx.perfiles:
        if perfil.punto not in ctx.bases:
            continue
        ventana = es_hora_punta(perfil.marcas(), ctx.calendario)
        eventos += _eventos_crudos(
            "pico_hora_punta", perfil, ctx.bases[perfil.punto], ventana, ctx.calendario, umbral_z, duracion_minima_min
        )
    return _SalidaEventos(eventos, list(ctx.avisos), list(ctx.omitidos))


# --- contador plano -------------------------------------------------------------------------------


def _plano(df: pd.DataFrame, duracion_minima_min: float, carga_minima: float, resoluciones_minimas: float) -> _Salida:
    hallazgos: list[Hallazgo] = []
    avisos: list[str] = []
    omitidos: list[str] = []
    for punto, grupo in df.groupby("punto", sort=True):
        corridas, motivo = corridas_planas(str(punto), grupo, duracion_minima_min, carga_minima, resoluciones_minimas)
        hallazgos += [hallazgo_plano(c) for c in corridas]
        if motivo:
            avisos.append(motivo)
            omitidos.append(str(punto))
    return _Salida(hallazgos, avisos, omitidos)


# --- desviación sostenida -------------------------------------------------------------------------


def _sostenida(
    df: pd.DataFrame,
    ctx: _Contexto,
    umbral_z: float,
    desviacion_relativa_minima: float,
    min_dias: int,
) -> _Salida:
    perfiles = {p.punto: p for p in ctx.perfiles}
    avisos, omitidos = list(ctx.avisos), list(ctx.omitidos)
    hallazgos: list[Hallazgo] = []
    insuficientes: dict[str, dict[str, int]] = {}
    for punto, grupo in df.groupby("punto", sort=True):
        nombre = str(punto)
        energia = energia_diaria(nombre, grupo, perfiles.get(nombre), ctx.calendario)
        if energia is None or energia.empty:
            avisos.append(
                f"El punto {nombre!r} no tiene días con lecturas suficientes para calcular su energía diaria."
            )
            omitidos.append(nombre)
            continue
        tramos, faltan = tramos_sostenidos(
            nombre, energia, ctx.calendario, umbral_z, desviacion_relativa_minima, min_dias, ctx.min_dias_base
        )
        if faltan:
            insuficientes[nombre] = faltan
        hallazgos += [hallazgo_sostenida(t) for t in tramos]
    avisos += avisos_de_base_insuficiente(insuficientes, ctx.min_dias_base)
    return _Salida(hallazgos, list(dict.fromkeys(avisos)), list(dict.fromkeys(omitidos)))


# --- el conjunto: no duplicar el mismo hecho, ordenar por severidad -------------------------------


def _solapan(a: Hallazgo, b: Hallazgo) -> bool:
    """Si dos hallazgos se tocan en el tiempo (un extremo ausente se toma como ilimitado)."""
    inicio_a, fin_a = a.inicio or pd.Timestamp.min, a.fin or pd.Timestamp.max
    inicio_b, fin_b = b.inicio or pd.Timestamp.min, b.fin or pd.Timestamp.max
    return inicio_a < fin_b and inicio_b < fin_a


def _magnitud(h: Hallazgo) -> float:
    """La energía en juego del hallazgo (exceso, déficit o energía no registrada), para ordenar y desempatar."""
    claves = ("exceso_kwh", "deficit_kwh", "kwh_no_registrados")
    return float(max(float(h.evidencia.get(clave, 0.0)) for clave in claves))


def _evento_toca(e: _Evento, h: Hallazgo) -> bool:
    return e.inicio < (h.fin or pd.Timestamp.max) and (h.inicio or pd.Timestamp.min) < e.fin


def _un_evento_por_hecho(eventos: list[_Evento]) -> list[_Evento]:
    """Un consumo nocturno y un pico que se solapan en el mismo punto son un solo hecho: queda el de más energía."""
    ordenados = sorted(eventos, key=lambda e: (-e.medidas["exceso_kwh"], TIPOS_DE_EXCESO.index(e.tipo)))
    quedan: list[_Evento] = []
    for e in ordenados:
        if not any(k.punto == e.punto and e.inicio < k.fin and k.inicio < e.fin for k in quedan):
            quedan.append(e)
    return quedan


def _con_eventos_absorbidos(tramo: Hallazgo, eventos: list[_Evento], perfiles: dict[str, Perfil]) -> Hallazgo:
    """El tramo sostenido conserva lo más grave de lo que absorbe: su severidad y su mayor exceso de potencia."""
    absorbidos = _hallazgos_de_eventos(eventos, perfiles)
    severidad = min((h.severidad for h in [tramo, *absorbidos]), key=ORDEN_SEVERIDAD.__getitem__)
    evidencia = dict(tramo.evidencia)
    mayor_kw = max(float(h.evidencia["exceso_kw_max"]) for h in [tramo, *absorbidos])
    evidencia["exceso_kw_max"] = mayor_kw
    evidencia["eventos_absorbidos"] = len(eventos)
    explicacion = (
        f"{tramo.explicacion} Dentro del tramo hubo {len(eventos)} excesos en horas fuera de lo normal "
        f"(hasta {texto_num(mayor_kw)} kW de más)."
    )
    return tramo.model_copy(update={"severidad": severidad, "evidencia": evidencia, "explicacion": explicacion})


def _absorber_en_tramos(
    eventos: list[_Evento], sostenidas: list[Hallazgo], perfiles: dict[str, Perfil]
) -> tuple[list[_Evento], list[Hallazgo]]:
    """Un exceso dentro de un tramo sostenido «alto» del mismo punto es el mismo hecho: lo absorbe el tramo."""
    altos = [h for h in sostenidas if h.evidencia.get("sentido") == "alto"]
    libres: list[_Evento] = []
    absorbidos: dict[int, list[_Evento]] = {}
    for e in eventos:
        dueno = next((k for k, t in enumerate(altos) if t.punto == e.punto and _evento_toca(e, t)), None)
        if dueno is None:
            libres.append(e)
        else:
            absorbidos.setdefault(dueno, []).append(e)
    nuevos = {id(altos[k]): _con_eventos_absorbidos(altos[k], evs, perfiles) for k, evs in absorbidos.items()}
    return libres, [nuevos.get(id(h), h) for h in sostenidas]


def _combinar(
    eventos: list[_Evento],
    sostenidas: list[Hallazgo],
    planos: list[Hallazgo],
    calidad: list[Hallazgo],
    perfiles: dict[str, Perfil],
) -> list[Hallazgo]:
    """Une los hallazgos sin duplicar el mismo hecho y los ordena por severidad y energía en juego.

    Se trabaja con cada racha (su intervalo real) y no con el rango de fechas de un patrón repetido: así un pico a
    las 19:00 no desaparece por caer entre dos noches de un exceso nocturno, ni una lectura imposible de un día
    arrastra a las demás noches. Las lecturas imposibles invalidan las rachas y los tramos del mismo punto y día;
    un contador plano invalida la energía diaria de ese tramo (la integral del contador congelado no es consumo).
    """
    imposibles = [h for h in calidad if h.tipo == "lectura_imposible"]
    fiables = [e for e in eventos if not any(i.punto == e.punto and _evento_toca(e, i) for i in imposibles)]
    dudosos = [*imposibles, *planos]
    tramos = [h for h in sostenidas if not any(d.punto == h.punto and _solapan(d, h) for d in dudosos)]
    libres, tramos = _absorber_en_tramos(_un_evento_por_hecho(fiables), tramos, perfiles)
    todos = [*_hallazgos_de_eventos(libres, perfiles), *tramos, *planos]
    return sorted(
        todos, key=lambda h: (ORDEN_SEVERIDAD[h.severidad], -_magnitud(h), h.inicio or pd.Timestamp.min, h.punto)
    )


# --- API pública ----------------------------------------------------------------------------------


def _emitir(avisos: list[str]) -> None:
    for aviso in dict.fromkeys(avisos):
        warnings.warn(AvisoAnomalias(aviso), stacklevel=3)


def consumo_nocturno(
    df: pd.DataFrame,
    horario_cerrado: tuple[float, float] | None = None,
    calendario: CalendarioPunta = CALENDARIO_2026,
    umbral_z: float = UMBRAL_Z,
    duracion_minima_min: float = DURACION_NOCTURNO_MIN,
    min_dias_base: int = MIN_DIAS_BASE,
) -> list[Hallazgo]:
    """Consumo de un punto fuera del horario normal, muy por encima de lo que ese punto suele usar a esa hora.

    El horario cerrado se aprende del perfil agregado del local (hasta cuándo baja su consumo cada día) o se pasa
    como `(desde, hasta)` en horas (puede cruzar medianoche). Cada punto se compara contra su propia mediana por
    hora del día y tipo de día (los demás días), con un piso de ruido relativo a su potencia alta; un evento es una
    racha de al menos `duracion_minima_min` por encima de `umbral_z` desviaciones robustas.
    """
    exigir_tabla(df, ("ts", "punto", "kw"))
    exigir_parametros(umbral_z, min_dias_base, duracion_minima_min)
    if horario_cerrado is not None:
        exigir_horario_cerrado(horario_cerrado)
    ctx = _contexto(df, calendario, min_dias_base, con_bases=True)
    salida, _ = _nocturno(ctx, horario_cerrado, umbral_z, duracion_minima_min)
    _emitir(salida.avisos)
    return _hallazgos_de_eventos(salida.eventos, ctx.por_punto)


def pico_hora_punta(
    df: pd.DataFrame,
    calendario: CalendarioPunta = CALENDARIO_2026,
    umbral_z: float = UMBRAL_Z,
    duracion_minima_min: float = DURACION_PICO_MIN,
    min_dias_base: int = MIN_DIAS_BASE,
) -> list[Hallazgo]:
    """Salto de un punto sobre su propia base durante la hora punta (con el calendario y los feriados dados).

    La hora punta sale de `herramientas.energia.es_hora_punta`. Como la demanda facturada se mide en intervalos de
    15 min, un solo intervalo por encima del umbral ya es un evento (`duracion_minima_min` = 15 por defecto).
    """
    exigir_tabla(df, ("ts", "punto", "kw"))
    exigir_parametros(umbral_z, min_dias_base, duracion_minima_min)
    ctx = _contexto(df, calendario, min_dias_base, con_bases=True)
    salida = _pico(ctx, umbral_z, duracion_minima_min)
    _emitir(salida.avisos)
    return _hallazgos_de_eventos(salida.eventos, ctx.por_punto)


def contador_plano(
    df: pd.DataFrame,
    duracion_minima_min: float = DURACION_PLANO_MIN,
    carga_minima: float = CARGA_MINIMA,
    resoluciones_minimas: float = RESOLUCIONES_MINIMAS,
) -> list[Hallazgo]:
    """El contador de energía no avanza mientras la potencia (o, si falta, la corriente) indica carga.

    Una ventana es plana si el contador no cambia entre lecturas válidas consecutivas durante al menos
    `duracion_minima_min`. Solo es hallazgo si la potencia pasa del `carga_minima` (5 %) de la potencia alta del
    propio punto y la energía que debió contarse equivale a `resoluciones_minimas` pasos del contador: un equipo
    apagado, o un contador de poca resolución con una carga pequeña, no avanzan y no es una falla.
    """
    exigir_tabla(df, ("ts", "punto", "kwh_adelante"))
    exigir_parametros(1.0, MIN_DIAS_BASE, duracion_minima_min)
    exigir_en_rango("carga_minima", carga_minima, *CARGA_MINIMA_RANGO, ejemplo="0.05")
    exigir_en_rango("resoluciones_minimas", resoluciones_minimas, 0.0, None, ejemplo="20")
    if "kw" not in df.columns and not all(c in df.columns for c in COLUMNAS_CORRIENTE_TENSION):
        raise ErrorDatos(
            "ERROR: la tabla no trae la columna 'kw' ni las seis de corriente y tensión.\n"
            "WHY: sin potencia (ni corriente y tensión para estimarla) no se sabe si había carga cuando el "
            "contador no avanzó.\n"
            "FIX: pasar la salida de datos.carga.normalizar o cargar_csv, que ya trae esas columnas."
        )
    salida = _plano(df, duracion_minima_min, carga_minima, resoluciones_minimas)
    _emitir(salida.avisos)
    return salida.hallazgos


def desviacion_sostenida(
    df: pd.DataFrame,
    calendario: CalendarioPunta = CALENDARIO_2026,
    umbral_z: float = UMBRAL_Z_SOSTENIDA,
    desviacion_relativa_minima: float = DESVIACION_RELATIVA_MINIMA,
    min_dias: int = MIN_DIAS_TRAMO,
    min_dias_base: int = MIN_DIAS_BASE,
) -> list[Hallazgo]:
    """Tramos de al menos `min_dias` días en que la energía diaria de un punto se aparta de la base de su tipo de día.

    Cada día se compara con la mediana y el MAD de los demás días de su mismo tipo (laborable, sábado o
    domingo-feriado). Un día es desviado si pasa `umbral_z` desviaciones robustas y se aparta al menos
    `desviacion_relativa_minima` de lo normal. Dos días desviados del mismo sentido con a lo sumo dos días normales
    entre ellos (un fin de semana) pertenecen al mismo tramo. Informa los kWh por día normales y observados.
    """
    exigir_tabla(df, ("ts", "punto"), alguna_de=("kwh_adelante", "kw"))
    exigir_parametros(umbral_z, min_dias_base, 1.0)
    exigir_en_rango("min_dias", min_dias, 1, None, ejemplo="2")
    exigir_en_rango("desviacion_relativa_minima", desviacion_relativa_minima, 0.0, None, ejemplo="0.15")
    ctx = _contexto(df, calendario, min_dias_base, con_bases=False)
    salida = _sostenida(df, ctx, umbral_z, desviacion_relativa_minima, min_dias)
    _emitir(salida.avisos)
    return salida.hallazgos


def analizar_anomalias(
    df: pd.DataFrame,
    horario_cerrado: tuple[float, float] | None = None,
    calendario: CalendarioPunta = CALENDARIO_2026,
    hallazgos_calidad: tuple[Hallazgo, ...] | list[Hallazgo] = (),
    umbral_z: float = UMBRAL_Z,
    min_dias_base: int = MIN_DIAS_BASE,
) -> ResultadoAnomalias:
    """Corre los cuatro detectores, evita duplicar el mismo hecho y ordena por severidad; informa lo no determinable.

    `hallazgos_calidad` (los de `calidad.hallazgos_p_kva`) marcan tramos con la medición en duda: los excesos y
    desviaciones del mismo punto en esos tramos no se reportan, porque sus kW y kWh no son confiables.
    Un exceso nocturno o de punta dentro de un tramo sostenido «alto» del mismo punto queda absorbido por el tramo,
    y un consumo nocturno que coincide con un pico es un solo hecho (queda el de más energía). Un contador plano
    invalida la energía diaria del mismo punto en ese tramo (no es un equipo detenido).
    """
    exigir_tabla(df, ("ts", "punto", "kw"))
    exigir_parametros(umbral_z, min_dias_base, DURACION_PICO_MIN)
    if horario_cerrado is not None:
        exigir_horario_cerrado(horario_cerrado)
    ctx = _contexto(df, calendario, min_dias_base, con_bases=True)
    nocturno, horario = _nocturno(ctx, horario_cerrado, umbral_z, DURACION_NOCTURNO_MIN)
    pico = _pico(ctx, umbral_z, DURACION_PICO_MIN)
    plano = _plano(df, DURACION_PLANO_MIN, CARGA_MINIMA, RESOLUCIONES_MINIMAS)
    sostenida = _sostenida(df, ctx, UMBRAL_Z_SOSTENIDA, DESVIACION_RELATIVA_MINIMA, MIN_DIAS_TRAMO)
    partes = [nocturno, pico, plano, sostenida]
    avisos = list(dict.fromkeys(a for p in partes for a in p.avisos))
    omitidos = sorted(dict.fromkeys(o for p in partes for o in p.omitidos))
    todos = _combinar(
        [*nocturno.eventos, *pico.eventos],
        sostenida.hallazgos,
        plano.hallazgos,
        list(hallazgos_calidad),
        ctx.por_punto,
    )
    _emitir(avisos)
    return ResultadoAnomalias(tuple(todos), tuple(avisos), horario, tuple(omitidos))


def detectar_anomalias(
    df: pd.DataFrame,
    horario_cerrado: tuple[float, float] | None = None,
    calendario: CalendarioPunta = CALENDARIO_2026,
    hallazgos_calidad: tuple[Hallazgo, ...] | list[Hallazgo] = (),
    umbral_z: float = UMBRAL_Z,
    min_dias_base: int = MIN_DIAS_BASE,
) -> list[Hallazgo]:
    """Los hallazgos de `analizar_anomalias`: consumo nocturno, pico en punta, contador plano y desviación sostenida."""
    resultado = analizar_anomalias(df, horario_cerrado, calendario, hallazgos_calidad, umbral_z, min_dias_base)
    return list(resultado.hallazgos)
