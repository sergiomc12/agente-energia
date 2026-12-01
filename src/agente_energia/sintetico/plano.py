"""Planos unifilares sintéticos (DXF) para pruebas y para probar `--unifilar` sin datos de nadie.

El cuadro de alimentadores que dibuja reproduce el diseño de uno real (etiquetas de fila a la izquierda, una columna por
tablero, nombres escalonados en dos alturas) con coordenadas y alturas de texto a elección de quien llama: así las
pruebas comprueban que el lector no depende de las medidas de un plano concreto. Todas las potencias son inventadas.
"""

from collections.abc import Sequence
from pathlib import Path

from agente_energia.errores import ErrorDatos
from agente_energia.unifilar.texto import TextoPlano

ETIQUETAS = (
    ("ALIMENTADOR N°", "indice"),
    ("TABLERO", "nombre"),
    ("POT. (Alumbrado kW)", None),
    ("POT. TOTAL (Kw)", "potencia"),
    ("PROTECCIÓN (A)", "proteccion"),
    ("CORRIENTE (A)", "corriente"),
    ("LARGO (m)", "largo"),
    ("Vp (%)", "caida"),
)
# el local sintético de la demostración: (punto de medición, potencia de diseño inventada en kW)
ALIMENTADORES_DEL_LOCAL_SINTETICO = (("S1 Chiller", 275.0), ("S1 Alumbrado 1", 130.0), ("S1 Alumbrado 2", 86.0))
GENERAL_DEL_LOCAL_SINTETICO = "S1 General"
EQUIPAMIENTO_DE_EJEMPLO = ("TR-1 630kVA 22.9/0.40 kV", "100 KVAR,380V, 60Hz", "1250/5A", "2000/5A")


def tabla_de_alimentadores(
    nombres: Sequence[str],
    potencias: Sequence[str],
    *,
    general: str | None = "TG-A",
    x0: float = 100.0,
    y0: float = 200.0,
    paso_columna: float = 14.0,
    paso_fila: float = 3.1,
    altura: float = 1.3,
    escala: float = 1.0,
    capa: str = "CUADRO",
    etiqueta_nombre: bool = True,
) -> list[TextoPlano]:
    """Textos de un cuadro con una columna por nombre; `escala` agranda todo el dibujo (otra unidad de dibujo).

    Con `etiqueta_nombre=False` la fila de nombres existe pero su etiqueta «TABLERO» no está dibujada (pasa en planos
    reales: la cabecera queda sin rótulo y hay que inferirla).
    """
    s = escala
    textos: list[TextoPlano] = []
    filas: dict[str, float] = {}
    for i, (etiqueta, clave) in enumerate(ETIQUETAS):
        y = (y0 - i * paso_fila) * s
        if clave is not None:
            filas[clave] = y
        if clave == "nombre" and not etiqueta_nombre:
            continue
        textos.append(TextoPlano(etiqueta, x0 * s, y, capa, altura * s))
    primera_columna = x0 + 38.0
    for j, nombre in enumerate(nombres):
        x = (primera_columna + j * paso_columna) * s
        escalon = -1.0 if j % 2 else 0.0  # los nombres alternan de altura, como en un plano real
        textos.append(TextoPlano(str(j + 1), x, filas["indice"] - 0.4 * s, capa, altura * s))
        textos.append(TextoPlano(nombre, x - 3.0 * s, filas["nombre"] + escalon * s, capa, altura * s))
        textos.append(TextoPlano(potencias[j], x, filas["potencia"] - 0.3 * s, capa, altura * s))
        textos.append(TextoPlano("250.0", x - 1.5 * s, filas["proteccion"], capa, altura * s))
        textos.append(TextoPlano("75.5", x - 1.0 * s, filas["corriente"], capa, altura * s))
        textos.append(TextoPlano("45", x, filas["largo"], capa, altura * s))
        textos.append(TextoPlano("0.66", x - 0.5 * s, filas["caida"], capa, altura * s))
    if general is not None:
        y_titulo = (y0 - (len(ETIQUETAS) - 1) * paso_fila - 11.0) * s
        titulo = f"%%UTABLERO ELÉCTRICO {general} (TIENDA)"
        textos.append(TextoPlano(titulo, (x0 + 40.0) * s, y_titulo, "SE", altura * s))
        textos.append(TextoPlano("%%UDIAGRAMA UNIFILAR", (x0 + 60.0) * s, y_titulo - 14.0 * s, "SE", altura * s))
    return textos


def plano_del_local_sintetico() -> list[TextoPlano]:
    """El plano del local de la demostración: un cuadro para `S1 General` y el equipamiento que un unifilar menciona."""
    nombres = [nombre for nombre, _ in ALIMENTADORES_DEL_LOCAL_SINTETICO]
    potencias = [f"{kw:g}" for _, kw in ALIMENTADORES_DEL_LOCAL_SINTETICO]
    textos = tabla_de_alimentadores(nombres, potencias, general=GENERAL_DEL_LOCAL_SINTETICO)
    fuera_de_la_tabla = [
        TextoPlano(texto, 400.0, 300.0 - 6.0 * i, "ESQUEMA", 1.3) for i, texto in enumerate(EQUIPAMIENTO_DE_EJEMPLO)
    ]
    return [*textos, *fuera_de_la_tabla]


def escribir_plano_dxf(ruta: str | Path, textos: Sequence[TextoPlano]) -> Path:
    """Escribe los textos en un DXF (necesita `ezdxf`, del extra «unifilar»)."""
    try:
        import ezdxf
    except ImportError as error:
        raise ErrorDatos(
            "ERROR: falta la biblioteca ezdxf para escribir un plano DXF.\n"
            "WHY: es una dependencia opcional del lector de unifilares.\n"
            'FIX: instalar con pip install "agente-energia[unifilar]" (o pip install ezdxf).'
        ) from error
    documento = ezdxf.new("R2010")
    modelo = documento.modelspace()
    for t in textos:
        modelo.add_text(t.valor, dxfattribs={"insert": (t.x, t.y), "height": t.altura, "layer": t.capa or "0"})
    ruta = Path(ruta)
    documento.saveas(ruta)
    return ruta
