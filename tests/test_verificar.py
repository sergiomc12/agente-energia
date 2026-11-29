"""El verificador distingue un abort nativo del intérprete (entorno) de una prueba fallida y reintenta el primero."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

RUTA = Path(__file__).resolve().parent.parent / "scripts" / "verificar.py"
_especificacion = importlib.util.spec_from_file_location("verificar", RUTA)
verificar = importlib.util.module_from_spec(_especificacion)
_especificacion.loader.exec_module(verificar)

VIOLACION_DE_ACCESO = 0xC0000005  # el código sin signo con que Windows informa «access violation»


def ejecutor_con_codigos(*codigos):
    llamadas = []

    def ejecutar(*args):
        codigo = codigos[min(len(llamadas), len(codigos) - 1)]
        llamadas.append(args)
        return subprocess.CompletedProcess(args, codigo, stdout="", stderr="")

    return ejecutar, llamadas


@pytest.mark.parametrize("codigo", [VIOLACION_DE_ACCESO, 0xC0000409, -11, 139, 134])
def test_los_aborts_del_interprete_son_crashes_nativos(codigo):
    assert verificar.es_crash_nativo(codigo)


@pytest.mark.parametrize("codigo", [0, 1, 2, 3, 4, 5])
def test_los_codigos_normales_de_pytest_no_son_crashes(codigo):
    assert not verificar.es_crash_nativo(codigo)


def test_un_crash_nativo_se_reintenta_y_si_luego_pasa_es_verde():
    ejecutar, llamadas = ejecutor_con_codigos(VIOLACION_DE_ACCESO, VIOLACION_DE_ACCESO, 0)
    resultado = verificar.correr_pytest("tests/x.py", ejecutar=ejecutar)
    assert resultado.returncode == 0 and len(llamadas) == 3


def test_si_el_crash_persiste_se_devuelve_tras_los_reintentos():
    ejecutar, llamadas = ejecutor_con_codigos(VIOLACION_DE_ACCESO)
    resultado = verificar.correr_pytest("tests/x.py", ejecutar=ejecutar)
    assert verificar.es_crash_nativo(resultado.returncode) and len(llamadas) == verificar.REINTENTOS_POR_CRASH


def test_una_prueba_fallida_no_se_reintenta():
    ejecutar, llamadas = ejecutor_con_codigos(1)
    assert verificar.correr_pytest("tests/x.py", ejecutar=ejecutar).returncode == 1
    assert len(llamadas) == 1


def test_una_lista_de_pruebas_vacia_no_cuenta_como_verificada():
    # con prueba = [] pytest corría la suite completa y marcaba la funcionalidad «VERIFICADA» sin tener prueba propia
    ejecutar, llamadas = ejecutor_con_codigos(0)
    assert verificar.estado({"prueba": []}, ejecutar=ejecutar) == ("PENDIENTE", "")
    assert llamadas == []


def test_el_estado_distingue_el_crash_de_la_falla():
    ejecutar, _ = ejecutor_con_codigos(VIOLACION_DE_ACCESO)
    resultado, detalle = verificar.estado({"prueba": ["tests/x.py"]}, ejecutar=ejecutar)
    assert resultado == "FALLA" and "crash nativo" in detalle
