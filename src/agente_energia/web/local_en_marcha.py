"""El local que atiende la interfaz, que puede crecer mientras corre: el usuario adjunta su plano, sus recibos o
sus mediciones (CSV).

Cada adjunto produce un contexto NUEVO (los contextos son inmutables y estrenan caché) y con él se rehacen las
herramientas, las instrucciones del modelo, la ficha y la portada. Una pregunta en curso sigue con lo que tenía al
empezar; la siguiente ya ve lo nuevo. Nada se guarda en disco: al reiniciar, el local vuelve a ser el de arranque.

Un local puede nacer vacío (sin contexto, solo con su nombre): el usuario lo arma con adjuntos. Mientras no tenga
recibos ni mediciones no hay datos que consultar; su plano, si llega antes, se guarda y entra con ellos.

Un CSV de mediciones reemplaza a las mediciones que el local tenía (con su configuración de arranque) pero conserva el
plano y los recibos: estos pasan a ser la segunda fuente, la de lo facturado.
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from agente_energia.agente.catalogo import crear_registro, resumen_del_local
from agente_energia.agente.catalogo_recibos import crear_registro_recibos
from agente_energia.agente.contexto import ContextoLocal
from agente_energia.agente.contexto_recibos import ContextoRecibos
from agente_energia.agente.precalentado import precalentar
from agente_energia.agente.prompts import prompt_de_conversacion
from agente_energia.agente.registro import Registro
from agente_energia.agente.unifilar_contexto import con_unifilar
from agente_energia.errores import ErrorDatos
from agente_energia.recibos.leido import ReciboLeido
from agente_energia.unifilar import leer_unifilar
from agente_energia.unifilar.dwg import ConvertirDwg
from agente_energia.unifilar.topologia import Topologia
from agente_energia.web.panorama import Panorama, construir_panorama

LeerRecibos = Callable[[Path], tuple[tuple[ReciboLeido, ...], tuple[str, ...]]]
# Herramientas de los recibos que se llaman igual que una de las mediciones: con las dos fuentes juntas se renombran
RENOMBRES_DE_RECIBOS = {
    "resumen_del_local": "resumen_de_recibos",
    "analizar_reactiva": "reactiva_segun_recibos",
    "priorizar_acciones": "acciones_segun_recibos",
}
AVISO_DE_DOS_FUENTES = (
    "\n\nAdemás de las mediciones hay recibos del proveedor que adjuntó el usuario ({meses}). `consumo_por_mes` y las "
    "herramientas que dicen «según los recibos» traen lo FACTURADO; las demás, lo MEDIDO. Di siempre de cuál de las "
    "dos fuentes sale cada cifra y no las mezcles en una misma cuenta."
)
MAX_AVISOS = 3


def con_mapa(resumen: dict, contexto: ContextoLocal | ContextoRecibos) -> dict:
    """La ficha del local más qué medidor cuelga de cuál (del plano o de la configuración), para dibujarlo."""
    if isinstance(contexto, ContextoRecibos) or not contexto.jerarquia:
        return resumen
    plano = contexto.topologia
    mapa = {
        "principales": resumen.get("medidores_principales", []),
        "cuelga": {padre: list(hijos) for padre, hijos in contexto.jerarquia.items()},
        "origen": plano.origen if plano is not None else None,
    }
    return {**resumen, "mapa": mapa}


@dataclass(frozen=True)
class _Armado:
    registro: Registro
    sistema: str
    ficha: dict
    portada: Panorama | None
    contexto: ContextoLocal | ContextoRecibos | None  # el que responde las preguntas (None: local aún sin datos)


def _unir_registros(medido: Registro, facturado: Registro) -> Registro:
    """Las herramientas de las mediciones y las de los recibos; las que chocan de nombre se renombran o se omiten."""
    propias = set(medido.nombres)
    agregadas = []
    for herramienta in facturado.herramientas:
        nombre = RENOMBRES_DE_RECIBOS.get(herramienta.nombre, herramienta.nombre)
        if nombre in propias:  # p. ej. `topologia_del_local`: el plano es el mismo, basta la de las mediciones
            continue
        agregadas.append(
            replace(
                herramienta, nombre=nombre, descripcion=f"Según los recibos del proveedor: {herramienta.descripcion}"
            )
        )
    return Registro([*medido.herramientas, *agregadas])


class LocalEnMarcha:
    def __init__(
        self,
        contexto: ContextoLocal | ContextoRecibos | None,
        con_portada: bool = False,
        convertir_dwg: ConvertirDwg | None = None,
        leer_recibos: LeerRecibos | None = None,
        nombre: str | None = None,
    ):
        self._contexto = contexto
        self._nombre = nombre or (contexto.nombre if contexto is not None else "local")
        self._plano: Topologia | None = None  # el plano de un local que nació vacío, hasta que lleguen sus recibos
        self._lecturas: dict[str, ReciboLeido] = {}  # por mes: un recibo del mismo mes reemplaza al anterior
        self._avisos_de_carga: tuple[str, ...] = ()
        self._origen_mediciones: str | None = None  # el CSV adjunto vigente (None: las del arranque o ninguna)
        self._con_portada = con_portada
        self._convertir_dwg = convertir_dwg
        self._leer_recibos = leer_recibos
        self._cerrojo = threading.Lock()
        self._armado = self._armar()

    # --- lo que usa la aplicación (una lectura atómica del armado vigente) ---

    @property
    def contexto(self) -> ContextoLocal | ContextoRecibos | None:
        return self._armado.contexto

    @property
    def nombre(self) -> str:
        return self._nombre

    @property
    def tiene_datos(self) -> bool:
        return self._armado.contexto is not None

    @property
    def registro(self) -> Registro:
        return self._armado.registro

    @property
    def sistema(self) -> str:
        return self._armado.sistema

    @property
    def ficha(self) -> dict:
        return self._armado.ficha

    def portada(self) -> dict:
        portada = self._armado.portada
        return portada() if portada is not None else {"estado": "no_disponible"}

    @property
    def tiene_portada(self) -> bool:
        return self._con_portada and isinstance(self._contexto, ContextoLocal)

    # --- adjuntos ---

    def procesar(self, formato: str, ruta: Path, nombre: str) -> dict:
        if formato in ("dwg", "dxf"):
            return self._con_plano(ruta, nombre)
        if formato == "pdf":
            return self._con_recibo(ruta, nombre)
        if formato == "csv":
            return self._con_mediciones(ruta, nombre)
        raise ErrorDatos(
            f"ERROR: formato {formato!r} desconocido.\nWHY: no hay lector.\nFIX: adjuntar DWG, DXF, PDF o CSV."
        )

    def _con_mediciones(self, ruta: Path, nombre: str) -> dict:
        medido = ContextoLocal.desde_csv(ruta, nombre=self._nombre)  # lo lento (leer el CSV) va fuera del cerrojo
        with self._cerrojo:
            anterior, antes = self._contexto, (self._contexto, dict(self._lecturas), self._avisos_de_carga)
            reemplaza = self._origen_mediciones or ("las del arranque" if isinstance(anterior, ContextoLocal) else None)
            if isinstance(anterior, ContextoRecibos):  # sus recibos pasan a ser la fuente de lo facturado
                for lectura in anterior.lecturas:
                    self._lecturas.setdefault(lectura.mes or f"sin-mes-{len(self._lecturas)}", lectura)
                self._avisos_de_carga = (*anterior.avisos_de_carga, *self._avisos_de_carga)
            plano = anterior.topologia if anterior is not None else self._plano
            try:
                self._contexto = con_unifilar(medido, plano) if plano is not None else medido
                self._armado = self._armar()
            except ErrorDatos:  # unas mediciones que no se pueden usar no deben dejar el local a medias
                self._contexto, self._lecturas, self._avisos_de_carga = antes
                raise
            self._origen_mediciones = nombre
            contexto = self._contexto
        threading.Thread(target=precalentar, args=(contexto,), daemon=True).start()
        reporte, cruce = contexto.reporte, contexto.cruce_unifilar
        return {
            "tipo": "mediciones",
            "puntos": len(reporte.puntos),
            "filas": reporte.filas_utiles,
            "desde": str(reporte.desde)[:10],
            "hasta": str(reporte.hasta)[:10],
            "cadencia_min": reporte.cadencia_min,
            "columnas": dict(reporte.mapeo),
            "medidores_reconocidos": len(cruce.pares) if cruce is not None else None,
            "jerarquia": {p: list(h) for p, h in (contexto.jerarquia or {}).items()},
            "avisos": list(reporte.advertencias[:MAX_AVISOS]),
            "reemplaza_a": reemplaza,
        }

    def _con_plano(self, ruta: Path, nombre: str) -> dict:
        topologia = replace(leer_unifilar(ruta, convertir_dwg=self._convertir_dwg), origen=nombre)
        with self._cerrojo:
            anterior = self._contexto.topologia if self._contexto is not None else self._plano
            if self._contexto is None:
                self._plano = topologia
            elif isinstance(self._contexto, ContextoLocal):
                self._contexto = con_unifilar(self._contexto, topologia)
            else:
                self._contexto = self._contexto.con_topologia(topologia)
            self._armado = self._armar()
            contexto = self._contexto
        if isinstance(contexto, ContextoLocal):  # las primeras consultas con la jerarquía nueva pesan: se adelantan
            threading.Thread(target=precalentar, args=(contexto,), daemon=True).start()
        cruce = getattr(contexto, "cruce_unifilar", None)
        return {
            "tipo": "plano",
            "estado": topologia.estado,
            "tableros": len(topologia.tableros),
            "bancos": len(topologia.inventario.bancos),
            "relaciones_tc": len(topologia.inventario.relaciones_tc),
            "medidores_reconocidos": len(cruce.pares) if cruce is not None else None,
            "jerarquia": {p: list(h) for p, h in (getattr(contexto, "jerarquia", None) or {}).items()},
            "avisos": list(topologia.avisos[:MAX_AVISOS]),
            "reemplaza_a": anterior.origen if anterior is not None else None,
        }

    def _con_recibo(self, ruta: Path, nombre: str) -> dict:
        if self._leer_recibos is None:
            raise ErrorDatos(
                "ERROR: no hay un modelo local para leer recibos PDF en esta sesión.\n"
                "WHY: el texto de un recibo solo se manda a un modelo que corre en esta máquina.\n"
                "FIX: arrancar la interfaz con un modelo local (AGENTE_LLM_URL) o adjuntar el plano."
            )
        lecturas, avisos = self._leer_recibos(ruta)
        lecturas = tuple(replace(lectura, archivo=nombre) for lectura in lecturas)
        meses = [lectura.mes for lectura in lecturas]
        with self._cerrojo:
            reemplazo = any(mes in self._lecturas for mes in meses if mes)
            antes = (dict(self._lecturas), self._avisos_de_carga)
            for lectura in lecturas:
                self._lecturas[lectura.mes or f"sin-mes-{len(self._lecturas)}"] = lectura
            self._avisos_de_carga = (*self._avisos_de_carga, *avisos)
            try:
                self._armado = self._armar()
            except ErrorDatos:  # un recibo que no se puede usar no debe dejar el local a medias
                self._lecturas, self._avisos_de_carga = antes
                raise
            recibos = self._contexto_de_recibos()
        filas = {m.mes: m for m in recibos.meses} if recibos is not None else {}
        return {
            "tipo": "recibo",
            "meses": [
                {
                    "mes": mes,
                    "kwh": filas[mes].kwh if mes in filas else None,
                    "total_a_pagar": dict(filas[mes].total_a_pagar) if mes in filas else {},
                    "dudosa": bool(filas[mes].lectura_dudosa) if mes in filas else True,
                }
                for mes in meses
            ],
            "reemplazo": reemplazo,
            "meses_en_total": len(filas),
            "avisos": list(avisos[:MAX_AVISOS]),
        }

    # --- armado ---

    def _contexto_de_recibos(self) -> ContextoRecibos | None:
        lecturas = tuple(sorted(self._lecturas.values(), key=lambda lectura: lectura.mes or ""))
        if isinstance(self._contexto, ContextoRecibos):
            base = self._contexto
            if not lecturas:
                return base
            avisos = (*base.avisos_de_carga, *self._avisos_de_carga)
            return replace(base, lecturas=(*base.lecturas, *lecturas), avisos_de_carga=avisos, cache={})
        if not lecturas:
            return None
        return ContextoRecibos(
            lecturas,
            nombre=self._nombre,
            topologia=self._contexto.topologia if self._contexto is not None else self._plano,
            avisos_de_carga=self._avisos_de_carga,
        )

    def _armar(self) -> _Armado:
        recibos = self._contexto_de_recibos()
        contexto = self._contexto if self._contexto is not None else recibos
        if contexto is None:  # local vacío: todavía no hay nada que consultar
            plano = {"origen": self._plano.origen, "tableros": len(self._plano.tableros)} if self._plano else None
            return _Armado(Registro([]), "", {"nombre": self._nombre, "vacio": True, "plano": plano}, None, None)
        if isinstance(contexto, ContextoRecibos):
            registro = crear_registro_recibos(recibos)
            resumen = resumen_del_local(recibos)
        else:
            medido = crear_registro(contexto)
            registro = medido if recibos is None else _unir_registros(medido, crear_registro_recibos(recibos))
            resumen = resumen_del_local(contexto)
        periodo = resumen.get("periodo") or {}
        sistema = prompt_de_conversacion(
            str(periodo.get("desde", ""))[:10] or None,
            str(periodo.get("hasta", ""))[:10] or None,
            registro.nombres,
            medidores=list(getattr(contexto, "puntos", ())),
            jerarquia=getattr(contexto, "jerarquia", None),
        )
        ficha = con_mapa(resumen, contexto)
        if isinstance(contexto, ContextoRecibos):
            ficha = {**ficha, "nombre": self._nombre}
        if isinstance(contexto, ContextoLocal) and recibos is not None:
            meses = [m.mes for m in recibos.meses]
            sistema += AVISO_DE_DOS_FUENTES.format(meses=f"{len(meses)} mes(es): {', '.join(meses)}")
            ficha = {**ficha, "recibos": {"meses": meses, "archivos": len(self._lecturas)}}
        portada = None
        if self.tiene_portada and isinstance(contexto, ContextoLocal):
            jerarquia = contexto.jerarquia
            portada = Panorama(lambda: construir_panorama(registro, resumen, jerarquia))
        return _Armado(registro, sistema, ficha, portada, contexto)
