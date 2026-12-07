/* Adjuntar el plano unifilar (.dwg/.dxf), los recibos (.pdf) y las mediciones (.csv, opcional) en el chat.
   El servidor reconoce el formato por el contenido y lo procesa en orden; aquí solo se sube, se sigue el avance y se
   muestra lo que el servidor reconoció. Ninguna cifra se calcula en la página: todo sale del resumen del servidor. */

const ESPERA_ADJUNTOS_MS = 1500;
const EXTENSIONES_ADJUNTO = [".dwg", ".dxf", ".pdf", ".csv"];
const ESTADOS_ADJUNTO = {
  subiendo: "subiendo…",
  en_cola: "en espera",
  leyendo: "leyendo…",
  listo: "listo",
  error: "no se pudo leer",
};
const LEYENDO = { pdf: "leyendo el recibo (unos 45 s)…", dwg: "leyendo el plano…", dxf: "leyendo el plano…", csv: "leyendo las mediciones…" };
// la etiqueta solo acompaña la espera: al terminar, la tarjeta del chat ya dice lo que se leyó
const SE_VA_AL_TERMINAR_MS = 3000;
const MESES_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"];

const adj = { filas: new Map(), mostrados: new Set(), version: 0, sondeando: false };

const mesLegible = (aaaamm) => {
  const [anio, mes] = String(aaaamm || "").split("-").map(Number);
  return anio && mes >= 1 && mes <= 12 ? `${MESES_ES[mes - 1]} ${anio}` : "mes sin identificar";
};
const dinero = (moneda, monto) => {
  const simbolo = { PEN: "S/", USD: "US$" }[moneda] || moneda;
  return `${simbolo} ${new Intl.NumberFormat("es-PE", { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(monto)}`;
};
const plural = (n, uno, varios) => `${entero(n)} ${n === 1 ? uno : varios}`;

/* ---------- chips de cada archivo ---------- */

function filaDeAdjunto(clave, nombre, formato) {
  const estado = el("span", { clase: "adj-estado" });
  const detalle = el("span", { clase: "adj-detalle" });
  const nodo = el("li", { clase: "adj" }, el("span", { clase: "adj-icono", "aria-hidden": "true" }), el("span", { clase: "adj-nombre", texto: nombre }), estado, detalle);
  $("lista-adjuntos").append(nodo);
  $("lista-adjuntos").hidden = false;
  const fila = { nodo, estado, detalle };
  adj.filas.set(clave, fila);
  pintarFila(fila, { estado: "subiendo", formato });
  return fila;
}

function quitarFila(fila) {
  fila.nodo.remove();
  for (const [clave, otra] of adj.filas) if (otra === fila) adj.filas.delete(clave);
  if (!$("lista-adjuntos").children.length) $("lista-adjuntos").hidden = true;
}

function pintarFila(fila, adjunto) {
  fila.nodo.dataset.estado = adjunto.estado;
  if (adjunto.formato) fila.nodo.dataset.formato = adjunto.formato;
  const leyendo = adjunto.estado === "leyendo" && LEYENDO[adjunto.formato];
  fila.estado.textContent = leyendo || ESTADOS_ADJUNTO[adjunto.estado] || adjunto.estado;
  fila.detalle.textContent = adjunto.estado === "error" ? adjunto.mensaje || "" : "";
  if (adjunto.estado === "listo" && !fila.yendose) {
    fila.yendose = true;
    setTimeout(() => quitarFila(fila), SE_VA_AL_TERMINAR_MS);
  }
  if (adjunto.estado === "error" && !fila.nodo.querySelector(".adj-cerrar")) {
    const cerrar = el("button", { type: "button", clase: "adj-cerrar", texto: "✕", "aria-label": "Quitar este aviso" });
    cerrar.addEventListener("click", () => quitarFila(fila));
    fila.nodo.append(cerrar);
  }
}

/* ---------- subir ---------- */

async function subirArchivo(archivo) {
  const clave = `local-${adj.filas.size}-${archivo.name}`;
  const fila = filaDeAdjunto(clave, archivo.name, null);
  try {
    const creado = await api("/api/adjuntos", {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream", "X-Nombre-Archivo": encodeURIComponent(archivo.name) },
      body: archivo,
    });
    adj.filas.delete(clave);
    adj.filas.set(creado.id, fila);
    pintarFila(fila, creado);
  } catch (error) {
    pintarFila(fila, { estado: "error", mensaje: error.message.split("\n")[0].replace(/^ERROR:\s*/, "") });
  }
}

async function adjuntar(archivos) {
  const lista = [...archivos];
  if (!lista.length) return;
  for (const archivo of lista) await subirArchivo(archivo); // de a uno: el servidor los procesa en ese orden
  sondearAdjuntos();
}

/* ---------- avance y tarjeta de lo reconocido ---------- */

async function sondearAdjuntos() {
  if (adj.sondeando) return;
  adj.sondeando = true;
  try {
    for (;;) {
      const estado = await api("/api/adjuntos");
      let huboPlano = false;
      for (const adjunto of estado.adjuntos) {
        const fila = adj.filas.get(adjunto.id);
        if (fila) pintarFila(fila, adjunto);
        if (adjunto.estado === "listo" && !adj.mostrados.has(adjunto.id)) {
          adj.mostrados.add(adjunto.id);
          huboPlano ||= ["plano", "mediciones"].includes(adjunto.resumen?.tipo); // ambos cambian el panorama
          mostrarReconocido(adjunto);
        }
      }
      if (estado.version !== adj.version) {
        adj.version = estado.version;
        await refrescarLocal(huboPlano);
      }
      if (!estado.adjuntos.some((a) => a.estado === "en_cola" || a.estado === "leyendo")) break;
      await esperar(ESPERA_ADJUNTOS_MS);
    }
  } catch (error) {
    console.warn("No se pudo seguir el avance de los adjuntos.", error);
  } finally {
    adj.sondeando = false;
  }
}

async function refrescarLocal(conPlano) {
  try {
    const local = await api("/api/local");
    $("ficha-local").textContent = local.nombre ?? "—";
    const p = local.periodo;
    $("ficha-periodo").textContent = p ? `${p.desde.slice(0, 10)} a ${p.hasta.slice(0, 10)} (${p.dias} días)` : "sin datos aún";
    $("ficha-puntos").textContent = local.n_puntos ?? "—";
    if ($("dato-puntos")) $("dato-puntos").textContent = local.n_puntos ?? "—";
    if (local.mapa) mostrarMapa(local.mapa);
    else { $("mapa").hidden = true; $("ficha-principales-caja").hidden = true; }
  } catch (error) {
    console.warn("No se pudo refrescar la ficha del local.", error);
  }
  if (typeof recargarLocales === "function") recargarLocales(); // un local vacío pudo pasar a tener datos
  if (conPlano && typeof cargarPanorama === "function") {
    if (typeof detenerRecorrido === "function") detenerRecorrido();
    $("panorama-espera").hidden = false;
    $("panorama-contenido").hidden = true;
    cargarPanorama();
  }
}

function lineasDePlano(r) {
  const lineas = [
    `${plural(r.tableros, "tablero", "tableros")} con su potencia instalada`,
    `${plural(r.bancos, "banco de condensadores", "bancos de condensadores")}`,
    `${plural(r.relaciones_tc, "relación de transformador de corriente", "relaciones de transformador de corriente")}`,
  ];
  if (r.medidores_reconocidos !== null && r.medidores_reconocidos !== undefined) {
    lineas.push(`${plural(r.medidores_reconocidos, "nombre del plano casado", "nombres del plano casados")} con los medidores del local`);
  }
  const padres = Object.keys(r.jerarquia || {});
  if (padres.length) lineas.push(`jerarquía de medidores: ${padres.map((p) => `${p} → ${r.jerarquia[p].length}`).join(" · ")}`);
  return lineas;
}

function lineasDeRecibo(r) {
  const lineas = r.meses.map((m) => {
    const partes = [mesLegible(m.mes)];
    if (m.kwh !== null && m.kwh !== undefined) partes.push(`${entero(Math.round(m.kwh))} kWh`);
    for (const [moneda, monto] of Object.entries(m.total_a_pagar || {})) partes.push(`total ${dinero(moneda, monto)}`);
    if (m.dudosa) partes.push("lectura dudosa: revisar el PDF");
    return partes.join(" · ");
  });
  if (r.reemplazo) lineas.push("ya había un recibo de ese mes en este local: este lo reemplaza");
  lineas.push(`${plural(r.meses_en_total, "mes", "meses")} con recibo en total`);
  return lineas;
}

const COLUMNAS_CLAVE_ES = { punto: "medidor", kwh_adelante: "energía activa", p_raw: "potencia activa" };
const COLUMNAS_CLAVE = Object.keys(COLUMNAS_CLAVE_ES);

function lineasDeMediciones(r) {
  const lineas = [
    `${plural(r.puntos, "punto de medición", "puntos de medición")} · ${entero(r.filas)} lecturas`,
    `del ${r.desde} al ${r.hasta}, una lectura cada ${entero(Math.round(r.cadencia_min))} min`,
  ];
  const columnas = Object.entries(r.columnas || {});
  // las claves (cuándo, qué medidor, cuánta energía) se nombran; el resto solo se cuenta
  const claves = columnas.filter(([campo]) => COLUMNAS_CLAVE.includes(campo));
  if (columnas.length) {
    const nombradas = claves.map(([campo, col]) => `«${col}» como ${COLUMNAS_CLAVE_ES[campo]}`).join(" · ");
    lineas.push(`${plural(columnas.length, "columna entendida", "columnas entendidas")}${nombradas ? `: ${nombradas}` : ""}`);
  }
  if (r.medidores_reconocidos !== null && r.medidores_reconocidos !== undefined) {
    lineas.push(`${plural(r.medidores_reconocidos, "nombre del plano casado", "nombres del plano casados")} con estos medidores`);
  }
  if (r.reemplaza_a) lineas.push(`reemplaza a las mediciones anteriores de este local (${r.reemplaza_a}); el plano y los recibos se conservan`);
  return lineas;
}

const TITULOS_DEL_ADJUNTO = { plano: "Plano unifilar reconocido", recibo: "Recibo reconocido", mediciones: "Mediciones reconocidas" };

const PREGUNTAS_DEL_ADJUNTO = {
  mediciones: ["¿Qué patrones de consumo ves y dónde puedo ahorrar?", "¿Qué medidor consume más fuera del horario de atención?"],
  plano: ["¿Cuáles son mis puntos de medición principales y qué cuelga de cada uno?", "¿Cuánta carga tiene instalada cada tablero según el plano?"],
  recibo: ["¿Cuánto consumí y pagué cada mes según los recibos?", "¿Algún recibo trae un error que deba reclamar al proveedor?"],
};

function mostrarReconocido(adjunto) {
  const r = adjunto.resumen || {};
  const esPlano = r.tipo === "plano";
  const titulo = TITULOS_DEL_ADJUNTO[r.tipo] || "Archivo reconocido";
  const lineas = esPlano ? lineasDePlano(r) : r.tipo === "mediciones" ? lineasDeMediciones(r) : lineasDeRecibo(r);
  if (esPlano && r.reemplaza_a) lineas.push(`reemplaza al plano anterior de este local (${r.reemplaza_a}); los otros locales no cambian`);
  const avisos = (r.avisos || []).map((a) => el("li", { clase: "adj-aviso", texto: a }));
  const preguntas = (PREGUNTAS_DEL_ADJUNTO[r.tipo] || []).map((p) => {
    const boton = el("button", { type: "button", texto: p });
    boton.addEventListener("click", () => {
      $("pregunta").value = p;
      $("formulario").requestSubmit();
    });
    return el("li", {}, boton);
  });
  const tarjeta = el(
    "section",
    { clase: `turno adjunto-reconocido es-${r.tipo === "mediciones" ? "mediciones" : esPlano ? "plano" : "recibo"}` },
    el("p", { clase: "adj-titulo" }, el("strong", { texto: titulo }), " ", el("span", { clase: "adj-archivo", texto: adjunto.nombre }),
      r.local ? el("span", { clase: "adj-local", texto: ` · para «${r.local}»` }) : []),
    el("ul", { clase: "adj-lineas" }, lineas.map((l) => el("li", { texto: l })), avisos),
    preguntas.length ? el("ul", { clase: "sugeridas adj-preguntas", "aria-label": "Preguntas sobre lo adjuntado" }, preguntas) : [],
    el("p", { clase: "adj-nota", texto: "Leído por las herramientas del sistema; desde ahora puedes preguntar con estos datos." }),
  );
  $("cuerpo").hidden = false;
  $("hilo").append(tarjeta);
  tarjeta.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

/* ---------- botón y arrastrar y soltar ---------- */

function aceptable(archivo) {
  const nombre = archivo.name.toLowerCase();
  return EXTENSIONES_ADJUNTO.some((ext) => nombre.endsWith(ext)) || archivo.type === "application/pdf";
}

function activarAdjuntos() {
  document.body.classList.add("con-adjuntos");
  $("adjuntar").hidden = false;
  $("adjuntar").addEventListener("click", () => $("archivos").click());
  $("archivos").addEventListener("change", () => {
    adjuntar($("archivos").files);
    $("archivos").value = "";
  });
  const zona = $("formulario");
  let dentro = 0;
  zona.addEventListener("dragenter", (evento) => {
    if (![...(evento.dataTransfer?.types || [])].includes("Files")) return;
    dentro += 1;
    zona.classList.add("soltando");
    $("soltar-aqui").hidden = false;
  });
  zona.addEventListener("dragover", (evento) => evento.preventDefault());
  zona.addEventListener("dragleave", () => {
    dentro = Math.max(0, dentro - 1);
    if (!dentro) { zona.classList.remove("soltando"); $("soltar-aqui").hidden = true; }
  });
  zona.addEventListener("drop", (evento) => {
    evento.preventDefault();
    dentro = 0;
    zona.classList.remove("soltando");
    $("soltar-aqui").hidden = true;
    const archivos = [...(evento.dataTransfer?.files || [])];
    const buenos = archivos.filter(aceptable);
    for (const malo of archivos.filter((a) => !aceptable(a))) {
      pintarFila(filaDeAdjunto(`rechazo-${malo.name}`, malo.name, null), { estado: "error", mensaje: "solo se aceptan planos .dwg/.dxf, recibos .pdf y mediciones .csv" });
    }
    adjuntar(buenos);
  });
}

(async () => {
  try {
    const estado = await api("/api/estado");
    if (!estado.adjuntos) return;
    activarAdjuntos();
    const previos = await api("/api/adjuntos"); // al recargar la página se siguen viendo los de esta sesión
    adj.version = previos.version;
    for (const adjunto of previos.adjuntos) {
      if (adjunto.estado === "listo") { adj.mostrados.add(adjunto.id); continue; } // ya terminó: no hay nada que seguir
      pintarFila(filaDeAdjunto(adjunto.id, adjunto.nombre, adjunto.formato), adjunto);
    }
    if (previos.adjuntos.some((a) => a.estado === "en_cola" || a.estado === "leyendo")) sondearAdjuntos();
  } catch (error) {
    console.warn("Adjuntar no está disponible.", error);
  }
})();
