"""Inferencia de unidades con física: el agente no puede suponer que otro local usa las mismas unidades.

Los analizadores reportan potencia en W, kW o MW y reactiva en var, kvar o Mvar, a veces con escalas distintas
para la activa y la reactiva dentro de un mismo aparato, y sus contadores en Wh, kWh o MWh. Las escalas son
potencias de mil, así que se eligen entre tres candidatas con comprobaciones independientes:

1. Tensión: debe estar entre 100 V y 40 kV; si no, V·I no sirve de referencia.
2. Potencia activa: P / S, con S = raíz(3) * V * I, debe dar un factor de potencia plausible (0,3 a 1,5).
3. Potencia reactiva: la relación |Q| / P debe ser una tan φ plausible (0,02 a 5). Pero con una reactiva
   despreciable, dos escalas distintas pueden dar una tan φ «plausible»; solo se acepta como verificada si
   la potencia aparente medida √(P²+Q²) cuadra con V·I para esa escala y para ninguna otra. Si no, la
   decisión se marca (`q_decision`) y quien carga puede preferir la regla por nombre.
4. Contadores de energía (activa y reactiva por separado): su avance debe igualar la integral de la potencia.

Si ninguna escala cuadra, no se adivina: se declara «no determinable».
"""

import math
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

from agente_energia.cadencia import cadencia_del_conjunto
from agente_energia.errores import ErrorDatos
from agente_energia.herramientas.energia import incrementos_contador

DECADAS = (1e-3, 1.0, 1e3)
CORRIENTE_MINIMA_A = 20.0  # tope del umbral de carga; los locales pequeños usan uno relativo, más bajo
CORRIENTE_PISO_A = 1.0
FRACCION_CORRIENTE_CARGA = 0.2  # umbral de carga: esta fracción del percentil 90 de la corriente
MIN_FILAS_INFERENCIA = 200
MIN_FILAS_POR_PUNTO = 30
TENSION_PLAUSIBLE_V = (100.0, 40_000.0)
VENTANA_P_SOBRE_S = (0.3, 1.5)  # se tolera una fase con la corriente mal medida
VENTANA_P_TIPICA = (0.5, 1.1)  # factor de potencia de una instalación sana
VENTANA_TAN_PHI = (0.02, 5.0)
VENTANA_APARENTE_FISICA = (0.95, 1.1)  # √(P²+Q²) / S esperado cuando la escala de la reactiva es la correcta
VENTANA_ENERGIA = (0.6, 1.6)  # los huecos hacen que la integral de la potencia quede algo por debajo
TOPE_PASO_MIN = 2.0  # al integrar, un hueco no cuenta más de 2 minutos (o 2 cadencias, si es mayor)


class UnidadesNoDeterminables(ErrorDatos):
    """Ninguna escala candidata cuadra con la física de los datos."""


@dataclass(frozen=True)
class UnidadesInferidas:
    p_a_kw: float
    q_a_kvar: float
    contador_a_kwh: float  # contadores de energía activa
    confianza: str  # «alta», «media» o «baja» (esta última, cuando solo se usó la regla por nombre)
    evidencia: dict[str, float | str] = field(default_factory=dict)
    contador_reactivo_a_kvarh: float = 1.0  # contadores de energía reactiva (escala propia)
    # Cómo se decidió la escala de la reactiva: «fisica» (verificada con V·I), «prior_tan_phi» (solo una tan φ
    # plausible; la física no distingue de una reactiva despreciable), «no_determinable» o «sin_datos».
    q_decision: str = "fisica"


def _no_determinable(motivo: str) -> UnidadesNoDeterminables:
    return UnidadesNoDeterminables(
        f"ERROR: no se pudieron inferir las unidades ({motivo}).\n"
        "WHY: con una escala equivocada la potencia, la energía y los ahorros saldrían mil veces mal.\n"
        "FIX: declarar las unidades del aparato (W/kW/MW, var/kvar/Mvar, Wh/kWh) o aportar más lecturas "
        "con carga y las columnas de tensión y corriente (tensión en voltios, corriente en amperios)."
    )


def con_reactiva_de_regla(inferidas: UnidadesInferidas, q_a_kvar: float) -> UnidadesInferidas:
    """Copia de `inferidas` con la escala de la reactiva de una regla; el contador reactivo la acompaña.

    Deja constancia en la evidencia (`fuente_reactiva`) de que esa escala viene de la regla y no de los datos.
    """
    evidencia = inferidas.evidencia | {"fuente_reactiva": "regla por nombre"}
    if "contador_reactivo" in inferidas.evidencia:  # su escala no se pudo verificar: no hay nada que acompañar
        return replace(inferidas, q_a_kvar=q_a_kvar, evidencia=evidencia)
    factor = q_a_kvar / inferidas.q_a_kvar
    contador = 10.0 ** round(math.log10(inferidas.contador_reactivo_a_kvarh * factor))
    return replace(inferidas, q_a_kvar=q_a_kvar, contador_reactivo_a_kvarh=contador, evidencia=evidencia)


def _decada_unica(razon_por_decada: dict[float, float], ventana: tuple[float, float]) -> float | None:
    candidatas = [c for c, r in razon_por_decada.items() if ventana[0] <= r <= ventana[1]]
    return candidatas[0] if len(candidatas) == 1 else None


def _tension_media(df: pd.DataFrame) -> pd.Series:
    tension = df[["v_rs", "v_st", "v_rt"]].mean(axis=1)
    mediana = float(tension[tension > 0].median()) if bool((tension > 0).any()) else float("nan")
    minima, maxima = TENSION_PLAUSIBLE_V
    if not minima <= mediana <= maxima:
        raise _no_determinable(
            f"la tensión mediana vale {mediana:g} y se esperaba entre {minima:g} y {maxima:g} V (¿viene en kV?)"
        )
    return tension


def _umbral_corriente(corriente: pd.Series) -> float:
    """Umbral de carga relativo al local: 20 % del percentil 90 de la corriente, entre 1 y 20 A."""
    positivas = corriente[corriente > 0]
    if positivas.empty:
        return CORRIENTE_MINIMA_A
    return float(np.clip(FRACCION_CORRIENTE_CARGA * positivas.quantile(0.9), CORRIENTE_PISO_A, CORRIENTE_MINIMA_A))


def _razon_contador_sobre_integral(
    df: pd.DataFrame, contadores: list[str], potencia: str, escala_kw: float, tope_horas: float
) -> float:
    """Avance de los contadores (unidades crudas) dividido entre la integral de |potencia| (kWh o kvarh).

    El contador avanza también durante los huecos, pero la potencia solo se integra donde hay lecturas (cada paso
    topado en `tope_horas`): la integral se extrapola al tiempo total que recorre el contador, suponiendo que la
    potencia media de los huecos es la de los datos presentes. Sin eso, con muchos datos perdidos el cociente
    sale de la ventana y un contador en Wh se daba por kWh.
    """
    avance = integral = total_h = cubierto_h = 0.0
    for _, bruto in df.sort_values(["punto", "ts"]).groupby("punto"):
        punto = bruto.drop_duplicates("ts", keep="last").set_index("ts")
        for columna in contadores:
            avance += float(incrementos_contador(punto[columna]).sum())
        pasos = punto.index.to_series().diff().dt.total_seconds().div(3600).fillna(0.0)
        horas = pasos.clip(upper=tope_horas)
        total_h += float(pasos.sum())
        cubierto_h += float(horas.sum())
        integral += float((punto[potencia].abs().fillna(0.0) * escala_kw * horas).sum())
    if integral <= 0 or cubierto_h <= 0:
        return float("nan")
    return avance / (integral * total_h / cubierto_h)


def _decada_del_contador(razon: float) -> float | None:
    """Escala (a kWh o kvarh) del contador, o None si el cociente no cuadra con una potencia de mil."""
    if not razon > 0:
        return None
    decada = 10.0 ** (-round(math.log10(razon)))
    if decada in DECADAS and VENTANA_ENERGIA[0] <= razon * decada <= VENTANA_ENERGIA[1]:
        return decada
    return None


def _escala_activa(df, aparente_kva, con_carga) -> tuple[float, dict[str, float | str], bool]:
    p_sobre_s = float((df["p_raw"] / aparente_kva)[con_carga].median())
    p_a_kw = _decada_unica({c: p_sobre_s * c for c in DECADAS}, VENTANA_P_SOBRE_S)
    if p_a_kw is None:
        raise _no_determinable(
            f"la potencia dividida entre V·I vale {p_sobre_s:g} y ninguna escala da un factor de potencia plausible"
        )
    evidencia: dict[str, float | str] = {
        "filas_con_carga": int(con_carga.sum()),
        "p_sobre_s_mediana": round(p_sobre_s * p_a_kw, 3),
    }
    discrepantes = _puntos_discrepantes(df, aparente_kva, con_carga, p_a_kw)
    if discrepantes:
        evidencia["puntos_discrepantes"] = ", ".join(discrepantes)
    tipica = VENTANA_P_TIPICA[0] <= p_sobre_s * p_a_kw <= VENTANA_P_TIPICA[1]
    return p_a_kw, evidencia, tipica and not discrepantes


def _puntos_discrepantes(df, aparente_kva, con_carga, p_a_kw) -> list[str]:
    """Puntos que cuadrarían con V·I usando OTRA escala (x1000 o ÷1000) en lugar de la elegida para el aparato.

    Un punto cuya relación está algo fuera de lo plausible (p. ej. 1,7 o 0,2) no tiene otra escala: es una
    lectura anómala (la detecta `hallazgos_p_kva`) y no debe bajar la confianza en las unidades del aparato.
    """
    relacion = (df["p_raw"] / aparente_kva * p_a_kw).where(con_carga)
    por_punto = relacion.groupby(df["punto"]).agg(["median", "count"])
    suficientes = por_punto[por_punto["count"] >= MIN_FILAS_POR_PUNTO]
    otra_escala = suficientes["median"].map(
        lambda r: any(VENTANA_P_SOBRE_S[0] <= r * salto <= VENTANA_P_SOBRE_S[1] for salto in (1e-3, 1e3))
    )
    return sorted(str(p) for p in suficientes.index[otra_escala.to_numpy(dtype=bool)])


def _escala_reactiva(df, p_a_kw, aparente_kva, con_carga) -> tuple[float, str, dict[str, float | str]]:
    """(escala, decisión, evidencia): la tan φ propone una escala y la potencia aparente la verifica."""
    q_abs = df["q_raw"].abs()[con_carga] if "q_raw" in df.columns else pd.Series(dtype=float)
    p_kw = df["p_raw"] * p_a_kw
    if not q_abs.notna().any() or float(q_abs.median()) <= 0:
        return 1.0, "sin_datos", {"reactiva": "sin lecturas; se asume kvar"}
    p_mediana_kw = float(p_kw[con_carga].median())
    tan_por_decada = {c: float(q_abs.median()) * c / p_mediana_kw for c in DECADAS}
    en_ventana = [c for c, t in tan_por_decada.items() if VENTANA_TAN_PHI[0] <= t <= VENTANA_TAN_PHI[1]]
    if len(en_ventana) != 1:
        return (
            1.0,
            "no_determinable",
            {
                "reactiva": "su relación con la activa (tan φ) no es plausible con ninguna escala o es despreciable; "
                "se asume kvar"
            },
        )
    elegida = en_ventana[0]
    aparente_por_decada = {
        c: float((np.sqrt(p_kw**2 + (df["q_raw"] * c) ** 2) / aparente_kva)[con_carga].median()) for c in DECADAS
    }
    evidencia: dict[str, float | str] = {
        "tan_phi_mediana": round(tan_por_decada[elegida], 3),
        "aparente_sobre_s_mediana": round(aparente_por_decada[elegida], 3),
    }
    unica = _decada_unica(aparente_por_decada, VENTANA_APARENTE_FISICA) == elegida
    if not unica:
        evidencia["reactiva"] = "la potencia aparente no distingue esta escala de una reactiva despreciable"
    return elegida, "fisica" if unica else "prior_tan_phi", evidencia


def _escala_contador_activo(df, p_a_kw, tope_horas) -> tuple[float, dict[str, float | str]]:
    if "kwh_adelante" not in df.columns or df["kwh_adelante"].notna().sum() <= 10:
        return 1.0, {"contador": "sin lecturas; se asume kWh"}
    razon = _razon_contador_sobre_integral(df, ["kwh_adelante"], "p_raw", p_a_kw, tope_horas)
    decada = _decada_del_contador(razon)
    if decada is None:
        return 1.0, {"contador": "su avance no cuadra con la potencia; se asume kWh"}
    evidencia: dict[str, float | str] = {"energia_sobre_integral": round(razon * decada, 3)}
    if decada != 1.0:
        evidencia["contador"] = f"está en unidades distintas de kWh (x{decada:g}); poco habitual, conviene confirmarlo"
    return decada, evidencia


def _escala_contador_reactivo(df, q_a_kvar, tope_horas) -> tuple[float, dict[str, float | str]]:
    columnas = [c for c in ("kvarh_adelante", "kvarh_atras") if c in df.columns and df[c].notna().sum() > 10]
    if not columnas or "q_raw" not in df.columns:
        return 1.0, {}
    razon = _razon_contador_sobre_integral(df, columnas, "q_raw", q_a_kvar, tope_horas)
    decada = _decada_del_contador(razon)
    if decada is None:
        return 1.0, {"contador_reactivo": "su avance no cuadra con la reactiva; se asume kvarh"}
    return decada, {}


def inferir_unidades(
    df: pd.DataFrame, corriente_min: float | None = None, min_filas: int = MIN_FILAS_INFERENCIA
) -> UnidadesInferidas:
    """Infiere las unidades de UN tipo de aparato a partir de sus lecturas crudas (ver el docstring del módulo).

    `df` necesita punto, ts, p_raw, v_rs/v_st/v_rt e i_r/i_s/i_t; q_raw, kwh_adelante y kvarh_adelante son
    opcionales (sin ellos se asume kvar y kWh y la confianza baja a «media»). `corriente_min` es el umbral de
    carga en amperios; por defecto es relativo al local (20 % del percentil 90, entre 1 y 20 A). No modifica
    la entrada.
    """
    tension = _tension_media(df)
    corriente = df[["i_r", "i_s", "i_t"]].mean(axis=1)
    umbral = _umbral_corriente(corriente) if corriente_min is None else corriente_min
    aparente_kva = np.sqrt(3) * tension * corriente / 1000
    con_carga = (corriente >= umbral) & (aparente_kva > 0) & (df["p_raw"] > 0)
    if int(con_carga.sum()) < min_filas:
        raise _no_determinable(f"solo {int(con_carga.sum())} lecturas con carga; se necesitan {min_filas}")

    p_a_kw, evidencia, completa = _escala_activa(df, aparente_kva, con_carga)
    q_a_kvar, q_decision, evidencia_q = _escala_reactiva(df, p_a_kw, aparente_kva, con_carga)
    tope_horas = max(TOPE_PASO_MIN, 2 * cadencia_del_conjunto(df)) / 60
    contador_a_kwh, evidencia_c = _escala_contador_activo(df, p_a_kw, tope_horas)
    contador_reactivo, evidencia_cr = _escala_contador_reactivo(df, q_a_kvar, tope_horas)

    evidencia = evidencia | evidencia_q | evidencia_c | evidencia_cr
    contadores_estandar = "contador" not in evidencia_c and "contador_reactivo" not in evidencia_cr
    completa = completa and q_decision == "fisica" and contadores_estandar
    return UnidadesInferidas(
        p_a_kw, q_a_kvar, contador_a_kwh, "alta" if completa else "media", evidencia, contador_reactivo, q_decision
    )
