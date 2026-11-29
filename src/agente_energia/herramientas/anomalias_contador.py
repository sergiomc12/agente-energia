"""Anomalías que salen del contador de energía: tramos de días desviados y contador que no avanza.

La energía diaria se calcula por incrementos del contador (nunca último menos primero) y, solo si el contador no
sirve, con la integral de la potencia. Como en `anomalias_perfil`, la base de cada punto son sus propios días del
mismo tipo (laborable, sábado, domingo-feriado), con mediana y MAD robustos de los demás días.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd

from agente_energia.cadencia import inferir_cadencia
from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.anomalias_perfil import (
    PISO_SIGMA_KW,
    Perfil,
    ancho_de_tramo,
    base_robusta,
    escala_de_potencia,
    serie_del_punto,
    tipo_de_dia,
    tramos_consecutivos,
)
from agente_energia.herramientas.energia import CalendarioPunta, es_hora_punta, incrementos_por_minuto

COBERTURA_MIN_DIA_ENERGIA = 0.75  # un día cuenta si al menos el 75 % de sus tramos de 15 min tienen lecturas
PISO_REL_ENERGIA_DIARIA = 0.05  # la escala de un día nunca baja del 5 % de su energía normal
MAX_SALTO_ENTRE_DIAS = 3  # dos días desviados a lo más 2 días normales de distancia (un fin de semana) son un tramo
UMBRAL_Z_EXTENSION = (
    2.0  # un día algo menos desviado todavía pertenece a un tramo si está pegado a días claramente desviados
)
DESVIACION_GRAVE = (
    0.5  # medio día de energía de más o de menos es desviación aunque la historia del punto sea muy ruidosa
)
ESCALA_RELATIVA_PARA_GRAVE = 0.25  # pero solo si la escala robusta ya es >= 25 % de lo normal (regímenes mezclados)
FRACCION_AVANCE_PLANO = (
    0.1  # entre dos lecturas con carga, el contador «no avanza» si sube menos del 10 % de lo esperado
)
HUECOS_TOLERADOS_PLANO = 2  # lecturas sueltas con la potencia justo bajo el umbral no parten una racha plana
PERCENTIL_RESOLUCION = 5  # el paso típico más pequeño con el que avanza el contador


@dataclass(frozen=True)
class TramoSostenido:
    """Un tramo de días en que la energía diaria de un punto se aparta de la base de su tipo de día."""

    punto: str
    inicio: pd.Timestamp  # medianoche del primer día desviado
    fin: pd.Timestamp  # medianoche siguiente al último día desviado
    sentido: str  # «alto» (consume de más) o «bajo» (casi apagado)
    dias: int  # días desviados
    dias_tramo: int  # días calendario entre el primero y el último
    kwh_dia_normal: float
    kwh_dia_observado: float
    exceso_kwh: float  # energía sobre la base en los días desviados (0 en un tramo «bajo»)
    deficit_kwh: float  # energía bajo la base (0 en un tramo «alto»)
    exceso_kw_max: float  # mayor exceso diario, como potencia media (kW)
    kwh_en_punta: float  # parte del exceso que cayó en hora punta
    z_robusto: float


@dataclass(frozen=True)
class _ReglasPlano:
    duracion_minima_min: float
    resoluciones_minimas: float
    resolucion: float  # paso típico más pequeño del contador (kWh)
    cadencia_min: float


@dataclass(frozen=True)
class CorridaPlana:
    """Un tramo en que el contador no avanzó mientras la potencia indicaba carga."""

    punto: str
    inicio: pd.Timestamp
    fin: pd.Timestamp
    duracion_h: float
    potencia_media_kw: float
    kwh_no_registrados: float  # lo que la potencia indica que debió contarse en ese tramo
    salto_al_reanudar_kwh: float | None
    recuperado: str  # «si» (el contador se puso al día), «no» (esa energía se perdió) o «no_determinable»


# --- energía diaria -------------------------------------------------------------------------------


def _cobertura_diaria(indice: pd.DatetimeIndex, dias: pd.DatetimeIndex, ancho_min: int) -> pd.Series:
    """Fracción de los tramos de cada día que tienen al menos una lectura."""
    tramos = indice.floor(f"{ancho_min}min").unique()
    por_dia = pd.Series(1, index=tramos).groupby(tramos.normalize()).sum()
    return por_dia.reindex(dias, fill_value=0) / (1440 / ancho_min)


def _dias_completos(dias: pd.DatetimeIndex, primera: pd.Timestamp, ultima: pd.Timestamp, ancho_min: int) -> np.ndarray:
    """Días cuyas 24 horas caen dentro del rango de los datos (con un tramo de margen): los de borde, a medias, no."""
    margen = pd.Timedelta(minutes=ancho_min)
    return np.asarray((dias + margen >= primera) & (dias + pd.Timedelta(days=1) - margen <= ultima))


def _energia_con_contador(contador: pd.Series, calendario: CalendarioPunta) -> pd.DataFrame | None:
    incrementos = incrementos_por_minuto(contador)
    validas = contador.where(contador > 0).dropna()
    if incrementos.empty or len(validas) < 2:
        return None
    ancho = ancho_de_tramo(inferir_cadencia(validas.index))
    if ancho is None:
        return None
    dias = pd.date_range(validas.index.min().normalize(), validas.index.max().normalize(), freq="D")
    por_dia = incrementos.index.normalize()
    en_punta = incrementos.where(es_hora_punta(incrementos.index, calendario), 0.0)
    tabla = pd.DataFrame(
        {
            "kwh": incrementos.groupby(por_dia).sum().reindex(dias),
            "kwh_punta": en_punta.groupby(por_dia).sum().reindex(dias),
        }
    )
    suficiente = _cobertura_diaria(validas.index, dias, ancho).to_numpy() >= COBERTURA_MIN_DIA_ENERGIA
    return tabla[suficiente & _dias_completos(dias, validas.index.min(), validas.index.max(), ancho)]


def _energia_con_potencia(perfil: Perfil | None, calendario: CalendarioPunta) -> pd.DataFrame | None:
    if perfil is None:
        return None
    validos = ~np.isnan(perfil.matriz.ravel())
    if not validos.any():
        return None
    marcas = perfil.marcas()[validos]
    cobertura = np.mean(~np.isnan(perfil.matriz), axis=1)
    horas = perfil.ancho_min / 60
    con_datos = np.where(cobertura > 0, cobertura, np.nan)
    punta = es_hora_punta(perfil.marcas(), calendario).reshape(perfil.matriz.shape)
    tabla = pd.DataFrame(
        {
            "kwh": np.nansum(perfil.matriz, axis=1) * horas / con_datos,
            "kwh_punta": np.nansum(np.where(punta, perfil.matriz, 0.0), axis=1) * horas / con_datos,
        },
        index=perfil.dias,
    )
    completos = _dias_completos(
        perfil.dias, marcas[0], marcas[-1] + pd.Timedelta(minutes=perfil.ancho_min), perfil.ancho_min
    )
    return tabla[(cobertura >= COBERTURA_MIN_DIA_ENERGIA) & completos]


def energia_diaria(
    punto: str, grupo: pd.DataFrame, perfil: Perfil | None, calendario: CalendarioPunta
) -> pd.DataFrame | None:
    """kWh y kWh en hora punta por día con datos suficientes; None si el punto no permite calcularlos.

    Usa el contador (incrementos por minuto, que reparten los huecos); si no hay contador utilizable, la integral
    de la potencia del perfil.
    """
    if "kwh_adelante" in grupo.columns:
        contador = serie_del_punto(grupo, "kwh_adelante", punto)
        tabla = _energia_con_contador(contador, calendario) if contador.notna().any() else None
        if tabla is not None:
            return tabla
    return _energia_con_potencia(perfil, calendario)


# --- tramos de días desviados ---------------------------------------------------------------------


def _agrupar_dias_desviados(dias: pd.DatetimeIndex, signo: np.ndarray) -> list[list[int]]:
    """Agrupa los días desviados del mismo sentido que están a lo sumo MAX_SALTO_ENTRE_DIAS días uno del otro."""
    grupos: list[list[int]] = []
    actual: list[int] = []
    for k in np.flatnonzero(signo != 0):
        if actual:
            cambia = signo[k] != signo[actual[-1]] or (dias[k] - dias[actual[-1]]).days > MAX_SALTO_ENTRE_DIAS
            if cambia:
                grupos.append(actual)
                actual = []
        actual.append(int(k))
    if actual:
        grupos.append(actual)
    return grupos


def _resumir_tramo(
    punto: str, idx: np.ndarray, energia: pd.DataFrame, mediana: np.ndarray, z: np.ndarray, tipos: np.ndarray
) -> TramoSostenido:
    dias = energia.index
    observado = energia["kwh"].to_numpy()[idx]
    normal = mediana[idx]
    desviacion = observado - normal
    exceso = np.clip(desviacion, 0.0, None)
    punta_normal = energia["kwh_punta"].groupby(tipos).median()
    punta_exceso = np.clip(
        energia["kwh_punta"].to_numpy()[idx] - punta_normal.reindex(tipos[idx]).to_numpy(), 0, exceso
    )
    return TramoSostenido(
        punto=punto,
        inicio=dias[idx[0]],
        fin=dias[idx[-1]] + pd.Timedelta(days=1),
        sentido="alto" if desviacion.sum() > 0 else "bajo",
        dias=len(idx),
        dias_tramo=(dias[idx[-1]] - dias[idx[0]]).days + 1,
        kwh_dia_normal=float(normal.mean()),
        kwh_dia_observado=float(observado.mean()),
        exceso_kwh=float(exceso.sum()),
        deficit_kwh=float(np.clip(-desviacion, 0.0, None).sum()),
        exceso_kw_max=float(exceso.max() / 24),
        kwh_en_punta=float(np.nansum(punta_exceso)),
        z_robusto=float(np.abs(z[idx]).max()),
    )


def _signo_de_dias_desviados(
    desviacion: np.ndarray,
    mediana: np.ndarray,
    sigma: np.ndarray,
    umbral_z: float,
    desviacion_relativa_minima: float,
    piso_kwh: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Signo (+1, -1, 0) de los días claramente desviados y de los desviados incluyendo los que solo extienden.

    Claro: material (al menos `umbral_z` veces el piso de ruido), al menos `desviacion_relativa_minima` de la energía
    normal y `umbral_z` desviaciones robustas, o una desviación grave (medio día de energía) cuando la escala robusta
    ya es de al menos 25 % de lo normal (la historia del punto mezcla regímenes y el MAD no discrimina; un punto
    muy estable no necesita esta regla). Extensión: material y al menos 15 % pero con
    `UMBRAL_Z_EXTENSION` desviaciones; solo cuenta si está pegado a un tramo de días claros.
    """
    with np.errstate(invalid="ignore", divide="ignore"):
        z = np.abs(desviacion / sigma)
        relativa = np.abs(desviacion) / mediana
        escala_relativa = sigma / mediana
    con_base = np.isfinite(mediana) & np.isfinite(sigma)
    material = con_base & (np.abs(desviacion) >= umbral_z * piso_kwh)
    relevante = relativa >= desviacion_relativa_minima
    grave = (relativa >= DESVIACION_GRAVE) & (escala_relativa >= ESCALA_RELATIVA_PARA_GRAVE)
    claro = material & ((relevante & (z >= umbral_z)) | grave)
    extension = con_base & (np.abs(desviacion) >= UMBRAL_Z_EXTENSION * piso_kwh) & relevante & (z >= UMBRAL_Z_EXTENSION)
    signo = np.nan_to_num(np.sign(desviacion)).astype(int)
    return np.where(claro, signo, 0), np.where(claro | extension, signo, 0)


def tramos_sostenidos(
    punto: str,
    energia: pd.DataFrame,
    calendario: CalendarioPunta,
    umbral_z: float,
    desviacion_relativa_minima: float,
    min_dias: int,
    min_dias_base: int,
) -> tuple[list[TramoSostenido], dict[str, int]]:
    """Tramos con al menos `min_dias` días claramente desviados de la base de su tipo, y los tipos sin base."""
    tipos = tipo_de_dia(energia.index, calendario)
    kwh = energia["kwh"].to_numpy()
    piso_kwh = PISO_SIGMA_KW * 24
    base = base_robusta(kwh[:, None], tipos, min_dias_base, piso_abs=piso_kwh, piso_rel=PISO_REL_ENERGIA_DIARIA)
    mediana, sigma = base.mediana[:, 0], base.sigma[:, 0]
    claro, con_extension = _signo_de_dias_desviados(
        kwh - mediana, mediana, sigma, umbral_z, desviacion_relativa_minima, piso_kwh
    )
    with np.errstate(invalid="ignore", divide="ignore"):
        z = (kwh - mediana) / sigma
    grupos = [
        g for g in _agrupar_dias_desviados(energia.index, con_extension) if np.count_nonzero(claro[g]) >= min_dias
    ]
    tramos = [_resumir_tramo(punto, np.array(g), energia, mediana, z, tipos) for g in grupos]
    return tramos, base.dias_por_tipo_insuficiente


# --- contador plano -------------------------------------------------------------------------------


def _exigir_marcas_unicas(punto: str, g: pd.DataFrame) -> None:
    if not g["ts"].is_unique:
        raise ErrorDatos(
            f"ERROR: el punto {punto!r} tiene marcas de tiempo repetidas.\n"
            "WHY: dos lecturas del contador en el mismo instante impiden saber si avanzó.\n"
            "FIX: pasar la salida de datos.carga.normalizar, que ya une los duplicados."
        )


def _potencia_equivalente(g: pd.DataFrame) -> np.ndarray:
    """kW de cada fila; donde falta, la que indican tensión y corriente con el factor de potencia típico del punto."""
    kw = g["kw"].to_numpy(dtype=float) if "kw" in g.columns else np.full(len(g), np.nan)
    corrientes, tensiones = ["i_r", "i_s", "i_t"], ["v_rs", "v_st", "v_rt"]
    if np.isfinite(kw).all() or not set(corrientes + tensiones) <= set(g.columns):
        return kw
    kva = np.sqrt(3) * g[tensiones].mean(axis=1).to_numpy() * g[corrientes].mean(axis=1).to_numpy() / 1000
    ambos = np.isfinite(kw) & np.isfinite(kva) & (kva > 0)
    factor = float(np.clip(np.median(kw[ambos] / kva[ambos]), 0.0, 1.0)) if ambos.any() else 1.0
    return np.where(np.isfinite(kw), kw, kva * factor)


def _evaluar_corrida(
    ts: np.ndarray, t: np.ndarray, c: np.ndarray, a: int, b: int, potencia: np.ndarray, reglas: _ReglasPlano
) -> tuple[float, float, float] | None:
    """(duración h, kW medio, kWh esperados) de una racha de lecturas planas, o None si no es un contador plano.

    Además de que cada tramo sea plano, el avance NETO del contador en toda la racha debe ser una fracción pequeña de
    lo que indica la potencia: así una racha unida a través de huecos tolerados no esconde un contador que sí sube a
    saltos (poca resolución).
    """
    duracion_min = float((t[b + 1] - t[a]) / np.timedelta64(1, "m"))
    if duracion_min < reglas.duracion_minima_min:
        return None
    lo, hi = np.searchsorted(ts, t[a], "left"), np.searchsorted(ts, t[b + 1], "right")
    datos = potencia[lo:hi][np.isfinite(potencia[lo:hi])]
    if datos.size < max(3.0, 0.5 * duracion_min / reglas.cadencia_min):
        return None
    esperada = float(datos.mean()) * duracion_min / 60
    if esperada <= 0 or esperada < reglas.resoluciones_minimas * reglas.resolucion:
        return None
    if c[b + 1] - c[a] > FRACCION_AVANCE_PLANO * esperada:
        return None
    return duracion_min / 60, float(datos.mean()), esperada


def _corridas_de_rachas(
    punto: str,
    ts: np.ndarray,
    t: np.ndarray,
    c: np.ndarray,
    plana: np.ndarray,
    potencia: np.ndarray,
    reglas: _ReglasPlano,
) -> list[CorridaPlana]:
    """Las rachas de tramos planos que de verdad son un contador congelado, con lo que pasó al reanudarse."""
    corridas = []
    for a, b in tramos_consecutivos(plana, 1, HUECOS_TOLERADOS_PLANO):
        evaluada = _evaluar_corrida(ts, t, c, a, b, potencia, reglas)
        if evaluada is None:
            continue
        duracion_h, kw_medio, esperada = evaluada
        salto = float(c[b + 2] - c[b + 1]) if b + 2 < c.size else None
        recuperado = "no_determinable" if salto is None else ("si" if salto >= 0.5 * esperada else "no")
        corridas.append(
            CorridaPlana(
                punto, pd.Timestamp(t[a]), pd.Timestamp(t[b + 1]), duracion_h, kw_medio, esperada, salto, recuperado
            )
        )
    return corridas


def corridas_planas(
    punto: str, grupo: pd.DataFrame, duracion_minima_min: float, carga_minima: float, resoluciones_minimas: float
) -> tuple[list[CorridaPlana], str | None]:
    """Rachas de lecturas iguales del contador (≥ duracion_minima_min) mientras la potencia indica carga.

    Entre dos lecturas válidas consecutivas con carga (potencia sobre `carga_minima` de la potencia alta, p95, del
    propio punto) el contador «no avanza» si sube menos del 10 % de lo que la potencia indica: así un contador
    congelado con pequeños saltos de lectura sigue siendo una sola racha. Solo cuenta si la energía que debió
    contarse equivale a muchos pasos del contador (`resoluciones_minimas` veces su paso típico): un contador de
    poca resolución no avanza entre lecturas con cargas pequeñas y eso no es una falla.

    Devuelve (corridas, motivo): si el punto no se puede evaluar, la lista va vacía y el motivo lo dice.
    """
    g = grupo.sort_values("ts")
    if not g["ts"].is_unique:
        raise ErrorDatos(
            f"ERROR: el punto {punto!r} tiene marcas de tiempo repetidas.\n"
            "WHY: dos lecturas del contador en el mismo instante impiden saber si avanzó.\n"
            "FIX: pasar la salida de datos.carga.normalizar, que ya une los duplicados."
        )
    ts = g["ts"].to_numpy()
    contador = g["kwh_adelante"].where(g["kwh_adelante"] > 0).to_numpy(dtype=float)
    valido = np.isfinite(contador)
    potencia = _potencia_equivalente(g)
    if valido.sum() < 3:
        return [], f"El contador de {punto!r} tiene menos de 3 lecturas válidas: no se puede saber si está plano."
    if not np.isfinite(potencia).any():
        return (
            [],
            f"El punto {punto!r} no tiene lecturas de potencia (ni corriente y tensión): no se sabe si había carga.",
        )
    umbral_carga = carga_minima * escala_de_potencia(potencia[np.isfinite(potencia)])
    if not umbral_carga > 0:
        return [], None  # un punto que nunca consume no tiene un contador «plano con carga»
    t, c, p = ts[valido], contador[valido], potencia[valido]
    dif = np.diff(c)
    esperado = p[1:] * (np.diff(t) / np.timedelta64(1, "h"))  # lo que debió subir el contador entre lecturas
    con_carga = p[1:] >= umbral_carga
    plana = con_carga & (dif <= FRACCION_AVANCE_PLANO * esperado)
    pasos = dif[~plana & (dif > 0)]
    reglas = _ReglasPlano(
        duracion_minima_min=duracion_minima_min,
        resoluciones_minimas=resoluciones_minimas,
        resolucion=float(np.percentile(pasos, PERCENTIL_RESOLUCION)) if pasos.size >= 10 else 0.0,
        cadencia_min=inferir_cadencia(pd.DatetimeIndex(t)),
    )
    return _corridas_de_rachas(punto, ts, t, c, plana, potencia, reglas), None
