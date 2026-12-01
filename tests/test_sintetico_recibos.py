"""Recibos sintéticos con verdad conocida: lo inyectado se encuentra y lo normal no genera falsas alarmas."""

import pytest

from agente_energia.recibos import verificar_recibo
from agente_energia.recibos.hallazgos import (
    hallazgos_de_calidad,
    hallazgos_de_consumo,
    hallazgos_de_precio,
    hallazgos_de_reactiva,
)
from agente_energia.recibos.leido import ReciboLeido
from agente_energia.recibos.mensual import meses_facturados
from agente_energia.sintetico.recibos import ConfigRecibos, recibos_sinteticos


def _hallazgos(recibos, bancos=()):
    meses, _ = meses_facturados(recibos)
    return [
        *hallazgos_de_consumo(meses),
        *hallazgos_de_precio(meses),
        *hallazgos_de_reactiva(meses, bancos),
        *hallazgos_de_calidad([ReciboLeido.desde_recibo(r) for r in recibos]),
    ]


def _encontrados(recibos, bancos=()) -> set[tuple[str, str | None]]:
    return {(h.tipo, h.mes) for h in _hallazgos(recibos, bancos)}


def test_los_recibos_sinteticos_cuadran_aritmeticamente_y_son_del_numero_pedido():
    recibos, _ = recibos_sinteticos(ConfigRecibos(meses=8))
    assert len(recibos) == 8
    assert all(verificar_recibo(r).veredicto == "validado" for r in recibos)


def test_la_misma_semilla_da_los_mismos_recibos():
    a, _ = recibos_sinteticos(ConfigRecibos(semilla=5))
    b, _ = recibos_sinteticos(ConfigRecibos(semilla=5))
    assert [r.model_dump() for r in a] == [r.model_dump() for r in b]


def test_sin_nada_inyectado_no_hay_ninguna_falsa_alarma():
    for semilla in range(30):
        recibos, verdad = recibos_sinteticos(ConfigRecibos(meses=8, semilla=semilla, con_reactiva=False))
        assert verdad.eventos == ()
        assert _encontrados(recibos) == set(), f"falsa alarma con la semilla {semilla}"


def test_cada_cosa_inyectada_se_encuentra_en_su_mes():
    config = ConfigRecibos(meses=8, mes_con_salto=3, mes_con_precio_alto=5, mes_con_error=6, reactiva_desde=2)
    recibos, verdad = recibos_sinteticos(config)
    encontrados = _encontrados(recibos)
    for tipo, mes in verdad.eventos:
        assert (tipo, mes) in encontrados, f"no se encontró {tipo} en {mes}"


def test_con_todo_inyectado_en_30_semillas_no_hay_falsos_positivos_ni_se_pierde_nada():
    config = dict(meses=8, mes_con_salto=3, mes_con_precio_alto=5, mes_con_error=6, reactiva_desde=2)
    for semilla in range(30):
        recibos, verdad = recibos_sinteticos(ConfigRecibos(semilla=semilla, **config))
        assert _encontrados(recibos) == set(verdad.eventos), f"difiere con la semilla {semilla}"


def test_el_precio_en_dolares_con_peajes_en_soles_se_comporta_igual():
    config = ConfigRecibos(meses=6, moneda_energia="USD", mes_con_precio_alto=4, reactiva_desde=1)
    recibos, verdad = recibos_sinteticos(config)
    assert all(verificar_recibo(r).veredicto == "validado" for r in recibos)
    assert _encontrados(recibos) == set(verdad.eventos)


@pytest.mark.parametrize("campo", ["mes_con_salto", "mes_con_precio_alto", "mes_con_error"])
def test_un_indice_de_mes_fuera_de_rango_es_un_error_accionable(campo):
    from agente_energia.errores import ErrorDatos

    with pytest.raises(ErrorDatos, match="WHY"):
        recibos_sinteticos(ConfigRecibos(meses=4, **{campo: 9}))
