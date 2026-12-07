"""El CSV de mediciones como adjunto opcional: se reconoce por contenido, llega por partes al disco y arma el local."""

import io
import threading
from pathlib import Path

import pytest

from agente_energia.agente.cliente import ClienteGuionado
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.mensajes import RespuestaLLM
from agente_energia.errores import ErrorDatos
from agente_energia.recibos.esquema import Recibo
from agente_energia.recibos.leido import ReciboLeido
from agente_energia.sintetico.generador import ConfigSintetica, generar
from agente_energia.web.adjuntos import Adjuntos, reconocer_formato
from agente_energia.web.aplicacion import construir_aplicacion
from agente_energia.web.local_en_marcha import LocalEnMarcha
from tests.recibos_ejemplos import JSON_B
from tests.test_web_adjuntos import _subir, _terminado

ezdxf = pytest.importorskip("ezdxf")

from agente_energia.sintetico.plano import escribir_plano_dxf, plano_del_local_sintetico  # noqa: E402


@pytest.fixture(scope="module")
def crudo():
    crudo, _, _ = generar(ConfigSintetica(sedes=1, dias=10, semilla=7))
    return crudo


@pytest.fixture
def csv(crudo, tmp_path) -> Path:
    ruta = tmp_path / "mediciones.csv"
    crudo.to_csv(ruta, index=False)
    return ruta


def _leer_recibos(ruta: Path):
    return ((ReciboLeido.desde_recibo(Recibo.model_validate(JSON_B), ruta.name),), ())


# --- reconocer el formato ---


@pytest.mark.parametrize(
    "contenido",
    [
        b"Fecha,Punto,kWh\n2026-04-01 00:00,M1,3.2\n",
        b"\xef\xbb\xbfFecha;Punto;kWh\r\n01/04/2026;M1;3,2\r\n",
        b"a\tb\n1\t2",
    ],
)
def test_un_csv_se_reconoce_por_su_contenido(contenido):
    assert reconocer_formato(contenido) == "csv"


@pytest.mark.parametrize(
    "contenido",
    [b"MZ\x90\x00\x03\x00binario", b"hola, una sola linea", b"hola\nsin columnas\n", b"a,b\n\x01\x02,\x03\n"],
)
def test_lo_que_no_es_un_csv_se_rechaza(contenido):
    with pytest.raises(ErrorDatos, match="CSV de mediciones"):
        reconocer_formato(contenido)


def test_un_dxf_ascii_sigue_siendo_dxf_aunque_sea_texto():
    assert reconocer_formato(b"  0\nSECTION\n  2\nHEADER\n") == "dxf"


# --- recibir por partes ---


def test_un_archivo_largo_se_copia_al_disco_por_partes(tmp_path):
    procesados = []
    adjuntos = Adjuntos(tmp_path, lambda formato, ruta, nombre: procesados.append(ruta.read_bytes()) or {})
    cuerpo = b"Fecha,Punto,kWh\n" + b"2026-04-01 00:00,M1,3.2\n" * 100_000
    adjuntos.recibir("m.csv", cuerpo[:1000], io.BytesIO(cuerpo[1000:]), len(cuerpo) - 1000)
    assert _terminado(adjuntos.estado)["adjuntos"][0]["estado"] == "listo"
    assert procesados == [cuerpo]


def test_una_subida_cortada_no_deja_nada_en_disco_ni_en_la_lista(tmp_path):
    adjuntos = Adjuntos(tmp_path, lambda *a, **k: {})
    with pytest.raises(ErrorDatos, match="se cortó"):
        adjuntos.recibir("m.csv", b"a,b\n1,2\n", io.BytesIO(b"3,4\n"), 1000)
    assert adjuntos.estado()["adjuntos"] == [] and list(tmp_path.iterdir()) == []


# --- el local ---


def test_un_local_vacio_con_un_csv_tiene_datos_y_panorama(csv):
    local = LocalEnMarcha(None, con_portada=True, nombre="Sucursal")
    resumen = local.procesar("csv", csv, "mediciones.csv")
    assert resumen["tipo"] == "mediciones" and resumen["puntos"] >= 1 and resumen["reemplaza_a"] is None
    assert local.tiene_datos and local.tiene_portada and local.ficha["nombre"] == "Sucursal"
    assert "energia_mensual" in local.registro.nombres


def test_el_csv_conserva_el_plano_y_los_recibos_ya_adjuntos(csv, tmp_path):
    local = LocalEnMarcha(None, nombre="Sucursal", leer_recibos=_leer_recibos)
    local.procesar("dxf", escribir_plano_dxf(tmp_path / "p.dxf", plano_del_local_sintetico()), "Plano.dxf")
    local.procesar("pdf", Path("b.pdf"), "B.pdf")
    resumen = local.procesar("csv", csv, "mediciones.csv")
    assert isinstance(local.contexto, ContextoLocal) and local.contexto.topologia.origen == "Plano.dxf"
    assert resumen["medidores_reconocidos"] is not None
    assert "resumen_de_recibos" in local.registro.nombres  # los recibos quedan como la fuente de lo facturado
    assert "recibos" in local.ficha


def test_un_csv_nuevo_reemplaza_las_mediciones_anteriores_y_lo_dice(crudo, csv):
    local = LocalEnMarcha(ContextoLocal.desde_crudo(crudo, nombre="Tienda"))
    assert local.procesar("csv", csv, "v1.csv")["reemplaza_a"] == "las del arranque"
    assert local.procesar("csv", csv, "v2.csv")["reemplaza_a"] == "v1.csv"
    assert local.nombre == "Tienda"


def test_un_csv_ilegible_no_deja_el_local_a_medias(crudo, tmp_path):
    local = LocalEnMarcha(ContextoLocal.desde_crudo(crudo, nombre="Tienda"))
    antes = local.contexto
    malo = tmp_path / "malo.csv"
    malo.write_text("nombre,apellido\nAna,Pérez\n", encoding="utf-8")
    with pytest.raises(ErrorDatos):
        local.procesar("csv", malo, "malo.csv")
    assert local.contexto is antes


# --- por HTTP ---


def test_por_http_un_csv_se_sube_y_arma_el_local(crudo, csv):
    cliente = ClienteGuionado([RespuestaLLM("ok", (), 1, 1, 0.1)])
    httpd = construir_aplicacion(
        ContextoLocal.desde_crudo(crudo, nombre="Tienda"), cliente, None, nombre_modelo="m", puerto=0, conversacion=True
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        estado, adjunto = _subir(httpd.server_address[1], "mediciones.csv", csv.read_bytes())
        assert estado == 202 and adjunto["formato"] == "csv"
        final = _terminado(httpd.adjuntos.estado)["adjuntos"][0]
        assert final["estado"] == "listo" and final["resumen"]["tipo"] == "mediciones"
    finally:
        httpd.shutdown()
        httpd.server_close()
