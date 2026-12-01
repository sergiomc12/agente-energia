"""Un recibo ya leído, con lo necesario para decidir cuánto fiarse de él.

Viene de dos caminos: de un PDF (el modelo de lenguaje transcribió y el código comprobó aritmética y citas contra el
texto) o de un JSON ya estructurado (solo aritmética: no hay texto contra el que citar, y se declara).
"""

from dataclasses import dataclass

from agente_energia.recibos.esquema import Recibo
from agente_energia.recibos.extraccion import ResultadoRecibo
from agente_energia.recibos.reconciliacion import Discrepancia, Tolerancias, Veredicto, verificar_recibo

TASA_EXONERADA = 0.001  # un IGV de 0,1 % o menos del subtotal es una factura exonerada, no un impuesto


def _tolerancias_del(recibo: Recibo) -> Tolerancias:
    """Un recibo cuyas facturas declaran IGV cero (exoneradas) no se acusa de no cuadrar con la tasa del 18 %."""
    tasas = [f.igv / f.subtotal for f in recibo.facturas if f.igv is not None and f.subtotal and f.subtotal > 0]
    return Tolerancias(tasa_igv=0.0) if tasas and max(tasas) <= TASA_EXONERADA else Tolerancias()


@dataclass(frozen=True)
class ReciboLeido:
    recibo: Recibo
    veredicto: Veredicto
    archivo: str | None = None
    discrepancias: tuple[Discrepancia, ...] = ()
    cifras_no_citadas: int = 0  # cifras que el texto del PDF no respalda (el modelo pudo inventarlas)
    textos_no_citados: int = 0  # unidades o monedas que el texto del PDF no menciona
    citas_verificadas: bool = False  # True solo si se comprobó contra el texto de un PDF
    avisos: tuple[str, ...] = ()

    @property
    def dudosa(self) -> bool:
        """Leído de un PDF por un modelo y con cifras que el texto no respalda o que no cuadran aritméticamente."""
        return bool(self.cifras_no_citadas or self.textos_no_citados or (self.citas_verificadas and self.discrepancias))

    @property
    def mes(self) -> str | None:
        periodo = self.recibo.periodo
        return None if periodo is None else f"{periodo.anio:04d}-{periodo.mes:02d}"

    @classmethod
    def desde_resultado(cls, resultado: ResultadoRecibo, archivo: str | None = None) -> "ReciboLeido":
        return cls(
            recibo=resultado.recibo,
            veredicto=resultado.veredicto,
            archivo=archivo,
            discrepancias=resultado.reconciliacion.discrepancias,
            cifras_no_citadas=len(resultado.cifras_no_citadas),
            textos_no_citados=len(resultado.textos_no_citados),
            citas_verificadas=True,
            avisos=resultado.avisos,
        )

    @classmethod
    def desde_recibo(cls, recibo: Recibo, archivo: str | None = None) -> "ReciboLeido":
        """Un recibo ya estructurado: se reconcilia la aritmética, pero no hay texto contra el que comprobar citas."""
        reconciliacion = verificar_recibo(recibo, _tolerancias_del(recibo))
        return cls(
            recibo=recibo,
            veredicto=reconciliacion.veredicto,
            archivo=archivo,
            discrepancias=reconciliacion.discrepancias,
        )
