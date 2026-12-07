"use strict";
/* Interfaz del agente: conversa sobre el local (o produce su informe), muestra el avance en vivo y enlaza cada cifra de
   la respuesta con su evidencia. Todo el texto del modelo se inserta como texto (nunca como HTML): la página no puede
   ejecutar lo que el modelo escriba. */

const $ = (id) => document.getElementById(id);
const ESPERA_CONSULTA_MS = 700;
const FASES = ["consultando", "verificando", "revisando", "corrigiendo", "listo"];
const NOMBRES = {
  resumen_del_local: "Resumen del local",
  consultar_otro_local: "Consulta a otro local",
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
  comparar_meses: "Comparación de meses",
  proyectar_consumo: "Proyección de consumo",
  dias_sobre_la_base: "Días sobre lo normal",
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

let enConversacion = false;
let conversacion = null; // identificador que reparte el servidor
const tarjetas = new Map(); // número de paso -> su tarjeta en el panel de evidencia

/* ---------- ficha, mapa de medidores y preguntas sugeridas ---------- */

function activarConversacion() {
  enConversacion = true;
  document.body.classList.add("chat");
  $("titulo-informe").textContent = "Conversación";
  $("enviar-texto").textContent = "Preguntar";
  $("atajo").textContent = " Enter";
  $("pregunta").placeholder = "Pregunta lo que quieras sobre el consumo de este local";
}

function ramaDe(punto, cuelga, vistos) {
  const hijos = (Object.hasOwn(cuelga, punto) ? cuelga[punto] : []).filter((h) => !vistos.has(h));
  hijos.forEach((h) => vistos.add(h));
  return el("li", {}, el("span", { texto: punto }), hijos.length ? el("ul", {}, hijos.map((h) => ramaDe(h, cuelga, vistos))) : []);
}

function mostrarMapa(mapa) {
  if (!mapa) return;
  const vistos = new Set(mapa.principales);
  $("mapa-arbol").replaceChildren(...mapa.principales.map((p) => ramaDe(p, mapa.cuelga, vistos)));
  $("mapa-origen").textContent = mapa.origen ? `según el unifilar (${mapa.origen})` : "según la configuración del local";
  $("mapa").hidden = false;
  $("ficha-principales").textContent = mapa.principales.join(" · ");
  $("ficha-principales-caja").hidden = false;
}

async function cargarFicha() {
  try {
    const [local, estado] = await Promise.all([api("/api/local"), api("/api/estado")]);
    $("ficha-local").textContent = local.nombre ?? "—";
    const p = local.periodo;
    $("ficha-periodo").textContent = p ? `${p.desde.slice(0, 10)} a ${p.hasta.slice(0, 10)} (${p.dias} días)` : "—";
    $("ficha-puntos").textContent = local.n_puntos ?? "—";
    if ($("dato-puntos")) $("dato-puntos").textContent = local.n_puntos ?? "—";
    $("ficha-modelo").textContent = estado.modelo + (estado.revisor ? " + revisor" : " (sin revisor)");
    if (estado.conversacion) activarConversacion();
    mostrarMapa(local.mapa);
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
    { clase },
    el(
      "details",
      {},
      el("summary", {}, el("span", { clase: "num", texto: paso.indice }), el("span", { clase: "nombre", texto: nombreDe(paso.herramienta) }), el("span", { clase: "tiempo", texto: formatoSegundos(paso.segundos) })),
      el("p", { clase: "args", texto: argumentos }),
      detalle,
    ),
  );
}

function mostrarPasos(turno, pasos) {
  const lista = $("pasos");
  for (const paso of pasos.slice(turno.pasos)) {
    const tarjeta = tarjetaDePaso(paso);
    tarjetas.set(paso.indice, tarjeta);
    lista.append(tarjeta);
  }
  turno.pasos = pasos.length;
  $("cuenta-pasos").textContent = lista.children.length ? `(${lista.children.length})` : "";
}

/* ---------- evidencia plegable ---------- */

// Cerrada por defecto para que la respuesta tenga todo el ancho; se abre con el botón o pulsando una cifra.
function mostrarEvidencia(abierta) {
  document.body.classList.toggle("evidencia-abierta", abierta);
  $("ver-evidencia").setAttribute("aria-expanded", String(abierta));
  $("ver-evidencia").textContent = abierta ? "Ocultar evidencia" : "Ver evidencia";
}

$("ver-evidencia").addEventListener("click", () => mostrarEvidencia(!document.body.classList.contains("evidencia-abierta")));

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
  const paso = cifra.paso ? tarjetas.get(cifra.paso) : null;
  if (paso) {
    const resaltar = (si) => { nodo.classList.toggle("resaltada", si); paso.classList.toggle("resaltado", si); };
    nodo.addEventListener("mouseenter", () => resaltar(true));
    nodo.addEventListener("mouseleave", () => resaltar(false));
    nodo.addEventListener("focus", () => resaltar(true));
    nodo.addEventListener("blur", () => resaltar(false));
    nodo.addEventListener("click", () => { mostrarEvidencia(true); paso.querySelector("details").open = true; paso.scrollIntoView({ behavior: "smooth", block: "center" }); });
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

function mostrarInforme(contenedor, texto, cifras) {
  const expresion = expresionDeCifras(cifras);
  contenedor.replaceChildren();
  for (const b of bloquesDe(texto)) {
    if (b.tipo === "h") contenedor.append(el("h3", {}, enLinea(b.texto, cifras, expresion)));
    else if (b.tipo === "p") contenedor.append(el("p", {}, enLinea(b.texto, cifras, expresion)));
    else contenedor.append(el(b.tipo, {}, b.items.map((i) => itemDeLista(i, cifras, expresion))));
  }
  if (!texto.trim()) contenedor.append(el("p", { texto: "El agente no produjo una respuesta." }));
}

/* ---------- panel de evidencia ---------- */

function mostrarVerificacion(v) {
  const total = v.cifras.length;
  const buenas = v.cifras.filter((c) => c.respaldada).length;
  const contenedor = $("verificacion");
  contenedor.replaceChildren();
  const resumen = total
    ? `${buenas} de ${total} cifras respaldadas por una herramienta`
    : "La respuesta no trae cifras con unidad: no hay nada que verificar";
  contenedor.append(el("p", { clase: `resumen-verificacion ${v.aprobado ? "ok" : "mal"}`, texto: resumen }));
  if (total) contenedor.append(el("ul", { clase: "lista-cifras" }, v.cifras.map((c) => el("li", { clase: c.respaldada ? "" : "mal", texto: c.texto }))));
  if (v.omitidos.length) contenedor.append(el("p", { clase: "omitidos", texto: `Hallazgos graves sin mencionar: ${v.omitidos.join(", ")}` }));
  if (v.demasiado_largo) contenedor.append(el("p", { clase: "omitidos", texto: "La respuesta es demasiado larga y no se pudo verificar." }));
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

function pieDelTurno(r) {
  const cifras = r.verificacion.cifras;
  const buenas = cifras.filter((c) => c.respaldada).length;
  const detalle = cifras.length ? `${buenas} de ${cifras.length} cifras respaldadas` : "sin cifras que verificar";
  const sello = r.aprobado && !cifras.length
    ? []
    : [el("p", { clase: `sello ${r.aprobado ? "aprobado" : "reparos"}`, texto: r.aprobado ? "Verificado" : "Con reparos" })];
  return [...sello, el("span", { texto: `${detalle} · ${r.costo.segundos} s` })];
}

function mostrarResultado(turno, r) {
  mostrarInforme(turno.texto, r.texto, r.verificacion.cifras);
  turno.pie.replaceChildren(...pieDelTurno(r));
  mostrarVerificacion(r.verificacion);
  mostrarRevisor(r.veredicto);
  $("avisos").replaceChildren(...r.advertencias.map((a) => el("li", { texto: a })));
  $("seccion-avisos").hidden = !r.advertencias.length;
  mostrarCosto(r.costo, r.correcciones);
}

/* ---------- ciclo de una pregunta ---------- */

function mostrarError(mensaje) {
  const caja = $("error");
  caja.textContent = mensaje;
  caja.hidden = false;
}

const SECCIONES_DEL_RESULTADO = ["seccion-verificacion", "seccion-revisor", "seccion-avisos", "seccion-costo"];

function limpiar() {
  tarjetas.clear();
  $("hilo").replaceChildren();
  $("pasos").replaceChildren();
  $("cuenta-pasos").textContent = "";
  for (const id of SECCIONES_DEL_RESULTADO) $(id).hidden = true;
}

function nuevoTurno(pregunta) {
  const texto = el("div", { clase: "informe-texto" }, el("p", { clase: "espera", texto: "Analizando… la respuesta aparece cuando termina la verificación de cifras." }));
  const pie = el("div", { clase: "turno-pie" });
  const nodo = el("section", { clase: "turno" }, el("p", { clase: "turno-pregunta", texto: pregunta }), texto, pie);
  $("hilo").append(nodo);
  return { nodo, texto, pie, pasos: 0 };
}

function prepararPantalla() {
  $("error").hidden = true;
  for (const item of $("progreso").children) item.classList.remove("vista");
  for (const id of SECCIONES_DEL_RESULTADO) $(id).hidden = true;
  $("progreso").hidden = false;
  $("cuerpo").hidden = false;
  marcarFase("consultando", "en_curso");
}

function sinRespuesta(turno, pregunta, mensaje) {
  mostrarError(mensaje);
  turno.texto.replaceChildren(el("p", { clase: "espera", texto: "No se pudo responder esta pregunta." }));
  if (enConversacion && !$("pregunta").value) $("pregunta").value = pregunta; // para reintentar sin volver a escribir
}

const esperar = (ms) => new Promise((resolver) => setTimeout(resolver, ms));

async function seguir(id, turno, pregunta) {
  for (;;) {
    const trabajo = await api(`/api/analisis/${id}`);
    mostrarPasos(turno, trabajo.pasos);
    marcarFase(trabajo.fase, trabajo.estado);
    if (trabajo.estado === "error") return sinRespuesta(turno, pregunta, trabajo.error);
    if (trabajo.estado === "listo") return mostrarResultado(turno, trabajo.resultado);
    await esperar(ESPERA_CONSULTA_MS);
  }
}

async function analizar(pregunta) {
  if (!enConversacion) limpiar();
  prepararPantalla();
  const turno = nuevoTurno(pregunta);
  $("enviar").disabled = true;
  $("nueva").disabled = true;
  if (enConversacion) {
    $("pregunta").value = "";
    turno.nodo.scrollIntoView({ behavior: "smooth", block: "start" });
  }
  try {
    const pedido = conversacion ? { pregunta, conversacion } : { pregunta };
    const creado = await api("/api/analisis", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(pedido) });
    conversacion = creado.conversacion || null;
    await seguir(creado.id, turno, pregunta);
  } catch (error) {
    sinRespuesta(turno, pregunta, error.message);
  } finally {
    $("enviar").disabled = false;
    $("nueva").disabled = false;
    $("nueva").hidden = !enConversacion;
    if (enConversacion) {
      $("progreso").hidden = true;
      turno.nodo.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }
}

$("formulario").addEventListener("submit", (evento) => {
  evento.preventDefault();
  if ($("enviar").disabled) return;
  const escrita = $("pregunta").value.trim();
  const pregunta = escrita || (enConversacion ? "" : $("pregunta").placeholder);
  if (pregunta) analizar(pregunta);
});
$("pregunta").addEventListener("keydown", (evento) => {
  if (evento.key !== "Enter" || evento.isComposing) return;
  const conAtajo = evento.ctrlKey || evento.metaKey;
  if (conAtajo || (enConversacion && !evento.shiftKey)) {
    evento.preventDefault();
    $("formulario").requestSubmit();
  }
});
$("nueva").addEventListener("click", () => {
  conversacion = null;
  limpiar();
  for (const id of ["cuerpo", "error", "progreso", "nueva"]) $(id).hidden = true;
  $("pregunta").value = "";
  $("pregunta").focus();
});
cargarFicha();
