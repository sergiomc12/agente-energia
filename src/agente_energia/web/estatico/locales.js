/* Varios locales en la sesión: el selector de la barra elige sobre cuál conversa el chat y «Nuevo local» crea uno
   vacío que se arma con adjuntos. Ningún local pisa a otro; el agente puede consultar a los demás. */

const PREGUNTA_COMPARAR = "Compara el consumo y lo que pago en mis locales";
const locs = { estado: null };

function pintarSelector(estado) {
  locs.estado = estado;
  const opciones = estado.locales.map((l) => {
    const opcion = el("option", { texto: l.con_datos ? l.nombre : `${l.nombre} (sin datos aún)` });
    opcion.value = l.id;
    opcion.selected = l.activo;
    return opcion;
  });
  $("elegir-local").replaceChildren(...opciones);
  const conDatos = estado.locales.filter((l) => l.con_datos).length;
  if (conDatos >= 2 && !document.querySelector("#sugeridas [data-comparar]")) {
    const boton = el("button", { type: "button", texto: PREGUNTA_COMPARAR });
    boton.dataset.comparar = "1";
    boton.addEventListener("click", () => { $("pregunta").value = PREGUNTA_COMPARAR; $("pregunta").focus(); });
    $("sugeridas").prepend(el("li", {}, boton));
  }
}

async function recargarLocales() {
  try {
    pintarSelector(await api("/api/locales"));
  } catch (error) {
    console.warn("No se pudo leer la lista de locales.", error);
  }
}

function avisoDeCambio(estado) {
  const activo = estado.locales.find((l) => l.activo);
  if (!activo) return;
  const tarjeta = el(
    "section",
    { clase: "turno aviso-local" },
    el("p", {}, "Ahora conversamos sobre ", el("strong", { texto: activo.nombre }), "."),
    activo.con_datos
      ? el("p", { clase: "adj-nota", texto: "Los demás locales siguen guardados: puedes pedirme que los compare." })
      : el("p", { clase: "adj-nota", texto: "Está vacío: adjunta sus recibos de luz (.pdf) o sus mediciones (.csv) y, si lo tienes, su plano unifilar (.dwg o .dxf)." }),
  );
  $("cuerpo").hidden = false;
  $("hilo").append(tarjeta);
  tarjeta.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function cambiarLocal(promesa) {
  try {
    const estado = await promesa;
    pintarSelector(estado);
    if (document.body.classList.contains("panorama-abierto")) abrirPanorama(false);
    await refrescarLocal(true);
    avisoDeCambio(estado);
  } catch (error) {
    mostrarError(error.message);
    recargarLocales();
  }
}

const enviarJson = (ruta, cuerpo) =>
  api(ruta, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(cuerpo) });

function activarLocales() {
  document.body.classList.add("con-locales");
  $("locales").hidden = false;
  $("elegir-local").addEventListener("change", () => cambiarLocal(enviarJson("/api/locales/activar", { id: $("elegir-local").value })));
  $("nuevo-local").addEventListener("click", () => {
    $("form-nuevo-local").hidden = false;
    $("nombre-nuevo-local").focus();
  });
  $("cancelar-nuevo-local").addEventListener("click", () => { $("form-nuevo-local").hidden = true; });
  $("form-nuevo-local").addEventListener("submit", (evento) => {
    evento.preventDefault();
    const nombre = $("nombre-nuevo-local").value.trim();
    $("form-nuevo-local").hidden = true;
    $("nombre-nuevo-local").value = "";
    cambiarLocal(enviarJson("/api/locales", { nombre }));
  });
  document.addEventListener("keydown", (evento) => {
    if (evento.key === "Escape" && !$("form-nuevo-local").hidden) $("form-nuevo-local").hidden = true;
  });
}

(async () => {
  try {
    const estado = await api("/api/estado");
    if (!estado.locales) return;
    activarLocales();
    await recargarLocales();
  } catch (error) {
    console.warn("Los locales no están disponibles.", error);
  }
})();
