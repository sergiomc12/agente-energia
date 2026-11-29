"""Recibos INVENTADOS para las pruebas de F06 (distribuidoras, clientes y cifras ficticios).

Las cifras están calculadas a mano para que la aritmética cuadre:
- Recibo A (formato `1,234.56`, dos facturas: US$ y S/, con precios en céntimos y energía en MWh).
- Recibo B (decimales con coma `1.234,56`, una factura en S/, energía en kWh).
- Recibo C (una factura en US$, el periodo figura como fecha `04/2025`, sin desglose de punta).
Cada texto trae su respuesta JSON «de un modelo ideal» (`JSON_A`, `JSON_B`, `JSON_C`).
También se fabrica un PDF mínimo válido, con o sin texto, escribiendo los bytes a mano.
"""

import copy
import json

TEXTO_A = """Luz del Valle S.A.A. - Recibo de electricidad
Cliente: Comercial Los Cedros S.A.C.
Mes: Marzo 2025
Energía Activa (MWh): 100.000
Demanda Máxima en HP (kW): 120.50
Demanda Facturada en HP (kW): 100.00
FACTURA EN US$
Concepto Cantidad Unidad Precio Unitario Unidad Facturado
Horas Punta (HP) 12.500 MWh 40.00 US$/MWh 500.00
Horas Fuera de Punta (HFP) 87.500 MWh 40.00 US$/MWh 3,500.00
Potencia HP 100.00 kW 6.50 US$/kW 650.00
Sub Total US$ 4,650.00
IGV (18%) US$ 837.00
Total US$ 5,487.00
FACTURA EN S/
Peaje Principal 100.00 kW 25.500 S/./kW 2,550.00
Peaje Secundario 100,000.00 kWh 2.500 ctm. S/./kWh 2,500.00
Exceso de Energía Reactiva Inductiva 10,000.00 kVArh 3.000 ctm. S/./kVarh 300.00
Alumbrado Público 120.00
Sub Total S/. 5,470.00
IGV (18%) S/. 984.60
Total S/. 6,454.60
Total a pagar US$ 5,487.00
Total a pagar S/ 6,454.60
"""

JSON_A = {
    "periodo": {"mes": 3, "anio": 2025},
    "facturas": [
        {
            "moneda": "USD",
            "conceptos": [
                {
                    "descripcion": "Horas Punta (HP)",
                    "cantidad": 12.5,
                    "unidad": "MWh",
                    "precio_unitario": 40.0,
                    "unidad_precio": "US$/MWh",
                    "importe": 500.0,
                },
                {
                    "descripcion": "Horas Fuera de Punta (HFP)",
                    "cantidad": 87.5,
                    "unidad": "MWh",
                    "precio_unitario": 40.0,
                    "unidad_precio": "US$/MWh",
                    "importe": 3500.0,
                },
                {
                    "descripcion": "Potencia HP",
                    "cantidad": 100.0,
                    "unidad": "kW",
                    "precio_unitario": 6.5,
                    "unidad_precio": "US$/kW",
                    "importe": 650.0,
                },
            ],
            "subtotal": 4650.0,
            "igv": 837.0,
            "total": 5487.0,
        },
        {
            "moneda": "PEN",
            "conceptos": [
                {
                    "descripcion": "Peaje Principal",
                    "cantidad": 100.0,
                    "unidad": "kW",
                    "precio_unitario": 25.5,
                    "unidad_precio": "S/./kW",
                    "importe": 2550.0,
                },
                {
                    "descripcion": "Peaje Secundario",
                    "cantidad": 100000.0,
                    "unidad": "kWh",
                    "precio_unitario": 2.5,
                    "unidad_precio": "ctm. S/./kWh",
                    "importe": 2500.0,
                },
                {
                    "descripcion": "Exceso de Energía Reactiva Inductiva",
                    "cantidad": 10000.0,
                    "unidad": "kVArh",
                    "precio_unitario": 3.0,
                    "unidad_precio": "ctm. S/./kVarh",
                    "importe": 300.0,
                },
                {"descripcion": "Alumbrado Público", "importe": 120.0},
            ],
            "subtotal": 5470.0,
            "igv": 984.6,
            "total": 6454.6,
        },
    ],
    "energia_activa_total": {"valor": 100.0, "unidad": "MWh"},
    "energia_punta": {"valor": 12.5, "unidad": "MWh"},
    "energia_fuera_punta": {"valor": 87.5, "unidad": "MWh"},
    "demanda_maxima": {"valor": 120.5, "unidad": "kW"},
    "demanda_facturada_punta": {"valor": 100.0, "unidad": "kW"},
    "exceso_reactiva_inductiva": {"valor": 10000.0, "unidad": "kVArh"},
    "precio_exceso_reactiva": {"valor": 3.0, "unidad": "ctm. S/./kVarh"},
    "totales_a_pagar": [
        {"moneda": "USD", "importe": 5487.0},
        {"moneda": "PEN", "importe": 6454.6},
    ],
}

TEXTO_B = """Energía del Norte S.A. - Recibo
Cliente: Ferretería El Roble E.I.R.L.
Mes: Setiembre 2025
Energía activa total: 10.000,00 kWh
Energía en hora punta: 1.250,50 kWh
Energía fuera de punta: 8.749,50 kWh
Máxima demanda: 45,30 kW
Energía activa HP 1.250,50 kWh 0,5000 S/./kWh 625,25
Energía activa HFP 8.749,50 kWh 0,4000 S/./kWh 3.499,80
Cargo fijo mensual 12,50
Subtotal S/ 4.137,55
IGV 18% S/ 744,76
Total S/ 4.882,31
Total a pagar S/ 4.882,31
"""

JSON_B = {
    "periodo": {"mes": 9, "anio": 2025},
    "facturas": [
        {
            "moneda": "S/",
            "conceptos": [
                {
                    "descripcion": "Energía activa HP",
                    "cantidad": 1250.5,
                    "unidad": "kWh",
                    "precio_unitario": 0.5,
                    "unidad_precio": "S/./kWh",
                    "importe": 625.25,
                },
                {
                    "descripcion": "Energía activa HFP",
                    "cantidad": 8749.5,
                    "unidad": "kWh",
                    "precio_unitario": 0.4,
                    "unidad_precio": "S/./kWh",
                    "importe": 3499.8,
                },
                {"descripcion": "Cargo fijo mensual", "importe": 12.5},
            ],
            "subtotal": 4137.55,
            "igv": 744.76,
            "total": 4882.31,
        }
    ],
    "energia_activa_total": {"valor": 10000.0, "unidad": "kWh"},
    "energia_punta": {"valor": 1250.5, "unidad": "kWh"},
    "energia_fuera_punta": {"valor": 8749.5, "unidad": "kWh"},
    "demanda_maxima": {"valor": 45.3, "unidad": "kW"},
    "totales_a_pagar": [{"moneda": "PEN", "importe": 4882.31}],
}

TEXTO_C = """Distribuidora Costa Verde - Aviso de cobranza
Periodo de consumo 04/2025
Consumo del mes 2,000.00 kWh x 0.1500 US$/kWh = 300.00
Sub Total 300.00
IGV 54.00
Total US$ 354.00
"""

JSON_C = {
    "periodo": {"mes": 4, "anio": 2025},
    "facturas": [
        {
            "moneda": "USD",
            "conceptos": [
                {
                    "descripcion": "Consumo del mes",
                    "cantidad": 2000.0,
                    "unidad": "kWh",
                    "precio_unitario": 0.15,
                    "unidad_precio": "US$/kWh",
                    "importe": 300.0,
                }
            ],
            "subtotal": 300.0,
            "igv": 54.0,
            "total": 354.0,
        }
    ],
    "energia_activa_total": {"valor": 2000.0, "unidad": "kWh"},
}


def copia(datos: dict) -> dict:
    """Copia profunda para que cada prueba pueda alterar su JSON sin tocar el de las demás."""
    return copy.deepcopy(datos)


def como_respuesta(datos: dict) -> str:
    """La respuesta de un modelo ideal: solo el objeto JSON."""
    return json.dumps(datos, ensure_ascii=False)


def _escapar(texto: str) -> bytes:
    limpio = texto.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return limpio.encode("cp1252")


def _flujo_de_pagina(texto: str) -> bytes:
    """Contenido de una página: líneas de texto, o solo un rectángulo si no hay texto (como un escaneo)."""
    if not texto:
        return b"0.9 g 50 50 400 300 re f"
    lineas = b" T* ".join(b"(" + _escapar(linea) + b") Tj" for linea in texto.split("\n"))
    return b"BT /F1 10 Tf 12 TL 40 800 Td " + lineas + b" ET"


def construir_pdf(paginas: list[str]) -> bytes:
    """PDF mínimo válido escrito a mano: un elemento por página; una cadena vacía es una página sin texto."""
    n = len(paginas)
    ids_paginas = [4 + 2 * i for i in range(n)]
    kids = " ".join(f"{i} 0 R" for i in ids_paginas)
    objetos = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    for i, texto in enumerate(paginas):
        contenido = 5 + 2 * i
        objetos.append(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {contenido} 0 R "
                "/Resources << /Font << /F1 3 0 R >> >> >>"
            ).encode()
        )
        flujo = _flujo_de_pagina(texto)
        objetos.append(f"<< /Length {len(flujo)} >>\nstream\n".encode() + flujo + b"\nendstream")
    cuerpo = b"%PDF-1.4\n"
    desplazamientos = []
    for numero, objeto in enumerate(objetos, start=1):
        desplazamientos.append(len(cuerpo))
        cuerpo += f"{numero} 0 obj\n".encode() + objeto + b"\nendobj\n"
    inicio_xref = len(cuerpo)
    cuerpo += f"xref\n0 {len(objetos) + 1}\n".encode() + b"0000000000 65535 f \n"
    cuerpo += b"".join(f"{d:010d} 00000 n \n".encode() for d in desplazamientos)
    cuerpo += f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\nstartxref\n{inicio_xref}\n%%EOF\n".encode()
    return cuerpo
