"""Herramientas para las preguntas libres: comparar meses, proyectar el siguiente y días fuera de lo normal.

Mismas reglas que el resto del catálogo: toda cifra con unidad la lleva en el nombre de su clave, nada de NaN, y las
frases con la dirección del cambio las escribe el código para que el modelo no pueda invertirla.
"""

import json

import pandas as pd

from agente_energia.agente.catalogo_acciones import TIPOS_DE_ANOMALIA, _anomalias, toca_los_meses
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.registro import MAX_CHARS_RESULTADO, Herramienta
from agente_energia.agente.salidas import en_cache, exigir_punto, num, raices_de, una_linea
from agente_energia.errores import ErrorDatos
from agente_energia.formato import numero_es
from agente_energia.herramientas.ahorro import valor_energia
from agente_energia.herramientas.comparacion import FRANJAS, diaria_completa, energia_diaria, energia_por_franja
from agente_energia.herramientas.energia import energia_hp_hfp, energia_por_periodo, incrementos_por_minuto
from agente_energia.herramientas.pronostico import DIAS_MINIMOS_DE_HISTORIA, proyectar

MESES = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "setiembre",
    "octubre",
    "noviembre",
    "diciembre",
)
PATRON_MES = r"^\d{4}-(0[1-9]|1[0-2])$"
AVISO_NO_LISTADAS = (
    "Hay más hallazgos en esos meses (otros medidores o severidad baja): consulta detectar_anomalias con `mes` "
    "antes de decir que no hubo."
)
PARAMETRO_MES = {"type": "string", "pattern": PATRON_MES, "description": "Mes AAAA-MM, por ejemplo 2026-05."}
PARAMETRO_PUNTO_OPCIONAL = {
    "type": "string",
    "description": "Nombre exacto de un medidor. Sin él: los medidores principales.",
}
MAX_MEDIDORES = 4
MAX_SUBMEDIDORES = 6
MAX_OTROS = 4
MAX_ANOMALIAS = 5
MAX_QUE_EMPUJAN = 2
CAMBIO_APRECIABLE_PCT = 1.0  # por debajo, un medidor consumió prácticamente lo mismo
DIFERENCIA_DE_DIAS_A_AVISAR = 2  # entre meses completos hay como mucho tres días: más es un mes a medias
ERROR_POCO_CONFIABLE_PCT = 30.0
MAX_HALLAZGOS_DE_DIAS = 8
MAX_FECHAS = 4
COBERTURA_DE_MES_COMPLETO = 0.95
DIAS_MINIMOS_DE_BASE = 20
KWH_BASE_MINIMO = 10.0  # por debajo, un 30 % más es ruido de un medidor casi parado
UMBRAL_POR_DEFECTO_PCT = 30
UMBRAL_MAXIMO_PCT = 300
SUPUESTO_DE_PROYECCION = (
    "Supone que el local sigue operando como en las últimas semanas: no considera clima, ventas, feriados nuevos ni "
    "cambios de equipos."
)
NOTA_NO_SUMAR = "No sumar medidores: un submedidor ya está dentro del medidor del que cuelga."


# --- medidores principales ---------------------------------------------------------------------------------------


def medidores_principales(contexto: ContextoLocal) -> tuple[list[str], list[str] | None]:
    """(medidores principales, medidores que sumados dan el total del local o None si no se sabe).

    Mandan los puntos de entrada configurados; si no, los medidores del plano o la jerarquía que no cuelgan de otro.
    Solo hay total sin puntos de entrada cuando un único medidor contiene a todos los demás.
    """
    if contexto.puntos_de_entrada:
        return list(contexto.puntos_de_entrada), list(contexto.puntos_de_entrada)
    if not contexto.jerarquia:
        return contexto.puntos, None
    raices = raices_de(contexto.jerarquia)
    if not raices:
        return contexto.puntos, None
    debajo, pendientes = set(raices), list(raices)
    while pendientes:
        for hijo in contexto.jerarquia.get(pendientes.pop(), ()):
            if hijo not in debajo:
                debajo.add(hijo)
                pendientes.append(hijo)
    total = raices if len(raices) == 1 and set(contexto.puntos) <= debajo else None
    return raices, total


# --- tablas cacheadas --------------------------------------------------------------------------------------------


def _mensual(contexto: ContextoLocal) -> pd.DataFrame:
    return en_cache(contexto, "energia_mensual", lambda: energia_por_periodo(contexto.df, "kwh_adelante"))


def _diaria(contexto: ContextoLocal) -> pd.DataFrame:
    return en_cache(contexto, "energia_diaria", lambda: energia_diaria(contexto.df))


def _completa(contexto: ContextoLocal) -> pd.DataFrame:
    return en_cache(
        contexto,
        "energia_diaria_completa",
        lambda: diaria_completa(contexto.df, _diaria(contexto), contexto.reporte.cadencia_min),
    )


def _contador(contexto: ContextoLocal, punto: str) -> pd.Series:
    return contexto.df.loc[contexto.df["punto"] == punto].set_index("ts")["kwh_adelante"]


def _franjas(contexto: ContextoLocal, punto: str) -> pd.DataFrame:
    return en_cache(contexto, f"franjas|{punto}", lambda: energia_por_franja(_contador(contexto, punto)))


def _parte_en_punta(contexto: ContextoLocal, punto: str) -> float:
    """Qué fracción de la energía de un punto cae en hora punta (para valorar kWh en soles)."""

    def calcular() -> float:
        tabla = energia_hp_hfp(incrementos_por_minuto(_contador(contexto, punto)), contexto.calendario)
        total = float(tabla["hp_kwh"].sum() + tabla["hfp_kwh"].sum())
        return float(tabla["hp_kwh"].sum()) / total if total > 0 else 0.0

    return en_cache(contexto, f"parte_en_punta|{punto}", calcular)


def _soles(contexto: ContextoLocal, punto: str, kwh: float) -> float | None:
    if contexto.tarifa is None or kwh < 0:
        return None
    parte = _parte_en_punta(contexto, punto)
    return num(valor_energia(kwh * parte, kwh * (1 - parte), contexto.tarifa).con_igv, 2)


def _dias_del_mes_con_datos(contexto: ContextoLocal, mes: pd.Period, punto: str | None = None) -> int:
    """Días del mes con alguna lectura: de un medidor, o de cualquiera si no se dice cuál."""
    diaria = _diaria(contexto)
    del_mes = diaria[diaria.index.to_period("M") == mes]
    if punto is None:
        return int(del_mes.notna().any(axis=1).sum())
    return int(del_mes[punto].notna().sum())


def _dias_cubiertos(contexto: ContextoLocal, punto: str, mes: pd.Period) -> int:
    """Días del mes entre la primera y la última lectura del medidor: sobre ellos se reparte su energía, huecos
    incluidos."""
    con_datos = _diaria(contexto)[punto].dropna()
    if con_datos.empty:
        return 0
    desde, hasta = max(con_datos.index.min(), mes.start_time), min(con_datos.index.max(), mes.end_time.normalize())
    return max((hasta - desde).days + 1, 0)


def _mes_completo(contexto: ContextoLocal, mes: pd.Period, punto: str) -> bool:
    return _dias_del_mes_con_datos(contexto, mes, punto) >= COBERTURA_DE_MES_COMPLETO * mes.days_in_month


def _nombre_de_mes(mes: pd.Period, con_anio: bool = False) -> str:
    return f"{MESES[mes.month - 1]} de {mes.year}" if con_anio else MESES[mes.month - 1]


def _exigir_mes_con_datos(contexto: ContextoLocal, mes: str) -> pd.Period:
    periodo = pd.Period(mes, freq="M")
    disponibles = [str(m) for m in _mensual(contexto).index]
    if mes not in disponibles:
        raise ErrorDatos(
            f"ERROR: no hay datos del mes {mes}.\n"
            "WHY: solo se puede comparar lo que se midió.\n"
            f"FIX: usar uno de estos meses: {', '.join(disponibles)}."
        )
    return periodo


# --- comparar_meses ----------------------------------------------------------------------------------------------


def _por_dia(contexto: ContextoLocal, punto: str, mes: pd.Period) -> float | None:
    serie = _completa(contexto)[punto]
    del_mes = serie[serie.index.to_period("M") == mes].dropna()
    return float(del_mes.mean()) if len(del_mes) else None


def _cambio(contexto: ContextoLocal, punto: str, a: pd.Period, b: pd.Period) -> dict:
    mensual = _mensual(contexto)[punto]
    kwh_a, kwh_b = mensual.get(a), mensual.get(b)
    dia_a, dia_b = _por_dia(contexto, punto, a), _por_dia(contexto, punto, b)
    hay = pd.notna(kwh_a) and pd.notna(kwh_b)
    hay_dia = dia_a is not None and dia_b is not None
    return {
        "punto": una_linea(punto),
        "kwh_a": num(kwh_a),
        "kwh_b": num(kwh_b),
        "diferencia_kwh": num(kwh_b - kwh_a) if hay else None,
        "diferencia_pct": num(100 * (kwh_b - kwh_a) / kwh_a) if hay and kwh_a > 0 else None,
        "kwh_por_dia_a": num(dia_a),
        "kwh_por_dia_b": num(dia_b),
        "diferencia_kwh_por_dia": num(dia_b - dia_a) if hay_dia else None,
        "diferencia_por_dia_pct": num(100 * (dia_b - dia_a) / dia_a) if hay_dia and dia_a > 0 else None,
    }


def _mas_o_menos(valor: float) -> str:
    return "más" if valor > 0 else "menos"


def _direccion(cambio: dict) -> int:
    """1 si el medidor subió, -1 si bajó, 0 si casi no cambió (mirando el promedio por día cuando lo hay)."""
    por_dia, pct = cambio["diferencia_kwh_por_dia"], cambio["diferencia_por_dia_pct"]
    if por_dia is None:
        por_dia, pct = cambio["diferencia_kwh"], cambio["diferencia_pct"]
    if por_dia is None or not por_dia or (pct is not None and abs(pct) < CAMBIO_APRECIABLE_PCT):
        return 0
    return 1 if por_dia > 0 else -1


def _con_pct(texto: str, pct: float | None) -> str:
    return texto if pct is None else f"{texto} ({numero_es(abs(pct), 1)} %)"


def _frase(cambio: dict, a: pd.Period, b: pd.Period, dias: tuple[int, int], empujan: list[dict]) -> str:
    """La frase ya redactada: el modelo la copia y no puede invertir el sentido ni confundir total con promedio.
    `dias` son los días con datos de ESTE medidor en cada mes."""
    total, por_dia = cambio["diferencia_kwh"], cambio["diferencia_kwh_por_dia"]
    mes_a, mes_b, nombre = _nombre_de_mes(a), _nombre_de_mes(b), cambio["punto"]
    if total is None:
        return f"No hay datos suficientes de «{nombre}» para comparar {mes_a} y {mes_b}."
    del_total = _con_pct(f"{numero_es(abs(total))} kWh {_mas_o_menos(total)}", cambio["diferencia_pct"])
    cuantos_dias = f"{mes_b} tiene {dias[1]} días con datos y {mes_a} {dias[0]}"
    if por_dia is None:
        texto = (
            f"En {mes_b} «{nombre}» consumió en total {del_total} que en {mes_a} ({cuantos_dias}); no hay días "
            "completos suficientes para comparar por día."
        )
    else:
        del_dia = _con_pct(f"{numero_es(abs(por_dia))} kWh {_mas_o_menos(por_dia)}", cambio["diferencia_por_dia_pct"])
        if not _direccion(cambio):
            apenas = f"{numero_es(abs(por_dia))} kWh {_mas_o_menos(por_dia)}"
            detalle = f" (apenas {apenas})" if round(abs(por_dia)) else ""
            texto = f"«{nombre}»: por día, {mes_b} consumió prácticamente lo mismo que {mes_a}{detalle}."
            if round(abs(total)):
                texto += f" En total salió {del_total}" + (f" porque {cuantos_dias}." if dias[0] != dias[1] else ".")
        elif total * por_dia < 0:  # el total engaña porque los meses no tienen los mismos días
            texto = (
                f"«{nombre}»: por día, {mes_b} consumió {del_dia} que {mes_a}. En total salió {del_total} "
                f"porque {cuantos_dias}."
            )
        else:
            texto = (
                f"En {mes_b} «{nombre}» consumió {del_total} que en {mes_a}; "
                f"por día, {numero_es(abs(por_dia))} kWh {_mas_o_menos(por_dia)}."
            )
            if abs(dias[0] - dias[1]) > DIFERENCIA_DE_DIAS_A_AVISAR:
                texto += f" Ojo: {cuantos_dias}."
    if empujan:
        partes = [
            f"«{h['punto']}» ({numero_es(abs(h['diferencia_kwh_por_dia']))} kWh "
            f"{_mas_o_menos(h['diferencia_kwh_por_dia'])} por día)"
            for h in empujan
        ]
        texto += f" Lo que más empuja en ese sentido: {' y '.join(partes)}."
    return texto


def _que_empuja(contexto: ContextoLocal, punto: str, cambio: dict, a: pd.Period, b: pd.Period) -> list[dict]:
    """Los submedidores que se movieron en el mismo sentido que su medidor, de mayor a menor."""
    sentido = _direccion(cambio)
    hijos = [_cambio(contexto, h, a, b) for h in contexto.jerarquia.get(punto, ())]
    mismos = [h for h in hijos if sentido and _direccion(h) == sentido and h["diferencia_kwh_por_dia"] is not None]
    return sorted(mismos, key=_tamanio_del_cambio, reverse=True)[:MAX_QUE_EMPUJAN]


def _total_al_reves(comparables: list[dict], sentido: int) -> str | None:
    """En qué medidores el total del mes va en contra del promedio por día. Se nombran para que el modelo no
    extienda el «en total salió menos» de uno a todos."""
    del_sentido = [c for c in comparables if _direccion(c) == sentido]
    al_reves = [c for c in del_sentido if (c["diferencia_kwh"] or 0) * sentido < 0]
    if not al_reves:
        return None
    por_dia, en_total = ("más", "menos") if sentido > 0 else ("menos", "más")
    solo = "solo " if len(al_reves) < len(del_sentido) else ""
    nombres = " y ".join(f"«{c['punto']}»" for c in al_reves)
    return (
        f"De los que consumieron {por_dia} por día, en total hubo {en_total} consumo {solo}en {nombres}, porque los "
        "meses no tienen los mismos días con datos."
    )


def _conclusion(cambios: list[dict], a: pd.Period, b: pd.Period) -> str:
    comparables = [c for c in cambios if c["diferencia_kwh_por_dia"] is not None]

    def lista(sentido: int) -> str:
        return " y ".join(f"«{c['punto']}»" for c in comparables if _direccion(c) == sentido)

    suben, bajan, iguales = lista(1), lista(-1), lista(0)
    partes = []
    if suben:
        partes.append(f"más que {_nombre_de_mes(a)} en {suben}")
    if bajan:
        partes.append(f"menos {'' if suben else f'que {_nombre_de_mes(a)} '}en {bajan}")
    if iguales:
        sin_mas = f"prácticamente lo mismo que {_nombre_de_mes(a)} en {iguales}"
        partes.append(f"sin cambios apreciables en {iguales}" if partes else sin_mas)
    frases = [f"Por día, {_nombre_de_mes(b)} consumió {'; y '.join(partes)}."] if partes else []
    frases += [f for sentido in (1, -1) if (f := _total_al_reves(comparables, sentido))]
    sin_datos = " y ".join(f"«{c['punto']}»" for c in cambios if c["diferencia_kwh_por_dia"] is None)
    if sin_datos:
        frases.append(f"No hay datos suficientes para comparar por día {sin_datos}.")
    return " ".join(frases) or "No hay datos suficientes para comparar esos dos meses."


def _mayor_cambio(contexto: ContextoLocal, puntos: list[str], a: pd.Period, b: pd.Period) -> dict:
    """La respuesta a «¿qué tablero lo explica más?», ya redactada."""
    hijos = [(padre, _cambio(contexto, h, a, b)) for padre in puntos for h in contexto.jerarquia.get(padre, ())]
    hijos = [(padre, c) for padre, c in hijos if _direccion(c) and c["diferencia_kwh_por_dia"] is not None]
    if not hijos:
        return {}
    padre, cambio = max(hijos, key=lambda par: _tamanio_del_cambio(par[1]))
    por_dia = cambio["diferencia_kwh_por_dia"]
    return {
        "mayor_cambio": (
            f"El submedidor que más cambió es «{cambio['punto']}» ({numero_es(abs(por_dia))} kWh "
            f"{_mas_o_menos(por_dia)} por día), que cuelga de «{una_linea(padre)}»."
        )
    }


def _por_franja(contexto: ContextoLocal, punto: str, a: pd.Period, b: pd.Period) -> list[dict]:
    tabla = _franjas(contexto, punto)
    dias_a, dias_b = _dias_cubiertos(contexto, punto, a), _dias_cubiertos(contexto, punto, b)
    if a not in tabla.index or b not in tabla.index or not dias_a or not dias_b:
        return []
    filas = []
    for franja in FRANJAS:
        dia_a, dia_b = float(tabla.at[a, franja]) / dias_a, float(tabla.at[b, franja]) / dias_b
        filas.append(
            {
                "franja": franja,
                "kwh_por_dia_a": num(dia_a),
                "kwh_por_dia_b": num(dia_b),
                "diferencia_kwh_por_dia": num(dia_b - dia_a),
            }
        )
    return filas


def _tamanio_del_cambio(cambio: dict) -> float:
    return abs(cambio["diferencia_kwh_por_dia"] or 0.0)


def _submedidores(contexto: ContextoLocal, punto: str, a: pd.Period, b: pd.Period) -> dict:
    hijos = list(contexto.jerarquia.get(punto, ()))
    if not hijos:
        return {}
    cambios = sorted((_cambio(contexto, h, a, b) for h in hijos), key=_tamanio_del_cambio, reverse=True)
    claves = ("punto", "kwh_a", "kwh_b", "diferencia_kwh", "diferencia_kwh_por_dia")
    salida: dict = {"cambio_en_sus_submedidores": [{k: c[k] for k in claves} for c in cambios[:MAX_SUBMEDIDORES]]}
    del_padre = _cambio(contexto, punto, a, b)["diferencia_kwh"]
    if del_padre is not None and all(c["diferencia_kwh"] is not None for c in cambios):
        salida["diferencia_sin_submedidor_kwh"] = num(del_padre - sum(c["diferencia_kwh"] for c in cambios))
    return salida


def _tipos_de_dia(contexto: ContextoLocal, mes: pd.Period) -> dict:
    fechas = pd.date_range(mes.start_time, periods=mes.days_in_month, freq="D")
    feriado = fechas.isin(pd.DatetimeIndex(list(contexto.calendario.feriados)))
    return {
        "lunes_a_viernes": int(((fechas.dayofweek < 5) & ~feriado).sum()),
        "sabados": int(((fechas.dayofweek == 5) & ~feriado).sum()),
        "domingos": int(((fechas.dayofweek == 6) & ~feriado).sum()),
        "feriados": int(feriado.sum()),
    }


def _anomalias_de(contexto: ContextoLocal, puntos: set[str], meses: tuple[pd.Period, ...]) -> tuple[list[dict], int]:
    """Las anomalías que conviene contar junto a la comparación y cuántas más hubo en esos meses sin listarse."""
    del_periodo = [h for h in _anomalias(contexto).hallazgos if toca_los_meses(h, meses)]
    elegidos = [h for h in del_periodo if h.punto in puntos and h.severidad != "baja"]
    elegidos.sort(key=lambda h: -float(h.evidencia.get("exceso_kwh", 0) or 0))
    elegidos = elegidos[:MAX_ANOMALIAS]
    sin_listar = sum(h.tipo in TIPOS_DE_ANOMALIA for h in del_periodo) - sum(
        h.tipo in TIPOS_DE_ANOMALIA for h in elegidos
    )
    listadas = [
        {
            "punto": una_linea(h.punto),
            "severidad": h.severidad,
            "desde": pd.Timestamp(h.inicio).strftime("%Y-%m-%d"),
            "hasta": pd.Timestamp(h.fin or h.inicio).strftime("%Y-%m-%d"),
            "que_paso": una_linea(h.explicacion, 220),
        }
        for h in elegidos
    ]
    return listadas, sin_listar


def comparar_meses(contexto: ContextoLocal, mes_a: str, mes_b: str, punto: str | None = None) -> dict:
    a, b = _exigir_mes_con_datos(contexto, mes_a), _exigir_mes_con_datos(contexto, mes_b)
    if punto is not None:
        exigir_punto(contexto, punto)
    principales, total = medidores_principales(contexto)
    elegidos = [punto] if punto else principales
    # se comparan todos y se detallan los que más se movieron: ninguno queda fuera por orden alfabético
    todos = sorted(((p, _cambio(contexto, p, a, b)) for p in elegidos), key=lambda par: -_tamanio_del_cambio(par[1]))
    detallados = todos[:MAX_MEDIDORES]
    nombres, cambios = [p for p, _ in detallados], [c for _, c in detallados]
    dias = (_dias_del_mes_con_datos(contexto, a), _dias_del_mes_con_datos(contexto, b))
    medidores = []
    for nombre, cambio in detallados:
        propios = (_dias_del_mes_con_datos(contexto, a, nombre), _dias_del_mes_con_datos(contexto, b, nombre))
        medidores.append(
            {
                "frase": _frase(cambio, a, b, propios, _que_empuja(contexto, nombre, cambio, a, b)),
                **cambio,
                "por_franja_horaria": _por_franja(contexto, nombre, a, b),
                **_submedidores(contexto, nombre, a, b),
            }
        )
    mostrados = set(nombres)
    mostrados |= {h for n in nombres for h in contexto.jerarquia.get(n, ())}
    sin_detallar = len(todos) - len(detallados)
    anomalias, sin_listar = _anomalias_de(contexto, mostrados, (a, b))
    salida = {
        "conclusion": _conclusion(cambios, a, b),
        **({"medidores_sin_detallar": sin_detallar} if sin_detallar else {}),
        **_mayor_cambio(contexto, nombres, a, b),
        "a_es": f"{_nombre_de_mes(a, True)} ({mes_a})",
        "b_es": f"{_nombre_de_mes(b, True)} ({mes_b})",
        "diferencias": "b menos a: positivo significa que en b se consumió más",
        "dias_con_datos_a": dias[0],
        "dias_con_datos_b": dias[1],
        "tipos_de_dia_a": _tipos_de_dia(contexto, a),
        "tipos_de_dia_b": _tipos_de_dia(contexto, b),
        "medidores": medidores,
        "anomalias_en_esos_meses": anomalias,
        "hallazgos_no_listados_en_esos_meses": sin_listar,
        **({"aviso_de_anomalias": AVISO_NO_LISTADAS} if sin_listar and not anomalias else {}),
        "nota": NOTA_NO_SUMAR
        + " Los kWh del mes dependen de cuántos días tiene: para saber si se consumió más, mira también el promedio "
        "por día.",
    }
    if punto is None:
        otros = [_cambio(contexto, p, a, b) for p in contexto.puntos if p not in mostrados]
        otros.sort(key=_tamanio_del_cambio, reverse=True)
        salida["otros_medidores"] = [
            {k: c[k] for k in ("punto", "diferencia_kwh", "diferencia_kwh_por_dia")} for c in otros[:MAX_OTROS]
        ]
        if total and len(total) > 1:
            suma = _mensual(contexto)[total].sum(axis=1, min_count=len(total))
            salida["total_del_local"] = {
                "kwh_a": num(suma.get(a)),
                "kwh_b": num(suma.get(b)),
                "diferencia_kwh": num(suma.get(b) - suma.get(a)),
            }
        elif not total:
            salida["sin_total"] = "No se sabe qué medidores suman el total del local: se comparan por separado."
    return _que_quepa(salida)


def _que_quepa(salida: dict) -> dict:
    """En un local grande se quita detalle, nunca medidores: el recorte general partiría la lista y la conclusión
    seguiría nombrando medidores de los que ya no habría frase. Se empieza por los que menos cambiaron."""
    for clave in ("por_franja_horaria", "cambio_en_sus_submedidores", "otros_medidores"):
        for posicion in reversed(range(len(salida["medidores"]))):
            if len(json.dumps(salida, ensure_ascii=False, default=str)) <= MAX_CHARS_RESULTADO:
                return salida
            if clave == "otros_medidores":
                return {k: v for k, v in salida.items() if k != clave}
            medidores = list(salida["medidores"])
            medidores[posicion] = {k: v for k, v in medidores[posicion].items() if k != clave}
            salida = {**salida, "medidores": medidores}
    return salida


# --- proyectar_consumo -------------------------------------------------------------------------------------------


def _mes_siguiente(contexto: ContextoLocal) -> pd.Period:
    ultimo = contexto.reporte.hasta
    mes = ultimo.to_period("M")
    return mes + 1 if (ultimo + pd.Timedelta(days=1)).to_period("M") != mes else mes


def _rango(kwh: float, error_pct: float | None) -> dict:
    """El rango sale del error medido; sin meses de prueba no hay rango que dar (no es un error de cero)."""
    if error_pct is None:
        return {"sin_rango": "No hubo meses anteriores con los que medir el error: no se puede dar un rango."}
    rango = {
        "kwh_minimo_estimado": num(max(0.0, kwh * (1 - error_pct / 100)), 0),
        "kwh_maximo_estimado": num(kwh * (1 + error_pct / 100), 0),
    }
    if error_pct > ERROR_POCO_CONFIABLE_PCT:
        rango["advertencia"] = "El error de prueba es muy alto: esta proyección es poco confiable."
    return rango


def _frase_de_proyeccion(fila: dict) -> str:
    """El sentido del error lo escribe el código: el modelo llegó a decir «menos» donde lo medido fue más."""
    punto, proyectado = f"«{fila['punto']}»", numero_es(fila["kwh_proyectado"], 0)
    if "kwh_medido_en_ese_mes" not in fila:
        rango = ""
        if "kwh_minimo_estimado" in fila:
            rango = (
                f" (entre {numero_es(fila['kwh_minimo_estimado'], 0)} y "
                f"{numero_es(fila['kwh_maximo_estimado'], 0)} kWh)"
            )
        return f"{punto}: se proyectan {proyectado} kWh{rango}."
    error = fila["error_contra_lo_medido_pct"]
    sentido = "POR DEBAJO" if error < 0 else "POR ENCIMA"
    return (
        f"{punto}: se proyectaron {proyectado} kWh y se midieron {numero_es(fila['kwh_medido_en_ese_mes'], 0)} kWh: "
        f"la proyección quedó {numero_es(abs(error), 1)} % {sentido} de lo medido."
    )


def _fila_proyectada(contexto: ContextoLocal, punto: str, mes: pd.Period) -> dict | None:
    proyeccion = proyectar(_completa(contexto)[punto], mes)
    if proyeccion is None:
        return None
    mensual = _mensual(contexto)[punto]
    fila = {
        "punto": una_linea(punto),
        "kwh_proyectado": num(proyeccion.kwh, 0),
        **_rango(proyeccion.kwh, proyeccion.error_medio_pct),
        "metodo": proyeccion.metodo,
        "error_medio_de_prueba_pct": num(proyeccion.error_medio_pct),
        "meses_de_prueba": list(proyeccion.meses_de_prueba),
    }
    anterior = mes - 1
    if anterior in mensual.index and _mes_completo(contexto, anterior, punto) and mensual[anterior] > 0:
        fila["mes_anterior"] = str(anterior)
        fila["kwh_del_mes_anterior"] = num(mensual[anterior], 0)
        fila["cambio_contra_el_anterior_pct"] = num(100 * (proyeccion.kwh - mensual[anterior]) / mensual[anterior])
    soles = _soles(contexto, punto, proyeccion.kwh)
    if soles is not None:
        fila["soles_de_energia"] = soles
    if mes in mensual.index and _mes_completo(contexto, mes, punto) and mensual[mes] > 0:
        fila["kwh_medido_en_ese_mes"] = num(mensual[mes], 0)
        fila["error_contra_lo_medido_pct"] = num(100 * (proyeccion.kwh - mensual[mes]) / mensual[mes])
    return {"punto": fila["punto"], "frase": _frase_de_proyeccion(fila), **fila}


def proyectar_consumo(contexto: ContextoLocal, mes: str | None = None, punto: str | None = None) -> dict:
    if punto is not None:
        exigir_punto(contexto, punto)
    objetivo = pd.Period(mes, freq="M") if mes else _mes_siguiente(contexto)
    principales, total = medidores_principales(contexto)
    elegidos = [punto] if punto else principales
    filas = [f for f in (_fila_proyectada(contexto, p, objetivo) for p in elegidos) if f is not None]
    filas.sort(key=lambda f: -(f["kwh_proyectado"] or 0))
    if not filas:
        return {
            "estado": "no_determinable",
            "mes_proyectado": str(objetivo),
            "motivo": f"Para proyectar hacen falta al menos {DIAS_MINIMOS_DE_HISTORIA} días completos anteriores.",
        }
    salida = {
        "estado": "ok",
        "mes_proyectado": str(objetivo),
        "mes_proyectado_es": _nombre_de_mes(objetivo, True),
        "se_calculo_solo_con_datos_anteriores_a_ese_mes": True,
        "medidores": filas[:MAX_MEDIDORES],
        **({"medidores_sin_mostrar": len(filas) - MAX_MEDIDORES} if len(filas) > MAX_MEDIDORES else {}),
        "supuesto": SUPUESTO_DE_PROYECCION,
        "nota": (
            "El rango sale del error medio al predecir meses ya conocidos: no es una garantía. «soles_de_energia» "
            "valora solo la energía, con IGV; no incluye demanda ni cargos fijos."
        ),
    }
    if punto is None and total and len(total) == len(filas) > 1:
        salida["total_del_local"] = {"kwh_proyectado": num(sum(f["kwh_proyectado"] for f in filas), 0)}
    elif punto is None and not total and len(filas) > 1:
        salida["sin_total"] = "No se sabe qué medidores suman el total del local: cada uno se proyecta por separado."
    return salida


# --- dias_sobre_la_base ------------------------------------------------------------------------------------------


def _base_de(contexto: ContextoLocal, punto: str, mes: pd.Period) -> float | None:
    """El promedio diario del mes anterior, o None si ese mes no sirve de base."""
    serie = _completa(contexto)[punto]
    anterior = serie[serie.index.to_period("M") == mes - 1].dropna()
    if len(anterior) < DIAS_MINIMOS_DE_BASE or anterior.mean() < KWH_BASE_MINIMO:
        return None
    return float(anterior.mean())


def _hallazgo_de_dias(contexto: ContextoLocal, punto: str, mes: pd.Period, umbral_pct: float) -> dict | None:
    base = _base_de(contexto, punto, mes)
    if base is None:
        return None
    serie = _completa(contexto)[punto]
    del_mes = serie[serie.index.to_period("M") == mes].dropna()
    arriba = del_mes[del_mes > base * (1 + umbral_pct / 100)]
    if arriba.empty:
        return None
    exceso = float((arriba - base).sum())
    peores = arriba.sort_values(ascending=False)
    hallazgo = {
        "punto": una_linea(punto),
        "mes": str(mes),
        "kwh_base_por_dia": num(base),
        "dias_sobre_el_umbral": int(len(arriba)),
        "primer_dia": arriba.index.min().strftime("%Y-%m-%d"),
        "ultimo_dia": arriba.index.max().strftime("%Y-%m-%d"),
        "dias_mas_altos": [
            {"fecha": fecha.strftime("%Y-%m-%d"), "kwh": num(kwh)} for fecha, kwh in peores.iloc[:MAX_FECHAS].items()
        ],
        "kwh_de_exceso": num(exceso, 0),
    }
    soles = _soles(contexto, punto, exceso)
    if soles is not None:
        hallazgo["soles_de_exceso"] = soles
    return hallazgo


def dias_sobre_la_base(
    contexto: ContextoLocal,
    mes: str | None = None,
    punto: str | None = None,
    umbral_pct: float = UMBRAL_POR_DEFECTO_PCT,
) -> dict:
    if not 0 < umbral_pct <= UMBRAL_MAXIMO_PCT:
        raise ErrorDatos(
            f"ERROR: umbral_pct debe estar entre 0 y {UMBRAL_MAXIMO_PCT} y llegó {umbral_pct!r}.\n"
            "WHY: es cuánto más que el promedio del mes anterior debe consumir un día para contarlo.\n"
            f"FIX: usar {UMBRAL_POR_DEFECTO_PCT} (el criterio de referencia) u otro porcentaje positivo."
        )
    if punto is not None:
        exigir_punto(contexto, punto)
    meses = list(_mensual(contexto).index)
    if mes is not None:
        elegido = _exigir_mes_con_datos(contexto, mes)
        if elegido - 1 not in meses:
            raise ErrorDatos(
                f"ERROR: no hay datos del mes anterior a {mes}.\n"
                "WHY: la base de comparación es el promedio diario del mes anterior.\n"
                f"FIX: pedir un mes posterior a {meses[0]}."
            )
        meses_a_revisar = [elegido]
    else:
        meses_a_revisar = [m for m in meses if m - 1 in meses]
    puntos = [punto] if punto else contexto.puntos
    if not any(_base_de(contexto, p, m) is not None for m in meses_a_revisar for p in puntos):
        return {
            "estado": "no_determinable",
            "motivo": (
                f"Hace falta un mes anterior con al menos {DIAS_MINIMOS_DE_BASE} días completos y consumo del medidor: "
                "no se puede decir si hubo días raros."
            ),
        }
    hallazgos = [
        h for m in meses_a_revisar for p in puntos if (h := _hallazgo_de_dias(contexto, p, m, umbral_pct)) is not None
    ]
    hallazgos.sort(key=lambda h: -(h["kwh_de_exceso"] or 0))
    return {
        "regla": (
            f"Un día cuenta si consume más de un {numero_es(umbral_pct)} % sobre el promedio diario del mes anterior "
            "del mismo medidor."
        ),
        "meses_revisados": [str(m) for m in meses_a_revisar],
        "total_hallazgos": len(hallazgos),
        "mostrados": min(len(hallazgos), MAX_HALLAZGOS_DE_DIAS),
        "hallazgos": hallazgos[:MAX_HALLAZGOS_DE_DIAS],
        "nota": (
            "Ordenados por energía de exceso. Un hecho de un submedidor aparece también en el medidor del que cuelga. "
            "La regla no ve lo que ya era alto el mes anterior: para eso está detectar_anomalias."
        ),
    }


# --- armado ------------------------------------------------------------------------------------------------------


def herramientas_de_comparacion(contexto: ContextoLocal) -> list[Herramienta]:
    def con_contexto(funcion):
        return lambda **argumentos: funcion(contexto, **argumentos)

    return [
        Herramienta(
            "comparar_meses",
            "Compara el consumo de dos meses y explica la diferencia: cuánto más o menos (total y por día), en qué "
            "franja horaria, en qué submedidor y qué anomalías hubo. Úsala para «¿por qué en X consumí más/menos que "
            "en Y?». `a` es el mes de referencia y `b` el que se compara contra él.",
            {
                "type": "object",
                "properties": {"mes_a": PARAMETRO_MES, "mes_b": PARAMETRO_MES, "punto": PARAMETRO_PUNTO_OPCIONAL},
                "required": ["mes_a", "mes_b"],
            },
            con_contexto(comparar_meses),
        ),
        Herramienta(
            "proyectar_consumo",
            "Proyecta cuánta energía se consumirá en un mes (por defecto, el siguiente al último con datos), con su "
            "rango y el error medido en meses anteriores. Si el mes ya se midió, compara la proyección con lo real.",
            {"type": "object", "properties": {"mes": PARAMETRO_MES, "punto": PARAMETRO_PUNTO_OPCIONAL}},
            con_contexto(proyectar_consumo),
        ),
        Herramienta(
            "dias_sobre_la_base",
            "Días que consumieron más que el promedio diario del mes anterior en más de un porcentaje (30 % por "
            "defecto), por medidor, con la energía de exceso. Sirve para «¿hubo días raros?» o «¿qué se disparó?».",
            {
                "type": "object",
                "properties": {
                    "mes": PARAMETRO_MES,
                    "punto": PARAMETRO_PUNTO_OPCIONAL,
                    "umbral_pct": {"type": "number"},
                },
            },
            con_contexto(dias_sobre_la_base),
        ),
    ]
