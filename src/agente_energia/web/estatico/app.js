"use strict";
/* Interfaz del agente: inicia un análisis, muestra el avance en vivo y enlaza cada cifra del informe con su evidencia.
   Todo el texto del modelo se inserta como texto (nunca como HTML): la página no puede ejecutar lo que el modelo escriba. */

const $ = (id) => document.getElementById(id);
const ESPERA_CONSULTA_MS = 700;
const FASES = ["consultando", "verificando", "revisando", "corrigiendo", "listo"];
const NOMBRES = {
  resumen_del_local: "Resumen del local",
  energia_mensual: "Energía mensual",
  demanda_maxima: "Demanda máxima",
  calidad_de_datos: "Calidad de los datos",
  calibracion_del_medidor_padre: "Calibración del medidor general",
  conciliar_con_factura: "Conciliación con la factura",
  detectar_anomalias: "Anomalías de consumo",
  analizar_reactiva: "Energía reactiva",
  priorizar_acciones: "Acciones priorizadas",
  topologia_del_local: "Plano unifilar",
  consumo_por_mes: "Consumo por mes",
  anomalias_mensuales: "Anomalías mensuales",
  revision_de_recibos: "Revisión de recibos",
  contraste_con_el_plano: "Contraste con el plano",
};
const CRITERIOS = {
  cifras_trazables: "Cifras trazables",
  sin_datos_inventados: "Sin datos inventados",
  causa_plausible: "Causa plausible",
  recomendacion_accionable: "Recomendación accionable",
  claridad_para_gerente: "Claridad para el gerente",
};

function el(etiqueta, propiedades = {}, ...hijos) {
  const nodo = document.createElement(etiqueta);
  for (const [clave, valor] of Object.entries(propiedades)) {
    if (clave === "clase") nodo.className = valor;
    else if (clave === "texto") nodo.textContent = valor;
    else if (valor !== null && valor !== undefined && valor !== false) nodo.setAttribute(clave, valor === true ? "" : valor);
  }
  for (const hijo of hijos.flat()) nodo.append(hijo instanceof Node ? hijo : document.createTextNode(String(hijo)));
  return nodo;
}

async function api(ruta, opciones) {
  const respuesta = await fetch(ruta, opciones);
  const cuerpo = await respuesta.json().catch(() => ({}));
  if (!respuesta.ok) throw new Error(cuerpo.error || `La consulta falló (HTTP ${respuesta.status}).`);
  return cuerpo;
}

const nombreDe = (herramienta) => {
  const nombre = String(herramienta);
  return Object.hasOwn(NOMBRES, nombre) ? NOMBRES[nombre] : nombre.replaceAll("_", " ");
};
const formatoSegundos = (s) => (s < 1 ? `${Math.round(s * 1000)} ms` : `${s.toFixed(1)} s`);
const entero = (n) => new Intl.NumberFormat("es-PE").format(n);

/* ---------- ficha y preguntas sugeridas ---------- */

async function cargarFicha() {
  try {
    const [local, estado] = await Promise.all([api("/api/local"), api("/api/estado")]);
    $("ficha-local").textContent = local.nombre ?? "—";
    const p = local.periodo;
    $("ficha-periodo").textContent = p ? `${p.desde.slice(0, 10)} a ${p.hasta.slice(0, 10)} (${p.dias} días)` : "—";
    $("ficha-puntos").textContent = local.n_puntos ?? "—";
    $("ficha-modelo").textContent = estado.modelo + (estado.revisor ? " + revisor" : " (sin revisor)");
    for (const pregunta of estado.preguntas_sugeridas || []) {
      const boton = el("button", { type: "button", texto: pregunta });
      boton.addEventListener("click", () => { $("pregunta").value = pregunta; $("pregunta").focus(); });
      $("sugeridas").append(el("li", {}, boton));
    }
  } catch (error) {
    mostrarError(error.message);
  }
}

/* ---------- avance en vivo ---------- */

function marcarFase(fase, estado) {
  const posicion = FASES.indexOf(fase);
  for (const item of $("progreso").children) {
    const indice = FASES.indexOf(item.dataset.fase);
    if (item.dataset.fase === "corrigiendo" && fase === "corrigiendo") item.classList.add("vista");
    const omitida = item.classList.contains("opcional") && !item.classList.contains("vista");
    const activa = estado === "en_curso" && indice === posicion;
    item.classList.toggle("activa", activa);
    item.classList.toggle("hecha", !activa && !omitida && indice <= posicion);
  }
}

function tarjetaDePaso(paso) {
  const clase = ["paso", paso.ok ? "" : "fallo", paso.repetida ? "repetida" : ""].filter(Boolean).join(" ");
  const argumentos = Object.keys(paso.argumentos || {}).length ? JSON.stringify(paso.argumentos) : "sin argumentos";
  const detalle = paso.ok
    ? el("pre", { texto: JSON.stringify(paso.resultado, null, 2) })
    : el("p", { clase: "error", texto: paso.error });
  return el(
    "li",
    { clase, id: `paso-${paso.indice}` },
    el(
      "details",
      {},
      el("summary", {}, el("span", { clase: "num", texto: paso.indice }), el("span", { clase: "nombre", texto: nombreDe(paso.herramienta) }), el("span", { clase: "tiempo", texto: formatoSegundos(paso.segundos) })),
      el("p", { clase: "args", texto: argumentos }),
      detalle,
    ),
  );
}

function mostrarPasos(pasos) {
  const lista = $("pasos");
  for (const paso of pasos.slice(lista.children.length)) lista.append(tarjetaDePaso(paso));
  $("cuenta-pasos").textContent = pasos.length ? `(${pasos.length})` : "";
}

/* ---------- informe con cifras enlazadas ---------- */

function expresionDeCifras(cifras) {
  const textos = [...new Set(cifras.map((c) => c.texto))].sort((a, b) => b.length - a.length);
  if (!textos.length) return null;
  const partes = textos.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/\s+/g, "\\s+"));
  return new RegExp(partes.join("|"), "g");
}

function nodoDeCifra(texto, cifra) {
  const respaldada = cifra.respaldada;
  const etiqueta = respaldada ? (cifra.paso ? String(cifra.paso) : "P") : "!";
  const ayuda = respaldada ? `Respaldada por: ${cifra.fuente}` : "Sin respaldo en ninguna herramienta";
  const nodo = el("span", { clase: respaldada ? "cifra" : "cifra sin-respaldo", title: ayuda, tabindex: "0", "data-paso": cifra.paso ?? "" }, texto, el("sup", { texto: etiqueta }));
  const paso = cifra.paso ? $(`paso-${cifra.paso}`) : null;
  if (paso) {
    const resaltar = (si) => { nodo.classList.toggle("resaltada", si); paso.classList.toggle("resaltado", si); };
    nodo.addEventListener("mouseenter", () => resaltar(true));
    nodo.addEventListener("mouseleave", () => resaltar(false));
    nodo.addEventListener("focus", () => resaltar(true));
    nodo.addEventListener("blur", () => resaltar(false));
    nodo.addEventListener("click", () => { paso.querySelector("details").open = true; paso.scrollIntoView({ behavior: "smooth", block: "center" }); });
  }
  return nodo;
}

function conCifras(texto, cifras, expresion) {
  if (!expresion) return [texto];
  const nodos = [];
  let desde = 0;
  for (const m of texto.matchAll(expresion)) {
    const clave = m[0].replace(/\s+/g, " ");
    const cifra = cifras.find((c) => c.texto === clave);
    if (!cifra) continue;
    nodos.push(texto.slice(desde, m.index), nodoDeCifra(m[0], cifra));
    desde = m.index + m[0].length;
  }
  nodos.push(texto.slice(desde));
  return nodos;
}

function enLinea(texto, cifras, expresion) {
  const nodos = [];
  texto.split(/(\*\*[^*]+\*\*)/).forEach((trozo) => {
    if (/^\*\*[^*]+\*\*$/.test(trozo)) nodos.push(el("strong", {}, conCifras(trozo.slice(2, -2), cifras, expresion)));
    else for (const nodo of conCifras(trozo, cifras, expresion)) nodos.push(nodo);
  });
  return nodos;
}

function bloquesDe(texto) {
  const bloques = [];
  let actual = null;
  let hubo_vacia = false;
  for (const linea of texto.replace(/\r/g, "").split("\n")) {
    if (!linea.trim()) {
      hubo_vacia = true;
      if (!actual || actual.tipo !== "ol") actual = null; // una lista numerada sigue aunque haya líneas en blanco
      continue;
    }
    const despuesDeVacia = hubo_vacia;
    hubo_vacia = false;
    const titulo = linea.match(/^#{1,4}\s+(.*)$/);
    const viñeta = linea.match(/^(\s*)[-*•]\s+(.*)$/);
    const numerada = linea.match(/^\s*\d+[.)]\s+(.*)$/);
    if (titulo) { bloques.push({ tipo: "h", texto: titulo[1] }); actual = null; }
    else if (numerada) {
      if (!actual || actual.tipo !== "ol") { actual = { tipo: "ol", items: [] }; bloques.push(actual); }
      actual.items.push({ texto: numerada[1], sub: [] });
    } else if (viñeta) {
      if (actual && actual.tipo === "ol" && (viñeta[1].length >= 2 || !despuesDeVacia)) {
        actual.items[actual.items.length - 1].sub.push(viñeta[2]); // viñeta bajo un punto numerado
      } else {
        if (!actual || actual.tipo !== "ul") { actual = { tipo: "ul", items: [] }; bloques.push(actual); }
        actual.items.push({ texto: viñeta[2], sub: [] });
      }
    } else if (actual && actual.tipo === "p" && !despuesDeVacia) actual.texto += " " + linea.trim();
    else if (actual && actual.items && !despuesDeVacia) {
      const ultimo = actual.items[actual.items.length - 1];
      if (ultimo.sub.length) ultimo.sub[ultimo.sub.length - 1] += " " + linea.trim();
      else ultimo.texto += " " + linea.trim();
    } else { actual = { tipo: "p", texto: linea.trim() }; bloques.push(actual); }
  }
  return bloques;
}

function itemDeLista(item, cifras, expresion) {
  const hijos = enLinea(item.texto, cifras, expresion);
  if (item.sub.length) hijos.push(el("ul", {}, item.sub.map((s) => el("li", {}, enLinea(s, cifras, expresion)))));
  return el("li", {}, hijos);
}

function mostrarInforme(texto, cifras) {
  const expresion = expresionDeCifras(cifras);
  const contenedor = $("informe-texto");
  contenedor.replaceChildren();
  for (const b of bloquesDe(texto)) {
    if (b.tipo === "h") contenedor.append(el("h3", {}, enLinea(b.texto, cifras, expresion)));
    else if (b.tipo === "p") contenedor.append(el("p", {}, enLinea(b.texto, cifras, expresion)));
    else contenedor.append(el(b.tipo, {}, b.items.map((i) => itemDeLista(i, cifras, expresion))));
  }
  if (!texto.trim()) contenedor.append(el("p", { texto: "El agente no produjo un informe." }));
}

/* ---------- panel de evidencia ---------- */

function mostrarVerificacion(v) {
  const total = v.cifras.length;
  const buenas = v.cifras.filter((c) => c.respaldada).length;
  const contenedor = $("verificacion");
  contenedor.replaceChildren();
  const resumen = total
    ? `${buenas} de ${total} cifras respaldadas por una herramienta`
    : "El informe no trae cifras con unidad: no hay nada que verificar";
  contenedor.append(el("p", { clase: `resumen-verificacion ${v.aprobado ? "ok" : "mal"}`, texto: resumen }));
  if (total) contenedor.append(el("ul", { clase: "lista-cifras" }, v.cifras.map((c) => el("li", { clase: c.respaldada ? "" : "mal", texto: c.texto }))));
  if (v.omitidos.length) contenedor.append(el("p", { clase: "omitidos", texto: `Hallazgos graves sin mencionar: ${v.omitidos.join(", ")}` }));
  if (v.demasiado_largo) contenedor.append(el("p", { clase: "omitidos", texto: "El informe es demasiado largo y no se pudo verificar." }));
  $("seccion-verificacion").hidden = false;
}

function mostrarRevisor(v) {
  const contenedor = $("revisor");
  contenedor.replaceChildren();
  if (!v) { $("seccion-revisor").hidden = true; return; }
  if (v.valido) {
    contenedor.append(el("p", { clase: `veredicto ${v.aprobado ? "ok" : "mal"}`, texto: v.aprobado ? "Aprobado" : "No aprobado" }));
    contenedor.append(el("ul", { clase: "criterios" }, Object.entries(CRITERIOS).map(([clave, nombre]) =>
      el("li", {}, el("span", { texto: nombre }), el("span", { clase: "puntos", "aria-label": `${v.puntajes[clave]} de 2` }, [1, 2].map((n) => el("span", { clase: `punto${v.puntajes[clave] >= n ? " lleno" : ""}` })))))));
  }
  contenedor.append(el("p", { clase: "observaciones", texto: v.motivo }));
  if (v.observaciones.length) contenedor.append(el("ul", { clase: "observaciones" }, v.observaciones.map((o) => el("li", { texto: o }))));
  $("seccion-revisor").hidden = false;
}

function mostrarCosto(c, correcciones) {
  const filas = [["Herramientas llamadas", c.llamadas], ["Tokens de entrada", entero(c.tokens_entrada)], ["Tokens de salida", entero(c.tokens_salida)], ["Tiempo total", `${c.segundos} s`], ["De ellos, el modelo", `${c.segundos_modelo} s`], ["Correcciones", correcciones]];
  $("costo").replaceChildren(...filas.flatMap(([nombre, valor]) => [el("dt", { texto: nombre }), el("dd", { texto: valor })]));
  $("seccion-costo").hidden = false;
}

function mostrarResultado(r) {
  mostrarInforme(r.texto, r.verificacion.cifras);
  const sello = $("sello");
  sello.hidden = false;
  sello.className = `sello ${r.aprobado ? "aprobado" : "reparos"}`;
  sello.textContent = r.aprobado ? "Verificado" : "Con reparos";
  mostrarVerificacion(r.verificacion);
  mostrarRevisor(r.veredicto);
  $("avisos").replaceChildren(...r.advertencias.map((a) => el("li", { texto: a })));
  $("seccion-avisos").hidden = !r.advertencias.length;
  mostrarCosto(r.costo, r.correcciones);
}

/* ---------- ciclo de un análisis ---------- */

function mostrarError(mensaje) {
  const caja = $("error");
  caja.textContent = mensaje;
  caja.hidden = false;
}

function reiniciarPantalla() {
  $("error").hidden = true;
  $("pasos").replaceChildren();
  $("cuenta-pasos").textContent = "";
  $("informe-texto").replaceChildren(el("p", { clase: "espera", texto: "Analizando… el informe aparece cuando termina la verificación de cifras." }));
  for (const item of $("progreso").children) item.classList.remove("vista");
  for (const id of ["sello", "seccion-verificacion", "seccion-revisor", "seccion-avisos", "seccion-costo"]) $(id).hidden = true;
  $("progreso").hidden = false;
  $("cuerpo").hidden = false;
  marcarFase("consultando", "en_curso");
}

const esperar = (ms) => new Promise((resolver) => setTimeout(resolver, ms));

async function analizar(pregunta) {
  reiniciarPantalla();
  $("enviar").disabled = true;
  try {
    const { id } = await api("/api/analisis", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pregunta }) });
    for (;;) {
      const trabajo = await api(`/api/analisis/${id}`);
      mostrarPasos(trabajo.pasos);
      marcarFase(trabajo.fase, trabajo.estado);
      if (trabajo.estado === "error") { mostrarError(trabajo.error); $("cuerpo").hidden = !trabajo.pasos.length; break; }
      if (trabajo.estado === "listo") { mostrarResultado(trabajo.resultado); break; }
      await esperar(ESPERA_CONSULTA_MS);
    }
  } catch (error) {
    mostrarError(error.message);
    $("cuerpo").hidden = true;
  } finally {
    $("enviar").disabled = false;
  }
}

$("formulario").addEventListener("submit", (evento) => {
  evento.preventDefault();
  const pregunta = $("pregunta").value.trim() || $("pregunta").placeholder;
  analizar(pregunta);
});
$("pregunta").addEventListener("keydown", (evento) => {
  if (evento.key === "Enter" && (evento.ctrlKey || evento.metaKey)) $("formulario").requestSubmit();
});
cargarFicha();
