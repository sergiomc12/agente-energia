"use strict";
/* La portada del local: hallazgos, unifilar navegable y consumo por mes. Los datos salen de /api/panorama (las mismas
   herramientas del agente, sin el modelo) y cada elemento lleva a una pregunta. Si la portada falla, la página sigue
   siendo la conversación de siempre. Se carga después de app.js y usa sus ayudas ($, el, api, esperar). */

const SVG_NS = "http://www.w3.org/2000/svg";
const MESES_CORTOS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];
const MESES_LARGOS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"];
const NODO = { ancho: 214, alto: 42, huecoX: 44, huecoY: 8, grupo: 16, x0: 34 };
const GRAFICO = { ancho: 520, alto: 300, izquierda: 54, derecha: 8, arriba: 22, abajo: 30 };
const MAX_SERIES = 4;
const PAUSA_ENTRE_MESES_MS = 1300;
const INTENTOS_DE_PORTADA = 200;
const ICONOS = { medicion: "⚠", ahorro: "S/", anomalia: "↗", proyeccion: "◷" };

const portada = { datos: null, mes: 0, elegido: null, vista: null, reloj: null, nodos: new Map() };

const miles = (n) => (n === null || n === undefined ? "—" : new Intl.NumberFormat("de-DE", { maximumFractionDigits: 0 }).format(n));
const mesCorto = (mes) => MESES_CORTOS[Number(mes.slice(5, 7)) - 1];
const mesLargo = (mes) => MESES_LARGOS[Number(mes.slice(5, 7)) - 1];
const enMiles = (n) => (n >= 1000 ? `${new Intl.NumberFormat("de-DE", { maximumFractionDigits: 1 }).format(n / 1000)} mil` : miles(n));
const rotuloDeBarra = (n) => (n === null || n === undefined ? "—" : n >= 1000 ? `${new Intl.NumberFormat("de-DE", { maximumFractionDigits: 1 }).format(n / 1000)}k` : miles(n));
const alertaDe = (nombre) => (Object.hasOwn(portada.datos.alertas, nombre) ? portada.datos.alertas[nombre] : null);
const recortar = (texto, maximo) => (texto.length > maximo ? `${texto.slice(0, maximo - 1)}…` : texto);

/* «Tablero TD-01 (Alumbrado General)» -> TD-01 / Alumbrado General */
function nombreCorto(nombre) {
  const limpio = nombre.replace(/\s+/g, " ").trim();
  const partes = limpio.match(/^(.*?)\s*\((.*)\)$/);
  const titulo = (partes ? partes[1] : limpio).replace(/^(tablero|llave general)\s+/i, "");
  return { titulo, detalle: partes ? partes[2] : /^llave general/i.test(limpio) ? "Llave general" : "" };
}

function svg(etiqueta, atributos = {}, ...hijos) {
  const nodo = document.createElementNS(SVG_NS, etiqueta);
  for (const [clave, valor] of Object.entries(atributos)) {
    if (clave === "texto") nodo.textContent = valor;
    else if (valor !== null && valor !== undefined) nodo.setAttribute(clave === "clase" ? "class" : clave, valor);
  }
  nodo.append(...hijos.flat().filter(Boolean));
  return nodo;
}

function alPulsar(nodo, accion) {
  nodo.addEventListener("click", accion);
  nodo.addEventListener("keydown", (evento) => {
    if (evento.key !== "Enter" && evento.key !== " ") return;
    evento.preventDefault();
    accion();
  });
}

/* Todo elemento de la portada termina en una pregunta al agente. */
function preguntar(texto) {
  detenerRecorrido();
  abrirPanorama(false);
  $("pregunta").value = texto;
  if (!$("enviar").disabled) $("formulario").requestSubmit(); // con otra en curso queda escrita para enviarla después
}

function botonDePregunta(rotulo, pregunta) {
  const boton = el("button", { type: "button", clase: "secundario", texto: rotulo, title: pregunta });
  boton.addEventListener("click", () => preguntar(pregunta));
  return boton;
}

/* ---------- hallazgos ---------- */

function tarjetaDeHallazgo(h) {
  const boton = el(
    "button",
    { type: "button", clase: `hallazgo ${h.tipo}`, title: h.pregunta },
    el("span", { clase: "h-titulo" }, el("span", { clase: "h-icono", "aria-hidden": "true", texto: ICONOS[h.tipo] || "•" }), el("span", { texto: h.titulo })),
    el("span", { clase: "h-cifra", texto: h.cifra }),
    h.alcance ? el("span", { clase: "h-alcance", texto: h.alcance }) : [],
    el("span", { clase: "h-detalle", texto: h.detalle }),
    h.confianza ? el("span", { clase: "h-confianza", texto: `Confianza ${h.confianza}` }) : [],
    el("span", { clase: "h-accion", texto: "Preguntar al agente →" }),
  );
  boton.addEventListener("click", () => preguntar(h.pregunta));
  return el("li", {}, boton);
}

/* ---------- unifilar ---------- */

function arbolDe(medidores) {
  const enPlano = medidores.filter((m) => m.en_unifilar);
  const nombres = new Set(enPlano.map((m) => m.nombre));
  const hijos = new Map();
  const orden = (a, b) => nombreCorto(a.nombre).titulo.localeCompare(nombreCorto(b.nombre).titulo, "es", { numeric: true });
  for (const m of [...enPlano].sort(orden)) {
    if (m.padre && nombres.has(m.padre)) hijos.set(m.padre, [...(hijos.get(m.padre) || []), m]);
  }
  const raices = enPlano.filter((m) => !m.padre || !nombres.has(m.padre));
  return { raices: raices.sort((a, b) => Number(b.principal) - Number(a.principal)), hijos };
}

/* Árbol de izquierda a derecha: cada hoja ocupa una fila y cada tablero queda al centro de lo que alimenta. */
function colocar(arbol) {
  const puestos = new Map();
  const vistos = new Set();
  let y = 14;
  let niveles = 1;
  const visitar = (medidor, nivel) => {
    vistos.add(medidor.nombre);
    niveles = Math.max(niveles, nivel + 1);
    const hijos = (arbol.hijos.get(medidor.nombre) || []).filter((h) => !vistos.has(h.nombre));
    let fila = y;
    if (hijos.length) {
      const filas = hijos.map((h) => visitar(h, nivel + 1));
      fila = (filas[0] + filas[filas.length - 1]) / 2;
    } else y += NODO.alto + NODO.huecoY;
    puestos.set(medidor.nombre, { medidor, x: NODO.x0 + nivel * (NODO.ancho + NODO.huecoX), y: fila });
    return fila;
  };
  for (const raiz of arbol.raices) {
    if (vistos.has(raiz.nombre)) continue;
    visitar(raiz, 0);
    y += NODO.grupo;
  }
  const ancho = NODO.x0 + niveles * NODO.ancho + (niveles - 1) * NODO.huecoX + 14;
  return { puestos, ancho, alto: y - NODO.grupo + 4 };
}

const SIN_MOVIMIENTO = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const DURACION_CONTEO_MS = 650;
const decimales = (n, d) => (n === null || n === undefined ? "—" : new Intl.NumberFormat("de-DE", { maximumFractionDigits: d }).format(n));
const tieneDato = (v) => v !== null && v !== undefined;
const medidorDe = (nombre) => portada.datos.medidores.find((m) => m.nombre === nombre);
const fechaHora = (texto) => (texto ? `${texto.slice(8, 10)}/${texto.slice(5, 7)} a las ${texto.slice(11, 16)}` : "");

/* Una cifra que corre hasta su valor nuevo: el número final es siempre el de la herramienta. */
function contar(nodo, hasta, formato = miles) {
  const desde = Number(nodo.getAttribute("data-valor") || 0);
  nodo.setAttribute("data-valor", hasta ?? 0);
  if (hasta === null || hasta === undefined || SIN_MOVIMIENTO || desde === hasta) { nodo.textContent = formato(hasta); return; }
  const inicio = performance.now();
  const paso = (ahora) => {
    const t = Math.min(1, (ahora - inicio) / DURACION_CONTEO_MS);
    const suave = 1 - (1 - t) ** 3;
    nodo.textContent = t < 1 ? formato(desde + (hasta - desde) * suave) : formato(hasta);
    if (t < 1 && nodo.getAttribute("data-valor") === String(hasta)) requestAnimationFrame(paso);
  };
  requestAnimationFrame(paso);
}

/* ---------- unifilar: se arma una vez y luego solo cambian grosores, velocidades, cifras y el camino elegido ---------- */

function cable(camino, medidor) {
  return [
    svg("path", { d: camino, clase: "cable", pathLength: 1, "data-cable": medidor.nombre }),
    svg("path", { d: camino, clase: "flujo", "data-cable": medidor.nombre }),
  ];
}

function nodoDelPlano({ medidor, x, y }, nivel) {
  const alerta = alertaDe(medidor.nombre);
  const { titulo, detalle } = nombreCorto(medidor.nombre);
  const clases = ["nodo", alerta ? alerta.nivel : "", medidor.principal ? "principal" : ""].filter(Boolean).join(" ");
  const valor = svg("text", { clase: "n-valor", x: NODO.ancho - 10, y: 18, "text-anchor": "end", texto: "0" });
  const cuerpo = svg(
    "g",
    { clase: "nodo-cuerpo" },
    svg("rect", { clase: "halo", x: -4, y: -4, width: NODO.ancho + 8, height: NODO.alto + 8, rx: 8 }),
    svg("rect", { clase: "caja", width: NODO.ancho, height: NODO.alto, rx: 5 }),
    svg("rect", { clase: "carga", x: 1, y: NODO.alto - 4, width: 0, height: 3, rx: 1.5 }),
    svg("text", { clase: "n-titulo", x: 10, y: detalle ? 18 : 26, texto: recortar(titulo, 17) }),
    detalle ? svg("text", { clase: "n-detalle", x: 10, y: 33, texto: recortar(detalle, 24) }) : null,
    valor,
    svg("text", { clase: "n-unidad", x: NODO.ancho - 10, y: 33, "text-anchor": "end", texto: "kWh" }),
    alerta ? svg("g", { clase: "marca" }, svg("circle", { cx: NODO.ancho, cy: 2, r: 9 }), svg("text", { x: NODO.ancho, y: 6, "text-anchor": "middle", texto: "!" })) : null,
  );
  cuerpo.style.animationDelay = `${0.12 + nivel * 0.18}s`;
  const grupo = svg("g", { clase: clases, transform: `translate(${x} ${y})`, tabindex: "0", role: "button", "data-medidor": medidor.nombre, "aria-label": `${medidor.nombre}. ${alerta ? alerta.texto : ""} Ver su ficha.` }, svg("title", { texto: medidor.nombre }), cuerpo);
  alPulsar(grupo, () => elegirMedidor(medidor.nombre, true));
  portada.nodos.set(medidor.nombre, { grupo, valor });
  return grupo;
}

function dibujarUnifilar() {
  const arbol = arbolDe(portada.datos.medidores);
  const { puestos, ancho, alto } = colocar(arbol);
  const centro = (p) => p.y + NODO.alto / 2;
  const nivelDe = (p) => Math.round((p.x - NODO.x0) / (NODO.ancho + NODO.huecoX));
  const cables = [];
  portada.nodos = new Map();
  // sin jerarquía no se sabe qué alimenta a qué: se muestran los medidores sin dibujar conexiones
  const conPlano = arbol.hijos.size > 0;
  $("titulo-plano").textContent = conPlano ? "Unifilar en vivo" : "Medidores del local (sin plano unifilar)";
  const raices = conPlano ? arbol.raices.map((r) => puestos.get(r.nombre)).filter(Boolean) : [];
  for (const raiz of raices) cables.push(cable(`M 14 ${centro(raiz)} H ${raiz.x}`, raiz.medidor));
  if (raices.length) cables.unshift([svg("path", { clase: "barra", d: `M 14 ${Math.min(...raices.map(centro)) - 22} V ${Math.max(...raices.map(centro))}` })]);
  for (const [nombre, hijos] of arbol.hijos) {
    const padre = puestos.get(nombre);
    for (const hijo of hijos) {
      const destino = puestos.get(hijo.nombre);
      if (!padre || !destino || destino.medidor.padre !== nombre) continue;
      const salida = padre.x + NODO.ancho;
      cables.push(cable(`M ${salida} ${centro(padre)} H ${salida + NODO.huecoX / 2} V ${centro(destino)} H ${destino.x}`, hijo));
    }
  }
  const origen = raices.length ? Math.min(...raices.map(centro)) - 22 : 0;
  const red = raices.length ? svg("g", { clase: "red" }, svg("circle", { clase: "onda", cx: 14, cy: origen, r: 10 }), svg("circle", { cx: 14, cy: origen, r: 10 }), svg("text", { x: 14, y: origen + 5, "text-anchor": "middle", texto: "∿" })) : null;
  const anchoVisto = Math.max(ancho, NODO.x0 + 3 * NODO.ancho + 2 * NODO.huecoX + 14); // misma escala con pocas columnas
  const lienzo = svg("svg", { viewBox: `${(ancho - anchoVisto) / 2} ${Math.min(0, origen - 12)} ${anchoVisto} ${alto - Math.min(0, origen - 12)}`, role: "group", "aria-label": "Diagrama unifilar: cada caja es un medidor con la energía del mes elegido" }, cables.flat(), red, [...puestos.values()].map((p) => nodoDelPlano(p, nivelDe(p))));
  $("unifilar").replaceChildren(lienzo);
  actualizarUnifilar();
}

/* Grosor y velocidad del flujo según la energía del mes; las cifras corren hasta su valor. */
function actualizarUnifilar() {
  const { datos } = portada;
  const maximo = Math.max(1, ...datos.medidores.filter((m) => m.en_unifilar).flatMap((m) => m.kwh.map((v) => v || 0)));
  const maximoDelMes = Math.max(1, ...datos.medidores.filter((m) => m.en_unifilar).map((m) => m.kwh[portada.mes] || 0));
  for (const trazo of document.querySelectorAll("#unifilar [data-cable]")) {
    const kwh = Math.max(0, medidorDe(trazo.getAttribute("data-cable")).kwh[portada.mes] || 0);
    const proporcion = Math.sqrt(kwh / maximo);
    const grosor = 1.5 + 6.5 * proporcion;
    if (trazo.classList.contains("cable")) trazo.style.strokeWidth = `${grosor}px`;
    else {
      trazo.style.strokeWidth = `${Math.max(1.2, grosor * 0.55)}px`;
      trazo.style.animationDuration = `${(2.4 - 1.9 * proporcion).toFixed(2)}s`; // más energía, flujo más rápido
      trazo.classList.toggle("quieto", kwh === 0);
    }
  }
  for (const [nombre, { valor, grupo }] of portada.nodos) {
    const kwh = medidorDe(nombre).kwh[portada.mes];
    contar(valor, kwh);
    grupo.querySelector(".carga").style.width = `${((NODO.ancho - 2) * Math.max(0, kwh || 0)) / maximoDelMes}px`;
  }
  marcarCamino();
}

/* El camino de la energía desde la red hasta el medidor elegido. */
function marcarCamino() {
  const camino = new Set();
  for (let m = medidorDe(portada.elegido); m && !camino.has(m.nombre); m = m.padre ? medidorDe(m.padre) : null) camino.add(m.nombre);
  const lienzo = document.querySelector("#unifilar svg");
  if (lienzo) lienzo.classList.toggle("con-eleccion", camino.size > 0);
  for (const trazo of document.querySelectorAll("#unifilar [data-cable]")) trazo.classList.toggle("camino", camino.has(trazo.getAttribute("data-cable")));
  for (const nodo of document.querySelectorAll("[data-medidor]")) {
    const nombre = nodo.getAttribute("data-medidor");
    nodo.classList.toggle("elegido", nombre === portada.elegido);
    nodo.classList.toggle("en-camino", camino.has(nombre) && nombre !== portada.elegido);
  }
}

function elegirMedidor(nombre, porElUsuario = false) {
  portada.elegido = nombre;
  if (porElUsuario) portada.vista = nombre; // el gráfico pasa a mostrar ese medidor
  marcarCamino();
  mostrarDetalle();
  dibujarGrafico();
}

/* ---------- ficha del tablero ---------- */

function dato(rotulo, valor, unidad, nota, extra, cifrasDecimales = 1) {
  const cifra = el("span", { clase: "d-valor", texto: "—" });
  if (typeof valor === "number") contar(cifra, valor, (n) => decimales(n, cifrasDecimales));
  return el("div", { clase: `dato${valor === null || valor === undefined ? " vacio" : ""}` },
    el("dt", { texto: rotulo }),
    el("dd", {}, cifra, valor === null || valor === undefined ? [] : el("span", { clase: "d-unidad", texto: unidad }), nota ? el("small", { texto: nota }) : [], extra || []));
}

function medidorDeCarga(pct) {
  const relleno = el("span", { clase: "relleno" });
  const caja = el("span", { clase: `medidor-carga${pct > 85 ? " alto" : ""}`, role: "img", "aria-label": `${decimales(pct, 1)} % de lo instalado` }, relleno);
  requestAnimationFrame(() => requestAnimationFrame(() => { relleno.style.width = `${Math.min(100, Math.max(0, pct))}%`; }));
  return caja;
}

/* Datos del plano que valen para todo el local (no de un tablero): una franja fija bajo el unifilar. */
function mostrarDatosDelPlano() {
  const plano = portada.datos.plano;
  $("del-plano").hidden = !plano;
  if (!plano) return;
  const bancos = plano.bancos_condensadores.map((b) => `${decimales(b.potencia_kvar, 1)} kvar${b.tension_v ? ` a ${decimales(b.tension_v, 0)} V` : ""}`);
  const tcs = plano.relaciones_tc_primario_a.map((a) => `${decimales(a, 0)} A`);
  const pieza = (icono, rotulo, valor) => el("div", { clase: "pieza" }, el("span", { clase: "p-icono", "aria-hidden": "true", texto: icono }), el("span", {}, el("span", { clase: "p-rotulo", texto: rotulo }), el("span", { clase: "p-valor", texto: valor })));
  const reactiva = botonDePregunta("¿Alcanzan los condensadores?", "¿Cuánto pago de más por energía reactiva y cómo lo evito?");
  $("del-plano").replaceChildren(
    el("h4", { texto: `Del plano del local${plano.origen ? ` · ${plano.origen}` : ""}` }),
    el("div", { clase: "piezas" },
      pieza("⊣⊢", "Bancos de condensadores", bancos.length ? bancos.join(" · ") : "ninguno en el plano"),
      pieza("◎", "Transformadores de corriente (primario)", tcs.length ? tcs.join(" · ") : "no figuran"),
      plano.tableros_en_el_plano ? pieza("▦", "Tableros en el plano", `${plano.tableros_en_el_plano}, de ellos ${plano.tableros_sin_medidor} sin medidor`) : []),
    el("div", { clase: "plano-pie" }, el("p", { texto: "Valen para todo el local. Las potencias del plano son de diseño y orientativas." }), reactiva));
}

function mostrarDetalle() {
  const medidor = medidorDe(portada.elegido);
  if (!medidor) return;
  const alerta = alertaDe(medidor.nombre);
  const i = portada.mes;
  const mes = mesLargo(portada.datos.meses[i]);
  const plano = medidor.plano;
  const demanda = medidor.demanda_maxima;
  const factor = plano?.factor_de_demanda_pct;
  const origen = plano
    ? `En el plano: ${plano.tablero}${plano.cuelga_de ? ` · cuelga de ${plano.cuelga_de}` : ""}`
    : portada.datos.plano ? "Este medidor no tiene tablero con datos en el plano." : "";
  $("detalle-medidor").replaceChildren(
    el("header", { clase: "ficha-cabecera" },
      el("span", { clase: "ficha-tipo", texto: medidor.principal ? "Medidor principal" : medidor.padre ? "Tablero" : "Medidor" }),
      el("h4", { texto: medidor.nombre }),
      origen ? el("p", { clase: "ficha-origen", texto: origen }) : []),
    ...(alerta ? [el("p", { clase: `alerta ${alerta.nivel}`, texto: `⚠ ${alerta.texto}` })] : []),
    el("dl", { clase: "datos" },
      dato(`Consumo de ${mes}`, medidor.kwh[i], "kWh", medidor.dias_con_datos?.[i] ? `${medidor.dias_con_datos[i]} días con datos` : "", null, 0),
      dato("En hora punta", medidor.pct_en_punta?.[i], "%", medidor.kwh_en_punta?.[i] !== null && medidor.kwh_en_punta?.[i] !== undefined ? `${miles(medidor.kwh_en_punta[i])} kWh en ${mes}` : ""),
      dato("Demanda máxima", demanda?.kw, "kW", demanda ? `medida, el ${fechaHora(demanda.cuando)}` : ""),
      dato("Potencia instalada", plano?.potencia_instalada_kw, "kW", tieneDato(plano?.potencia_instalada_kw) ? "según el plano" : "sin dato en el plano"),
      dato("Protección", plano?.proteccion_a, "A", tieneDato(plano?.proteccion_a) ? "interruptor según el plano" : "sin dato en el plano"),
      dato("Factor de demanda", factor, "%", factor !== null && factor !== undefined ? "demanda máxima frente a lo instalado" : "sin dato en el plano", factor !== null && factor !== undefined ? medidorDeCarga(factor) : null)),
    el("div", { clase: "detalle-botones" },
      botonDePregunta("¿Cómo viene su consumo?", `¿Cómo fue el consumo de «${medidor.nombre}» mes a mes y qué cambió?`),
      botonDePregunta("¿Hay algo anormal?", `¿Detectas alguna anomalía en «${medidor.nombre}»?`),
      plano ? botonDePregunta("¿Está bien dimensionado?", `¿Qué dice el plano unifilar de «${medidor.nombre}»: cuánta carga tiene instalada y cuánto usa?`) : []),
  );
  const ficha = $("detalle-medidor");
  ficha.classList.remove("recien");
  void ficha.offsetWidth; // reinicia la animación de entrada
  ficha.classList.add("recien");
}

function mostrarFueraDelPlano() {
  const fuera = portada.datos.medidores.filter((m) => !m.en_unifilar);
  $("fuera-del-plano").hidden = !fuera.length;
  $("fuera-del-plano").replaceChildren(el("span", { texto: "Sin conexión conocida en el plano:" }), ...fuera.map((m) => {
    const boton = el("button", { type: "button", "data-medidor": m.nombre, texto: m.nombre });
    boton.addEventListener("click", () => elegirMedidor(m.nombre, true));
    return boton;
  }));
}

/* ---------- selector de mes y recorrido ---------- */

function elegirMes(indice) {
  portada.mes = indice;
  for (const boton of document.querySelectorAll("#meses [data-mes]")) boton.setAttribute("aria-pressed", String(Number(boton.getAttribute("data-mes")) === indice));
  actualizarUnifilar();
  mostrarDetalle();
  for (const columna of document.querySelectorAll("#grafico-mensual [data-columna]")) columna.classList.toggle("actual", Number(columna.getAttribute("data-columna")) === indice);
}

function detenerRecorrido() {
  clearInterval(portada.reloj);
  portada.reloj = null;
  const boton = $("meses").querySelector(".recorrer");
  if (boton) boton.textContent = "▶ Recorrer";
}

function recorrer() {
  if (portada.reloj) return detenerRecorrido();
  const total = portada.datos.meses.length;
  elegirMes(0);
  $("meses").querySelector(".recorrer").textContent = "❚❚ Pausa";
  portada.reloj = setInterval(() => {
    if (portada.mes >= total - 1) return detenerRecorrido();
    elegirMes(portada.mes + 1);
  }, PAUSA_ENTRE_MESES_MS);
}

function mostrarSelectorDeMes() {
  const botones = portada.datos.meses.map((mes, i) => {
    const boton = el("button", { type: "button", "data-mes": i, "aria-pressed": String(i === portada.mes), title: mesLargo(mes), texto: mesCorto(mes) });
    boton.addEventListener("click", () => { detenerRecorrido(); elegirMes(i); });
    return boton;
  });
  const reproducir = el("button", { type: "button", clase: "recorrer", texto: "▶ Recorrer" });
  reproducir.addEventListener("click", recorrer);
  $("meses").replaceChildren(...botones, ...(portada.datos.meses.length > 1 ? [reproducir] : []));
}

/* ---------- consumo por mes: los principales juntos, o un medidor con su hora punta ---------- */

function pasoRedondo(bruto) {
  const base = 10 ** Math.floor(Math.log10(bruto));
  return [1, 2, 2.5, 5, 10].map((f) => f * base).find((p) => p >= bruto);
}

function barra(x, y, ancho, base, clase, redondear = true) {
  const r = redondear ? Math.min(4, ancho / 2, Math.max(0, base - y)) : 0;
  return svg("path", { clase, d: `M ${x} ${base} V ${y + r} Q ${x} ${y} ${x + r} ${y} H ${x + ancho - r} Q ${x + ancho} ${y} ${x + ancho} ${y + r} V ${base} Z` });
}

const estimadoDe = (nombre) => (portada.datos.proyeccion ? portada.datos.proyeccion.medidores.find((m) => m.nombre === nombre) || null : null);
const textoDeRango = (e) => (e.minimo !== null ? ` (${miles(e.minimo)} a ${miles(e.maximo)})` : " (sin rango)");

/* Cómo se ve cada vista: series, barras de un mes, globo, pregunta, leyenda y tabla. */
function vistaPrincipales() {
  const series = portada.datos.medidores.filter((m) => m.principal).slice(0, MAX_SERIES).map((m, i) => ({ ...m, serie: i + 1, estimado: estimadoDe(m.nombre) }));
  return {
    titulo: "Consumo por mes",
    series,
    maximo: Math.max(1, ...series.flatMap((s) => [...s.kwh.map((v) => v || 0), s.estimado ? s.estimado.maximo || s.estimado.kwh : 0])),
    conEstimado: series.some((s) => s.estimado),
    barras: (grupo, x0, anchoBarra, alturaDe, base) => series.map((s, k) => {
      const x = x0 + k * (anchoBarra + 2);
      if (!grupo.estimado) return barra(x, alturaDe(s.kwh[grupo.indice]), anchoBarra, base, `crece serie-${s.serie}`);
      return s.estimado ? estimada(x, anchoBarra, s.estimado, `serie-${s.serie}`, alturaDe, base) : null;
    }),
    rotulos: (x0, anchoBarra, alturaDe) => {
      let anterior = null; // rótulos del último mes medido, separados si las barras quedan a la misma altura
      return series.map((s, k) => {
        const v = s.kwh[portada.datos.meses.length - 1];
        let y = alturaDe(v) - 5;
        if (anterior !== null && Math.abs(anterior - y) < 12) y = anterior - 12;
        anterior = y;
        return svg("text", { clase: "valor-barra", x: x0 + k * (anchoBarra + 2) + anchoBarra / 2, y, "text-anchor": "middle", texto: rotuloDeBarra(v) });
      });
    },
    globo: (grupo) => series.map((s) => {
      const valor = grupo.estimado ? (s.estimado ? `${miles(s.estimado.kwh)} kWh${textoDeRango(s.estimado)}` : "—") : `${miles(s.kwh[grupo.indice])} kWh · ${s.dias_con_datos?.[grupo.indice] ?? "—"} días`;
      return el("li", {}, el("span", { clase: `muestra serie-${s.serie}` }), el("span", { texto: `${nombreCorto(s.nombre).titulo}: ${valor}` }));
    }),
    pregunta: (grupo) => {
      if (grupo.estimado) return "¿Cuánto voy a consumir el próximo mes?";
      const anterior = portada.datos.meses[grupo.indice - 1];
      return anterior ? `Compara el consumo de ${mesLargo(grupo.mes)} con el de ${mesLargo(anterior)}: ¿por qué cambió?` : `¿Cuánto consumí en ${mesLargo(grupo.mes)}?`;
    },
    leyenda: series.map((s) => [`serie-${s.serie}`, s.nombre]),
    nota: ["Cada barra es un medidor: no se suman entre sí.", ...series.filter((s) => alertaDe(s.nombre)?.nivel === "grave").map((s) => `Ojo: «${s.nombre}» mide menos que sus tableros; su barra puede estar por debajo de lo real.`)].join(" "),
    tabla: { columnas: series.map((s) => nombreCorto(s.nombre).titulo), fila: (i) => series.map((s) => miles(s.kwh[i])), estimada: series.map((s) => miles(s.estimado?.kwh)) },
  };
}

function estimada(x, ancho, e, clase, alturaDe, base) {
  const medio = x + ancho / 2;
  return svg("g", {},
    barra(x, alturaDe(e.kwh), ancho, base, `crece ${clase} estimada`),
    e.minimo === null ? null : svg("path", { clase: "rango", d: `M ${medio} ${alturaDe(e.maximo)} V ${alturaDe(e.minimo)} M ${medio - 4} ${alturaDe(e.maximo)} h 8 M ${medio - 4} ${alturaDe(e.minimo)} h 8` }));
}

function vistaMedidor(m) {
  const estimado = estimadoDe(m.nombre);
  const titulo = nombreCorto(m.nombre).titulo;
  const hayReparto = m.kwh_en_punta.some((v) => v !== null && v !== undefined);
  return {
    titulo: `Consumo por mes · ${titulo}`,
    series: [m],
    maximo: Math.max(1, ...m.kwh.map((v) => v || 0), estimado ? estimado.maximo || estimado.kwh : 0),
    conEstimado: Boolean(estimado),
    barras: (grupo, x0, ancho, alturaDe, base) => {
      if (grupo.estimado) return estimado ? estimada(x0, ancho, estimado, "serie-1", alturaDe, base) : null;
      const total = m.kwh[grupo.indice];
      const punta = m.kwh_en_punta[grupo.indice];
      const fuera = m.kwh_fuera_de_punta[grupo.indice];
      if (!hayReparto || punta === null || fuera === null) return barra(x0, alturaDe(total), ancho, base, "crece serie-1");
      // la barra de fuera de punta y encima, separada 2 px, la de hora punta (alturas de la herramienta)
      const tope = alturaDe(fuera);
      const alto = base - alturaDe(punta);
      return svg("g", { clase: "crece" },
        barra(x0, tope, ancho, base, "serie-1", false),
        alto > 2 ? barra(x0, tope - alto, ancho, tope - 2, "serie-2") : null);
    },
    rotulos: (x0, ancho, alturaDe) => {
      const i = portada.datos.meses.length - 1;
      return [svg("text", { clase: "valor-barra", x: x0 + ancho / 2, y: alturaDe(m.kwh[i]) - 6, "text-anchor": "middle", texto: rotuloDeBarra(m.kwh[i]) })];
    },
    globo: (grupo) => {
      if (grupo.estimado) return [el("li", { texto: estimado ? `${miles(estimado.kwh)} kWh${textoDeRango(estimado)}` : "sin estimado" })];
      const i = grupo.indice;
      return [
        el("li", { texto: `Total: ${miles(m.kwh[i])} kWh · ${m.dias_con_datos?.[i] ?? "—"} días` }),
        ...(hayReparto ? [
          el("li", {}, el("span", { clase: "muestra serie-2" }), el("span", { texto: `Hora punta: ${miles(m.kwh_en_punta[i])} kWh (${decimales(m.pct_en_punta[i], 1)} %)` })),
          el("li", {}, el("span", { clase: "muestra serie-1" }), el("span", { texto: `Fuera de punta: ${miles(m.kwh_fuera_de_punta[i])} kWh` })),
        ] : []),
      ];
    },
    pregunta: (grupo) => {
      if (grupo.estimado) return `¿Cuánto va a consumir «${m.nombre}» el próximo mes?`;
      const anterior = portada.datos.meses[grupo.indice - 1];
      return anterior ? `Compara el consumo de «${m.nombre}» en ${mesLargo(grupo.mes)} con ${mesLargo(anterior)}: ¿qué cambió?` : `¿Cuánto consumió «${m.nombre}» en ${mesLargo(grupo.mes)}?`;
    },
    leyenda: hayReparto ? [["serie-1", "Fuera de punta"], ["serie-2", "Hora punta"]] : [["serie-1", m.nombre]],
    nota: alertaDe(m.nombre) ? `⚠ ${alertaDe(m.nombre).texto}` : "La barra entera es el consumo del mes; arriba, la parte en hora punta.",
    tabla: {
      columnas: hayReparto ? ["Total", "Punta", "Fuera", "Días"] : ["Total", "Días"],
      fila: (i) => (hayReparto ? [miles(m.kwh[i]), miles(m.kwh_en_punta[i]), miles(m.kwh_fuera_de_punta[i]), m.dias_con_datos?.[i] ?? "—"] : [miles(m.kwh[i]), m.dias_con_datos?.[i] ?? "—"]),
      estimada: hayReparto ? [miles(estimado?.kwh), "", "", ""] : [miles(estimado?.kwh), ""],
    },
  };
}

function dibujarGrafico() {
  const elegido = portada.vista ? medidorDe(portada.vista) : null;
  const vista = elegido ? vistaMedidor(elegido) : vistaPrincipales();
  if (!vista.series.length) return;
  const { datos } = portada;
  const grupos = datos.meses.map((mes, indice) => ({ mes, indice, estimado: false }));
  if (datos.proyeccion && vista.conEstimado) grupos.push({ mes: datos.proyeccion.mes, indice: -1, estimado: true });
  const paso = pasoRedondo(vista.maximo / 4);
  const tope = Math.ceil(vista.maximo / paso) * paso;
  const base = GRAFICO.alto - GRAFICO.abajo;
  const alturaDe = (v) => base - ((base - GRAFICO.arriba) * Math.max(0, v || 0)) / tope;
  const anchoGrupo = (GRAFICO.ancho - GRAFICO.izquierda - GRAFICO.derecha) / grupos.length;
  const cuantas = elegido ? 1 : vista.series.length;
  const anchoBarra = elegido ? Math.min(40, anchoGrupo * 0.56) : Math.min(26, (anchoGrupo * 0.78 - 2 * (cuantas - 1)) / cuantas);

  const rejilla = [];
  for (let v = 0; v <= tope; v += paso) {
    rejilla.push(svg("line", { clase: v ? "rejilla" : "eje", x1: GRAFICO.izquierda, x2: GRAFICO.ancho - GRAFICO.derecha, y1: alturaDe(v), y2: alturaDe(v) }));
    rejilla.push(svg("text", { clase: "marca-eje", x: GRAFICO.izquierda - 7, y: alturaDe(v) + 4, "text-anchor": "end", texto: enMiles(v) }));
  }

  const aviso = el("div", { clase: "globo", hidden: true });
  const columnas = grupos.map((grupo, i) => {
    const inicio = GRAFICO.izquierda + i * anchoGrupo;
    const x0 = inicio + (anchoGrupo - cuantas * anchoBarra - 2 * (cuantas - 1)) / 2;
    const zona = svg("rect", { clase: "zona", x: inicio, y: GRAFICO.arriba - 14, width: anchoGrupo, height: base - GRAFICO.arriba + 14 + GRAFICO.abajo, tabindex: "0", role: "button", "aria-label": `${mesLargo(grupo.mes)}${grupo.estimado ? " estimado" : ""}: preguntar al agente` });
    const mostrar = () => {
      aviso.replaceChildren(el("strong", { texto: grupo.estimado ? `${mesLargo(grupo.mes)} (estimado)` : mesLargo(grupo.mes) }), el("ul", {}, vista.globo(grupo)), el("em", { texto: "Pulsa para preguntar" }));
      aviso.hidden = false;
      aviso.classList.toggle("a-la-izquierda", i > grupos.length / 2);
      aviso.style.left = `${(100 * (inicio + anchoGrupo / 2)) / GRAFICO.ancho}%`;
    };
    const ocultar = () => { aviso.hidden = true; };
    zona.addEventListener("mouseenter", mostrar);
    zona.addEventListener("focus", mostrar);
    zona.addEventListener("mouseleave", ocultar);
    zona.addEventListener("blur", ocultar);
    alPulsar(zona, () => preguntar(vista.pregunta(grupo)));
    const barras = vista.barras(grupo, x0, anchoBarra, alturaDe, base);
    for (const b of [barras].flat().filter(Boolean)) b.style.animationDelay = `${i * 0.06}s`;
    const clase = ["columna", grupo.estimado ? "estimado" : "", grupo.indice === portada.mes ? "actual" : ""].filter(Boolean).join(" ");
    return svg("g", { clase, "data-columna": grupo.estimado ? null : grupo.indice }, zona, barras,
      grupo.indice === datos.meses.length - 1 ? vista.rotulos(x0, anchoBarra, alturaDe) : null,
      svg("text", { clase: "marca-eje", x: inicio + anchoGrupo / 2, y: base + 18, "text-anchor": "middle", texto: grupo.estimado ? `${mesCorto(grupo.mes)}*` : mesCorto(grupo.mes) }));
  });

  $("grafico-mensual").replaceChildren(svg("svg", { viewBox: `0 0 ${GRAFICO.ancho} ${GRAFICO.alto}`, role: "group", "aria-label": vista.titulo }, rejilla, columnas), aviso);
  const volver = el("button", { type: "button", clase: "volver", texto: "← Ver principales" });
  volver.addEventListener("click", () => { portada.vista = null; dibujarGrafico(); });
  $("titulo-consumo").replaceChildren(el("span", { clase: "t", texto: vista.titulo }), el("span", { clase: "u", texto: " kWh" }), elegido ? volver : []);
  $("leyenda").replaceChildren(...vista.leyenda.map(([clase, texto]) => el("li", {}, el("span", { clase: `muestra ${clase}` }), el("span", { texto }))),
    ...(grupos.some((g) => g.estimado) ? [el("li", {}, el("span", { clase: "muestra de-estimado" }), el("span", { texto: "* estimado" }))] : []));
  $("nota-grafico").textContent = vista.nota;
  mostrarTabla(vista.tabla, grupos.some((g) => g.estimado));
}

function mostrarTabla(tabla, conEstimado) {
  const { datos } = portada;
  const filas = datos.meses.map((mes, i) => el("tr", {}, el("th", { scope: "row", texto: mesLargo(mes) }), tabla.fila(i).map((v) => el("td", { texto: v }))));
  if (conEstimado) filas.push(el("tr", { clase: "estimado" }, el("th", { scope: "row", texto: `${mesLargo(datos.proyeccion.mes)} (estimado)` }), tabla.estimada.map((v) => el("td", { texto: v }))));
  $("tabla-mensual").replaceChildren(el("table", {},
    el("thead", {}, el("tr", {}, el("th", { scope: "col", texto: "Mes (kWh)" }), tabla.columnas.map((c) => el("th", { scope: "col", texto: c })))),
    el("tbody", {}, filas)));
}

/* ---------- abrir, ocultar y cargar ---------- */

function abrirPanorama(abierto) {
  document.body.classList.toggle("panorama-abierto", abierto);
  $("ver-panorama").setAttribute("aria-expanded", String(abierto));
  $("ver-panorama").textContent = abierto ? "Cerrar panorama" : "Panorama del local";
}

/* La conversación empieza cuando app.js muestra el cuerpo: entonces la portada se pliega y queda a un botón. */
function seguirLaConversacion() {
  const conversando = !$("cuerpo").hidden;
  document.body.classList.toggle("conversando", conversando);
  $("ver-panorama").hidden = !portada.datos;
  if (!conversando) abrirPanorama(false);
}

function mostrarPanorama(datos) {
  portada.datos = datos;
  portada.mes = datos.meses.length - 1;
  const conAlerta = Object.keys(datos.alertas).find((n) => datos.alertas[n].nivel === "grave") || Object.keys(datos.alertas)[0];
  portada.elegido = conAlerta || (datos.medidores.find((m) => m.principal) || datos.medidores[0]).nombre;
  $("hallazgos").replaceChildren(...datos.hallazgos.map(tarjetaDeHallazgo));
  mostrarSelectorDeMes();
  dibujarUnifilar();
  mostrarFueraDelPlano();
  mostrarDatosDelPlano();
  mostrarDetalle();
  dibujarGrafico();
  $("panorama-espera").hidden = true;
  $("panorama-contenido").hidden = false;
  seguirLaConversacion();
}

function quitarPanorama() {
  portada.datos = null; // otro local puede no tener panorama: el botón no debe abrir el del anterior
  $("ver-panorama").hidden = true;
  $("panorama").hidden = true;
  document.body.classList.remove("con-panorama", "panorama-abierto");
}

async function cargarPanorama() {
  try {
    for (let intento = 0; intento < INTENTOS_DE_PORTADA; intento += 1) {
      const datos = await api("/api/panorama");
      if (datos.estado !== "listo" && datos.estado !== "calculando") break;
      $("panorama").hidden = false;
      document.body.classList.add("con-panorama");
      if (datos.estado === "listo") return mostrarPanorama(datos);
      await esperar(1500);
    }
    quitarPanorama();
  } catch (error) {
    console.warn("La portada no se pudo mostrar; la conversación sigue disponible.", error);
    quitarPanorama();
  }
}

$("ver-panorama").addEventListener("click", () => {
  const abrir = !document.body.classList.contains("panorama-abierto");
  abrirPanorama(abrir);
  if (abrir) $("panorama").scrollIntoView({ behavior: "smooth", block: "start" });
});
$("cerrar-panorama").addEventListener("click", () => {
  abrirPanorama(false);
  $("cuerpo").scrollIntoView({ behavior: "smooth", block: "start" });
});
new MutationObserver(seguirLaConversacion).observe($("cuerpo"), { attributes: true, attributeFilter: ["hidden"] });
cargarPanorama();
document.addEventListener("keydown", (evento) => {
  if (evento.key === "Escape" && document.body.classList.contains("panorama-abierto")) {
    abrirPanorama(false);
    $("ver-panorama").focus();
  }
});
