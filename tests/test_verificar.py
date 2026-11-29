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
    assert resultado == "FALLA" and "entorno" in detalle


FIRMA_NATIVA = (
    "E   SystemError: <built-in method item of numpy.ndarray object> returned NULL without setting an exception"
)


def ejecutor_con_salidas(*salidas):
    """Cada salida es (código, texto): permite simular una falla que viene del entorno por lo que imprime."""
    llamadas = []

    def ejecutar(*args):
        codigo, texto = salidas[min(len(llamadas), len(salidas) - 1)]
        llamadas.append(args)
        return subprocess.CompletedProcess(args, codigo, stdout=texto, stderr="")

    return ejecutar, llamadas


def test_un_systemerror_de_la_api_c_es_un_fallo_del_entorno_y_se_reintenta():
    # numpy/pandas devuelven NULL sin excepción en esta máquina: pytest lo reporta como un FAILED normal (código 1)
    ejecutar, llamadas = ejecutor_con_salidas((1, FIRMA_NATIVA), (0, ""))
    resultado = verificar.correr_pytest("tests/x.py", ejecutar=ejecutar)
    assert resultado.returncode == 0 and len(llamadas) == 2


def test_otro_systemerror_de_la_api_c_tambien_se_reintenta():
    texto = "SystemError: <built-in function sum> returned a result with an exception set"
    ejecutar, llamadas = ejecutor_con_salidas((1, texto), (0, ""))
    assert verificar.correr_pytest("tests/x.py", ejecutar=ejecutar).returncode == 0 and len(llamadas) == 2


def test_una_falla_normal_con_otro_texto_no_se_reintenta():
    ejecutar, llamadas = ejecutor_con_salidas((1, "E   AssertionError: assert 1 == 2"))
    assert verificar.correr_pytest("tests/x.py", ejecutar=ejecutar).returncode == 1
    assert len(llamadas) == 1


def test_si_el_systemerror_persiste_se_informa_como_problema_del_entorno():
    ejecutar, llamadas = ejecutor_con_salidas((1, FIRMA_NATIVA))
    resultado, detalle = verificar.estado({"prueba": ["tests/x.py"]}, ejecutar=ejecutar)
    assert resultado == "FALLA" and "entorno" in detalle and len(llamadas) == verificar.REINTENTOS_POR_CRASH
