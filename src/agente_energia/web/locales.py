"""Los locales de la sesión: el de arranque y los que el usuario arma con adjuntos. Ninguno pisa a otro.

Cada local es un `LocalEnMarcha` propio. Uno está activo: a él van los adjuntos nuevos y sobre él responde el chat.
Con dos o más locales con datos, el agente del activo recibe además `consultar_otro_local`, que corre una herramienta
de OTRO local con sus propios datos: así una sola pregunta puede comparar locales sin mezclar sus cifras. Todo vive
en memoria: al reiniciar queda solo el local de arranque.
"""

import itertools
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

from agente_energia.agente.registro import Herramienta, Registro
from agente_energia.errores import ErrorDatos
from agente_energia.web.local_en_marcha import LocalEnMarcha

MAX_LOCALES = 6
MAX_NOMBRE_LOCAL = 60
HERRAMIENTA_CRUZADA = "consultar_otro_local"
AVISO_DE_OTROS_LOCALES = (
    "\n\nEstás respondiendo sobre el local «{activo}». En esta sesión hay además: {otros}. Si el usuario pregunta por "
    "otro local o pide comparar, usa `{herramienta}` con el nombre exacto del local y una de SUS herramientas. Para "
    "comparar, pon las cifras equivalentes de cada local lado a lado (el mismo mes, la misma magnitud) y di cuál es "
    "mayor; no sumes ni restes cifras de dos locales en una misma cuenta y di siempre de qué local sale cada cifra."
)

FabricarLocal = Callable[[str], LocalEnMarcha]


def nombre_de_local(nombre: str | None) -> str:
    """Lo que escribió el usuario, sin caracteres de control ni espacios de más; vacío si no queda nada."""
    if not nombre:
        return ""
    visibles = "".join(" " if unicodedata.category(c).startswith(("C", "Z")) else c for c in nombre)
    return " ".join(visibles.split())[:MAX_NOMBRE_LOCAL]


@dataclass(frozen=True)
class _Entrada:
    id: str
    local: LocalEnMarcha


class Locales:
    def __init__(self, primero: LocalEnMarcha, fabricar: FabricarLocal, max_locales: int = MAX_LOCALES):
        self._fabricar = fabricar
        self._max = max_locales
        self._contador = itertools.count(1)
        self._cerrojo = threading.Lock()
        self._entradas = [_Entrada(self._nuevo_id(), primero)]
        self._activo = self._entradas[0].id

    def _nuevo_id(self) -> str:
        return f"l{next(self._contador)}"

    # --- catálogo ---

    def crear(self, nombre: str | None = None) -> dict:
        """Un local vacío nuevo que queda activo: los adjuntos siguientes lo arman."""
        with self._cerrojo:
            if len(self._entradas) >= self._max:
                raise ErrorDatos(
                    f"ERROR: ya hay {self._max} locales en esta sesión.\n"
                    "WHY: el tope evita llenar la memoria del servidor.\n"
                    "FIX: seguir con uno de los locales que ya están o reiniciar la interfaz."
                )
            usados = {e.local.nombre for e in self._entradas}
            limpio = nombre_de_local(nombre) or f"Local {len(self._entradas) + 1}"
            base, n = limpio, 2
            while limpio in usados:  # el nombre identifica al local ante el modelo: no puede repetirse
                limpio, n = f"{base} ({n})", n + 1
            entrada = _Entrada(self._nuevo_id(), self._fabricar(limpio))
            self._entradas.append(entrada)
            self._activo = entrada.id
        return self.estado()

    def activar(self, id_: str) -> dict:
        with self._cerrojo:
            if not any(e.id == id_ for e in self._entradas):
                raise ErrorDatos(
                    f"ERROR: no existe el local {id_!r}.\n"
                    "WHY: solo se puede elegir uno de los locales de esta sesión.\n"
                    "FIX: recargar la página y elegir de la lista."
                )
            self._activo = id_
        return self.estado()

    def estado(self) -> dict:
        with self._cerrojo:
            entradas, activo = list(self._entradas), self._activo
        return {
            "activo": activo,
            "locales": [
                {"id": e.id, "nombre": e.local.nombre, "activo": e.id == activo, "con_datos": e.local.tiene_datos}
                for e in entradas
            ],
        }

    @property
    def activo(self) -> LocalEnMarcha:
        with self._cerrojo:
            return next(e.local for e in self._entradas if e.id == self._activo)

    def destino_activo(self) -> tuple[str, str]:
        """(id, nombre) del local activo: un adjunto se ata al local que estaba activo al subirlo."""
        with self._cerrojo:
            entrada = next(e for e in self._entradas if e.id == self._activo)
        return entrada.id, entrada.local.nombre

    def procesar(self, formato: str, ruta, nombre: str, destino: str | None = None) -> dict:
        with self._cerrojo:
            buscado = destino or self._activo
            entrada = next((e for e in self._entradas if e.id == buscado), None)
        if entrada is None:
            raise ErrorDatos(
                "ERROR: el local de este adjunto ya no existe.\n"
                "WHY: los locales viven en memoria y se perdieron.\n"
                "FIX: volver a adjuntar el archivo."
            )
        return {**entrada.local.procesar(formato, ruta, nombre), "local": entrada.local.nombre}

    # --- lo que usa cada pregunta ---

    def para_preguntar(self) -> tuple[Registro, str]:
        """Herramientas e instrucciones del local activo (más la consulta cruzada si hay otros con datos)."""
        with self._cerrojo:
            entradas, activo_id = list(self._entradas), self._activo
        activo = next(e.local for e in entradas if e.id == activo_id)
        if not activo.tiene_datos:
            raise ErrorDatos(
                f"ERROR: el local «{activo.nombre}» todavía no tiene datos.\n"
                "WHY: sin recibos ni mediciones no hay cifras que consultar.\n"
                "FIX: adjuntar sus recibos PDF o sus mediciones CSV, o elegir otro local en la barra superior."
            )
        registro, sistema = activo.registro, activo.sistema
        otros = {e.local.nombre: e.local.registro for e in entradas if e.id != activo_id and e.local.tiene_datos}
        if not otros:
            return registro, sistema
        cruzada = _herramienta_cruzada(otros)
        lista = "; ".join(f"«{n}» (herramientas: {', '.join(r.nombres)})" for n, r in otros.items())
        aviso = AVISO_DE_OTROS_LOCALES.format(activo=activo.nombre, otros=lista, herramienta=HERRAMIENTA_CRUZADA)
        return Registro([*registro.herramientas, cruzada]), sistema + aviso


def _herramienta_cruzada(otros: dict[str, Registro]) -> Herramienta:
    nombres_de_herramientas = sorted({n for r in otros.values() for n in r.nombres})

    def consultar(local: str, herramienta: str, argumentos: dict | None = None) -> dict:
        registro = otros.get(local)
        if registro is None:
            raise ErrorDatos(
                f"ERROR: no hay otro local llamado {local!r}.\n"
                "WHY: solo se pueden consultar los locales de esta sesión, por su nombre exacto.\n"
                f"FIX: usar uno de estos: {', '.join(otros)}."
            )
        resultado = registro.ejecutar(herramienta, argumentos or {})
        if not resultado.ok:
            raise ErrorDatos(resultado.error or "ERROR: la herramienta del otro local falló.")
        return {"local": local, "herramienta": herramienta, "resultado": resultado.contenido}

    return Herramienta(
        HERRAMIENTA_CRUZADA,
        "Corre una herramienta de OTRO local de esta sesión, con los datos de ese local, para responder sobre él o "
        "compararlo con el actual. `local` es su nombre exacto; `herramienta`, una de las suyas; `argumentos`, los "
        "de esa herramienta (objeto vacío si no lleva).",
        {
            "type": "object",
            "properties": {
                "local": {"type": "string", "enum": list(otros)},
                "herramienta": {"type": "string", "enum": nombres_de_herramientas},
                "argumentos": {"type": "object"},
            },
            "required": ["local", "herramienta"],
        },
        consultar,
    )
