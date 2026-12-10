const PRODUCTOS = [
  { id: 1, cat: "Abarrotes", nombre: "Café molido 500g", precio: 98.0 },
  { id: 2, cat: "Lácteos", nombre: "Leche entera 1L", precio: 27.5 },
  { id: 3, cat: "Panadería", nombre: "Pan de caja grande", precio: 46.0 },
  { id: 4, cat: "Bebidas", nombre: "Agua mineral 600ml", precio: 16.0 },
  { id: 5, cat: "Abarrotes", nombre: "Arroz extra 1kg", precio: 31.0 },
  { id: 6, cat: "Abarrotes", nombre: "Aceite vegetal 900ml", precio: 44.5 },
  { id: 7, cat: "Limpieza", nombre: "Detergente líquido 1L", precio: 52.0 },
  { id: 8, cat: " Mostrador", nombre: "Recarga telefónica", precio: 50.0 },
];

let cuenta = [];
let ventas = [];
let folioVenta = 101;
let estadoGlobal = {
  incidencias: [],
  nodos: [],
  umbrales: null,
  sesion: null,
};
let umbralesCargadosEnFormulario = false;

function dinero(v) {
  return "$" + Number(v || 0).toFixed(2);
}

function horaCorta(iso) {
  if (!iso) return "--";
  const s = String(iso);
  return s.length >= 19 ? s.slice(11, 19) : s;
}

function escHtml(t) {
  return String(t ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function irVista(id) {
  document.querySelectorAll(".vista").forEach((s) => s.classList.remove("active"));
  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.remove("active"));
  const sec = document.getElementById(id);
  if (sec) sec.classList.add("active");
  const btn = document.querySelector(`.nav-btn[data-tab="${id}"]`);
  if (btn) btn.classList.add("active");
}

/* ==================== PUNTO DE VENTA ==================== */
function renderCatalogo() {
  const filtro = (document.getElementById("buscar-prod").value || "").toLowerCase().trim();
  const cont = document.getElementById("grid-productos");
  const lista = PRODUCTOS.filter(
    (p) => !filtro || p.nombre.toLowerCase().includes(filtro) || p.cat.toLowerCase().includes(filtro)
  );
  cont.innerHTML = lista
    .map(
      (p) => `
      <button type="button" class="prod-btn" onclick="agregarProducto(${p.id})">
        <span class="prod-cat">${escHtml(p.cat)}</span>
        <span class="prod-nom">${escHtml(p.nombre)}</span>
        <span class="prod-precio">${dinero(p.precio)}</span>
      </button>`
    )
    .join("");
}

function agregarProducto(id) {
  const prod = PRODUCTOS.find((p) => p.id === id);
  if (!prod) return;
  const item = cuenta.find((i) => i.id === id);
  if (item) item.cant += 1;
  else cuenta.push({ ...prod, cant: 1 });
  renderCuenta();
}

function cambiarCant(id, delta) {
  const item = cuenta.find((i) => i.id === id);
  if (!item) return;
  item.cant += delta;
  if (item.cant <= 0) cuenta = cuenta.filter((i) => i.id !== id);
  renderCuenta();
}

function limpiarCuenta() {
  cuenta = [];
  renderCuenta();
}

function actualizarCaja() {
  document.getElementById("aviso-caja").textContent = "";
}

function renderCuenta() {
  const cont = document.getElementById("lista-cuenta");
  if (!cuenta.length) {
    cont.innerHTML = `<div class="vacio">Sin artículos.</div>`;
  } else {
    cont.innerHTML = cuenta
      .map(
        (i) => `
        <div class="cuenta-fila">
          <div><strong>${escHtml(i.nombre)}</strong> <span class="texto-sec">x${i.cant}</span></div>
          <div class="cuenta-ctrl">
            <span class="num">${dinero(i.precio * i.cant)}</span>
            <button type="button" class="qty-btn" onclick="cambiarCant(${i.id}, -1)">-</button>
            <button type="button" class="qty-btn" onclick="cambiarCant(${i.id}, 1)">+</button>
          </div>
        </div>`
      )
      .join("");
  }
  const total = cuenta.reduce((acc, i) => acc + i.precio * i.cant, 0);
  const sub = total / 1.16;
  const iva = total - sub;
  document.getElementById("tot-sub").textContent = dinero(sub);
  document.getElementById("tot-iva").textContent = dinero(iva);
  document.getElementById("tot-final").textContent = dinero(total);
}

function cobrarCuenta() {
  if (!cuenta.length) return;
  const total = cuenta.reduce((acc, i) => acc + i.precio * i.cant, 0);
  const articulos = cuenta.map((i) => `${i.cant}x ${i.nombre}`).join(", ");
  const caja = document.getElementById("sel-caja").value;
  const hora = new Date().toLocaleTimeString("es-MX", { hour12: false });
  ventas.unshift({ folio: folioVenta++, hora, caja, articulos, total });
  cuenta = [];
  renderCuenta();
  renderVentas();
  document.getElementById("aviso-caja").textContent = `Venta cobrada (${dinero(total)})`;
}

function renderVentas() {
  document.getElementById("kpi-tickets").textContent = String(ventas.length);
  const suma = ventas.reduce((a, v) => a + v.total, 0);
  document.getElementById("kpi-corte").textContent = dinero(suma);
  const tb = document.getElementById("tbody-ventas");
  if (!ventas.length) {
    tb.innerHTML = `<tr><td colspan="5" class="vacio">Sin ventas registradas.</td></tr>`;
    return;
  }
  tb.innerHTML = ventas
    .slice(0, 8)
    .map(
      (v) => `
      <tr>
        <td class="num">#${v.folio}</td>
        <td class="num">${escHtml(v.hora)}</td>
        <td>${escHtml(v.caja)}</td>
        <td>${escHtml(v.articulos)}</td>
        <td class="num-col">${dinero(v.total)}</td>
      </tr>`
    )
    .join("");
}

async function enviarFallaCaja() {
  const input = document.getElementById("txt-falla-caja");
  const txt = input.value.trim();
  if (!txt) return;
  const caja = document.getElementById("sel-caja").value;
  const r = await fetch("/api/incidencias", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tipo: "incidente", descripcion: `${caja}: ${txt}`, origen: caja.toLowerCase().replace(/\s+/g, "-") }),
  });
  if (r.ok) {
    input.value = "";
    document.getElementById("aviso-caja").textContent = "Reporte enviado a bitácora y Telegram.";
    cargarEstado();
  }
}

/* ==================== ESTADO GENERAL, NODOS Y UMBRALES ==================== */
function claseBarra(valor, niveles) {
  if (!niveles) return "";
  if (valor >= niveles.nivel_3) return "n3";
  if (valor >= niveles.nivel_2) return "n2";
  if (valor >= niveles.nivel_1) return "n1";
  return "";
}

function tagNivel(nivel) {
  if (nivel === "nivel_3") return `<span class="tag tag-err">NIVEL 3 CRÍTICO</span>`;
  if (nivel === "nivel_2") return `<span class="tag tag-warn">NIVEL 2 ALERTA</span>`;
  if (nivel === "nivel_1") return `<span class="tag tag-warn">NIVEL 1 PREV.</span>`;
  return `<span class="tag tag-ok">NORMAL</span>`;
}

function renderNodos() {
  const cont = document.getElementById("contenedor-nodos");
  const nodos = estadoGlobal.nodos || [];
  const u = estadoGlobal.umbrales || {};
  document.getElementById("badge-nodos").textContent = String(nodos.length);
  const enLinea = nodos.filter((n) => n.en_linea).length;
  document.getElementById("resumen-nodos").textContent = `${enLinea} en línea / ${nodos.length} registrados`;

  if (!nodos.length) {
    cont.innerHTML = `<div class="vacio">Aún no hay equipos vinculados. Ejecuta agente_puertos.py o cliente_admin.py desde otra PC del router.</div>`;
    return;
  }

  cont.innerHTML = nodos
    .map((n) => {
      const estConexion = n.estado_admin === "mantenimiento"
        ? `<span class="tag tag-neutral">MANTENIMIENTO</span>`
        : n.en_linea
        ? `<span class="tag tag-ok">EN LÍNEA</span>`
        : `<span class="tag tag-err">SIN SEÑAL (${n.segundos_sin_reporte}s)</span>`;
      const btnMant = n.estado_admin === "mantenimiento"
        ? `<button type="button" class="btn btn-sm" onclick="accionNodo('${escHtml(n.nodo_id)}', {estado_admin:'activo'})">Reactivar</button>`
        : `<button type="button" class="btn btn-sm" onclick="accionNodo('${escHtml(n.nodo_id)}', {estado_admin:'mantenimiento'})">Mantenimiento</button>`;
      const btnBorrar = n.nodo_id !== "servidor-central"
        ? `<button type="button" class="btn btn-sm" onclick="borrarNodo('${escHtml(n.nodo_id)}')">Quitar</button>`
        : "";
      const tieneTelemetria = n.rol === "servidor" || n.rol === "monitoreo" || n.rol === "agente" || n.cpu_porcentaje > 0 || n.ram_porcentaje > 0;
      const rolActual = (estadoGlobal.sesion && estadoGlobal.sesion.rol) || "admin_central";
      const puedeAdminNodos = rolActual === "admin_central" || rolActual === "soporte";
      const puedeBorrarNodo = rolActual === "admin_central" && n.nodo_id !== "servidor-central";

      const bloqueRecursos = tieneTelemetria
        ? `<div class="barras-nodo">
            <div class="barra-item">
              <span>CPU</span>
              <div class="track"><div class="fill ${claseBarra(n.cpu_porcentaje, u.cpu)}" style="width:${Math.min(100, n.cpu_porcentaje)}%"></div></div>
              <span class="num">${Number(n.cpu_porcentaje).toFixed(1)}%</span>
            </div>
            <div class="barra-item">
              <span>RAM</span>
              <div class="track"><div class="fill ${claseBarra(n.ram_porcentaje, u.ram)}" style="width:${Math.min(100, n.ram_porcentaje)}%"></div></div>
              <span class="num">${Number(n.ram_porcentaje).toFixed(1)}%</span>
            </div>
          </div>`
        : `<div class="nodo-meta">Usuario asociado: <strong>${escHtml(n.usuario || "N/D")}</strong> (${escHtml(n.rol)})</div>`;

      const exp = (n.puertos_expuestos || []).length
        ? `Puertos expuestos: ${n.puertos_expuestos.join(", ")}`
        : tieneTelemetria
        ? "Puertos vigilados OK"
        : (n.diagnostico || "Conectado por HTTPS/TLS");

      const botonesAgente = tieneTelemetria
        ? `<button type="button" class="btn btn-sm" onclick="accionNodo('${escHtml(n.nodo_id)}', {accion:'escanear_ahora'})">Escanear</button>
           ${puedeAdminNodos ? `<button type="button" class="btn btn-sm btn-warn" onclick="accionNodo('${escHtml(n.nodo_id)}', {accion:'mitigar'})">Mitigar</button>${btnMant}` : ""}`
        : "";
      const btnRenombrar = puedeAdminNodos
        ? `<button type="button" class="btn btn-sm" onclick='renombrarNodo(${JSON.stringify(n.nodo_id)}, ${JSON.stringify(n.nombre)})'>Nombre MAC</button>`
        : "";
      const btnQuitar = puedeBorrarNodo
        ? `<button type="button" class="btn btn-sm" onclick="borrarNodo('${escHtml(n.nodo_id)}')">Quitar</button>`
        : "";
      const textoMac = n.mac ? `MAC ${n.mac}` : "MAC local";
      const textoUsr = n.usuario ? ` · ${n.usuario}` : "";

      return `
      <div class="nodo-card ${escHtml(n.nivel_alerta || "normal")}">
        <div class="nodo-top">
          <div>
            <div class="nodo-nom">${escHtml(n.nombre)}</div>
            <div class="nodo-ip">${escHtml(n.ip)} · ${escHtml(textoMac)}</div>
            <div class="nodo-ip">Rol: ${escHtml(n.rol)}${escHtml(textoUsr)}</div>
          </div>
          <div>${estConexion} ${tieneTelemetria ? tagNivel(n.nivel_alerta) : ""}</div>
        </div>

        ${bloqueRecursos}

        <div class="nodo-meta" title="${escHtml(n.diagnostico || exp)}">${escHtml(exp)}${tieneTelemetria && n.diagnostico ? " · " + escHtml(n.diagnostico) : ""}</div>

        <div class="nodo-acciones">
          ${botonesAgente}
          ${btnRenombrar}
          ${btnQuitar}
        </div>
      </div>`;
    })
    .join("");
}

function toggleAltaNodo() {
  document.getElementById("form-nodo-manual").classList.toggle("oculto");
}

async function registrarNodoManual(ev) {
  ev.preventDefault();
  const payload = {
    nodo_id: document.getElementById("nod-id").value.trim(),
    nombre: document.getElementById("nod-nombre").value.trim(),
    rol: document.getElementById("nod-rol").value,
    ip: document.getElementById("nod-ip").value.trim(),
  };
  const r = await fetch("/api/nodos/latido", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (r.ok) {
    ev.target.reset();
    document.getElementById("form-nodo-manual").classList.add("oculto");
    cargarEstado();
  }
}

async function accionNodo(nodoId, datos) {
  const r = await fetch(`/api/nodos/${encodeURIComponent(nodoId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(datos),
  });
  if (r.ok) {
    mostrarSalida(`Orden aplicada en ${nodoId}.`);
    cargarEstado();
  }
}

async function renombrarNodo(nodoId, nombreActual) {
  const nuevo = prompt("Nombre asociado permanentemente a esta direccion MAC:", nombreActual || "");
  if (!nuevo || !nuevo.trim()) return;
  await accionNodo(nodoId, { nombre: nuevo.trim() });
}

async function borrarNodo(nodoId) {
  const r = await fetch(`/api/nodos/${encodeURIComponent(nodoId)}`, { method: "DELETE" });
  if (r.status === 204) cargarEstado();
}

function poblarFormularioUmbrales(u, forzar = false) {
  if (!u || !u.cpu || (!forzar && umbralesCargadosEnFormulario)) return;
  document.getElementById("u-cpu-1").value = u.cpu.nivel_1;
  document.getElementById("u-cpu-2").value = u.cpu.nivel_2;
  document.getElementById("u-cpu-3").value = u.cpu.nivel_3;
  document.getElementById("u-ram-1").value = u.ram.nivel_1;
  document.getElementById("u-ram-2").value = u.ram.nivel_2;
  document.getElementById("u-ram-3").value = u.ram.nivel_3;
  document.getElementById("u-dis-1").value = u.disco.nivel_1;
  document.getElementById("u-dis-2").value = u.disco.nivel_2;
  document.getElementById("u-dis-3").value = u.disco.nivel_3;
  document.getElementById("u-intervalo").value = u.intervalo_segundos;
  document.getElementById("u-abiertas").value = u.umbral_abiertas;
  document.getElementById("u-meta").textContent = u.actualizado_por
    ? `Modificado por: ${u.actualizado_por} (${horaCorta(u.actualizado_en)})`
    : "";
  umbralesCargadosEnFormulario = true;
}

async function guardarUmbrales(ev) {
  ev.preventDefault();
  const payload = {
    cpu: {
      nivel_1: Number(document.getElementById("u-cpu-1").value),
      nivel_2: Number(document.getElementById("u-cpu-2").value),
      nivel_3: Number(document.getElementById("u-cpu-3").value),
    },
    ram: {
      nivel_1: Number(document.getElementById("u-ram-1").value),
      nivel_2: Number(document.getElementById("u-ram-2").value),
      nivel_3: Number(document.getElementById("u-ram-3").value),
    },
    disco: {
      nivel_1: Number(document.getElementById("u-dis-1").value),
      nivel_2: Number(document.getElementById("u-dis-2").value),
      nivel_3: Number(document.getElementById("u-dis-3").value),
    },
    intervalo_segundos: Number(document.getElementById("u-intervalo").value),
    umbral_abiertas: Number(document.getElementById("u-abiertas").value),
  };
  const msg = document.getElementById("msg-umbrales");
  const r = await fetch("/api/umbrales", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const datos = await r.json();
  if (r.ok) {
    msg.textContent = "Guardado";
    umbralesCargadosEnFormulario = false;
    poblarFormularioUmbrales(datos, true);
    cargarEstado();
  } else {
    msg.textContent = datos.error || "Error";
  }
}

/* ==================== PRUEBAS Y GESTION DE INCIDENCIAS ==================== */
function mostrarSalida(txt) {
  document.getElementById("salida-prueba").textContent = txt;
}

async function simularNivel(n) {
  if (n === 1) {
    await fetch("/api/incidencias", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        tipo: "alerta",
        descripcion: "Aviso preventivo CPU 62.0% y RAM 66.0% [Nivel 1]",
        origen: "prueba-n1",
      }),
    });
    mostrarSalida("Nivel 1 registrado (62% CPU / 66% RAM, sin alerta de emergencia).");
    cargarEstado();
  }
}

async function simularRecurso(rec, pct) {
  const r = await fetch("/api/incidencias", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      tipo: "alerta_nivel2",
      descripcion: `Alerta prioritaria de ${rec.toUpperCase()} [Nivel 2]: ${pct.toFixed(1)}% (umbral 80% alcanzado)`,
      origen: "prueba-80pct",
    }),
  });
  const c = await r.json();
  mostrarSalida(`Nivel 2 registrado (#${c.id || "?"}) al ${pct}% y enviado a Telegram.`);
  cargarEstado();
}

async function simularEmergencia98() {
  const r = await fetch("/api/incidencias", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      tipo: "incidente",
      descripcion: "EMERGENCIA CRITICA CPU/RAM [Nivel 3]: 98.5% (>= 98%) — requiere mitigacion inmediata",
      origen: "prueba-n3",
    }),
  });
  const c = await r.json();
  mostrarSalida(`Emergencia Nivel 3 (#${c.id || "?"}) notificada. Puedes pulsar Mitigar.`);
  cargarEstado();
}

async function mitigarGlobal(incId = null) {
  const r = await fetch("/api/mitigar", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(incId ? { incidencia_id: incId } : {}),
  });
  const d = await r.json();
  if (r.ok) {
    mostrarSalida(d.detalle || "Mitigación ejecutada.");
    cargarEstado();
  }
}

async function probarPuerto() {
  mostrarSalida("Escaneando socket TCP no autorizado...");
  const r = await fetch("/api/evidencia/puerto", { method: "POST" });
  const d = await r.json();
  mostrarSalida(d.exito ? `Puerto expuesto detectado (${d.puertos.join(", ")}) -> HTTP 201` : "Sin puerto detectado");
  cargarEstado();
}

async function probarSinTls() {
  const r = await fetch("/api/evidencia/sin-tls", { method: "POST" });
  const d = await r.json();
  mostrarSalida(d.mensaje || "Prueba sin TLS ejecutada.");
  cargarEstado();
}

async function probarConcurrencia() {
  const r = await fetch("/api/evidencia/concurrencia", { method: "POST" });
  const d = await r.json();
  mostrarSalida(`3 hilos simultáneos: [${(d.codigos || []).join(", ")}] en ${d.duracion_ms} ms`);
  cargarEstado();
}

async function probarTolerancia() {
  const r = await fetch("/api/evidencia/tolerancia", { method: "POST" });
  const d = await r.json();
  mostrarSalida(`Socket truncado cerrado -> /salud respondió HTTP ${d.salud_posterior}`);
  cargarEstado();
}

async function crearIncidenciaManual(ev) {
  ev.preventDefault();
  const tipo = document.getElementById("alta-tipo").value;
  const descripcion = document.getElementById("alta-desc").value.trim();
  const putId = document.getElementById("alta-put-id").value.trim();
  if (!descripcion) return;

  const url = putId ? `/api/incidencias/${putId}` : "/api/incidencias";
  const metodo = putId ? "PUT" : "POST";
  const r = await fetch(url, {
    method: metodo,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tipo, descripcion, origen: "consola-web" }),
  });
  if (r.ok) {
    document.getElementById("alta-desc").value = "";
    document.getElementById("alta-put-id").value = "";
    mostrarSalida(putId ? `Incidencia #${putId} reemplazada (PUT).` : "Incidencia creada (POST).");
    cargarEstado();
  }
}

async function cambiarEstadoInc(id, estado) {
  await fetch(`/api/incidencias/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ estado }),
  });
  cargarEstado();
}

function cargarParaPut(id, tipo, desc) {
  document.getElementById("alta-put-id").value = id;
  document.getElementById("alta-tipo").value = tipo;
  document.getElementById("alta-desc").value = desc;
  document.getElementById("alta-desc").focus();
}

async function eliminarInc(id) {
  await fetch(`/api/incidencias/${id}`, { method: "DELETE" });
  cargarEstado();
}

function tagTipo(tipo) {
  if (tipo === "incidente") return `<span class="tag tag-err">incidente</span>`;
  if (tipo === "alerta_nivel2" || tipo === "vulnerabilidad") return `<span class="tag tag-warn">${escHtml(tipo)}</span>`;
  return `<span class="tag tag-neutral">${escHtml(tipo)}</span>`;
}

function renderIncidencias() {
  const fEst = document.getElementById("filtro-estado").value;
  const fTip = document.getElementById("filtro-tipo").value;
  const lista = (estadoGlobal.incidencias || [])
    .filter((i) => (!fEst || i.estado === fEst) && (!fTip || i.tipo === fTip))
    .slice()
    .reverse();

  const abiertas = (estadoGlobal.incidencias || []).filter((i) => i.estado === "abierta").length;
  document.getElementById("badge-abiertas").textContent = String(abiertas);

  const tb = document.getElementById("tbody-incidencias");
  if (!lista.length) {
    tb.innerHTML = `<tr><td colspan="7" class="vacio">Sin registros para el filtro actual.</td></tr>`;
    return;
  }

  const rolActual = (estadoGlobal.sesion && estadoGlobal.sesion.rol) || "admin_central";
  const puedeGestionarCrud = rolActual === "admin_central" || rolActual === "soporte";

  tb.innerHTML = lista
    .map((i) => {
      const sel = ["abierta", "en_proceso", "resuelta"]
        .map((e) => `<option value="${e}" ${i.estado === e ? "selected" : ""}>${e}</option>`)
        .join("");
      const controlEstado = puedeGestionarCrud
        ? `<select class="input-sm" onchange="cambiarEstadoInc(${i.id}, this.value)">${sel}</select>`
        : `<span class="tag tag-neutral">${escHtml(i.estado)}</span>`;
      const btnMit = puedeGestionarCrud && i.estado === "abierta" && (i.tipo === "incidente" || i.tipo === "alerta_nivel2")
        ? `<button type="button" class="btn btn-sm btn-warn" onclick="mitigarGlobal(${i.id})">Mitigar</button>`
        : "";
      const accionesCrud = puedeGestionarCrud
        ? `${btnMit}
           <button type="button" class="btn btn-sm" onclick='cargarParaPut(${i.id}, ${JSON.stringify(i.tipo)}, ${JSON.stringify(i.descripcion)})'>PUT</button>
           <button type="button" class="btn btn-sm btn-danger" onclick="eliminarInc(${i.id})">Borrar</button>`
        : `<span class="texto-sec">Solo lectura</span>`;
      return `
      <tr>
        <td class="num">#${i.id}</td>
        <td class="num">${escHtml(horaCorta(i.hora))}</td>
        <td><code>${escHtml(i.origen || "lan")}</code></td>
        <td>${tagTipo(i.tipo)}</td>
        <td>${escHtml(i.descripcion)}</td>
        <td>${controlEstado}</td>
        <td class="inline-actions">${accionesCrud}</td>
      </tr>`;
    })
    .join("");
}

function renderAlertasYLogs(alertas, contadores, logs) {
  document.getElementById("lbl-total-alertas").textContent = `${alertas.length} envíos`;
  const tbA = document.getElementById("tbody-alertas");
  if (!alertas.length) {
    tbA.innerHTML = `<tr><td colspan="5" class="vacio">Sin alertas.</td></tr>`;
  } else {
    tbA.innerHTML = alertas
      .slice(-12)
      .reverse()
      .map(
        (a) => `
        <tr>
          <td class="num">#${a.id_alerta}</td>
          <td class="num">${escHtml(horaCorta(a.hora))}</td>
          <td class="num">#${a.incidencia_id ?? "-"}</td>
          <td>${escHtml(a.motivo || "")}</td>
          <td><span class="tag ${a.estado_envio === "ENVIADO" ? "tag-ok" : "tag-warn"}">${escHtml(a.estado_envio)}</span></td>
        </tr>`
      )
      .join("");
  }

  const fam = (contadores && contadores.por_familia) || {};
  document.getElementById("lbl-contadores").textContent = `${contadores.total || 0} total (2xx:${fam["2xx"] || 0} · 4xx:${fam["4xx"] || 0})`;
  const tbL = document.getElementById("tbody-logs");
  if (!logs.length) {
    tbL.innerHTML = `<tr><td colspan="5" class="vacio">Sin registros.</td></tr>`;
  } else {
    tbL.innerHTML = logs
      .slice(-12)
      .reverse()
      .map((l) => {
        const ev = l.tipo === "HTTP" ? `${l.metodo} ${l.codigo}` : l.tipo;
        const det = l.tipo === "HTTP" ? l.ruta : l.detalle;
        return `
        <tr>
          <td class="num">#${l.id_log}</td>
          <td class="num">${escHtml(horaCorta(l.hora))}</td>
          <td><code>${escHtml(ev)}</code></td>
          <td>${escHtml(det || "")}</td>
          <td><code>${escHtml(l.cliente || "-")}</code></td>
        </tr>`;
      })
      .join("");
  }
}

function aplicarPermisosVista(sesion) {
  const badge = document.getElementById("badge-usuario");
  const btnCaja = document.querySelector('.nav-btn[data-tab="vista-caja"]');
  const btnRed = document.querySelector('.nav-btn[data-tab="vista-red"]');
  const btnBit = document.querySelector('.nav-btn[data-tab="vista-bitacora"]');

  if (!sesion) {
    badge.classList.add("oculto");
    return;
  }
  badge.textContent = `${sesion.nombre} · ${sesion.rol}`;
  badge.classList.remove("oculto");

  const rol = sesion.rol;
  const verCaja = rol === "admin_central" || rol === "cajero";
  const verTecnico = rol === "admin_central" || rol === "monitoreo" || rol === "soporte";
  const editarUmbrales = rol === "admin_central";

  btnCaja.classList.toggle("oculto", !verCaja);
  btnRed.classList.toggle("oculto", !verTecnico);
  btnBit.classList.toggle("oculto", !verTecnico);

  // Bloquear edicion de umbrales si no es admin_central (Eddi)
  document.querySelectorAll("#vista-bitacora .num-input, #vista-bitacora .num-input-sm").forEach((el) => {
    el.disabled = !editarUmbrales;
  });
  const btnGuardarUmb = document.querySelector('form[onsubmit="guardarUmbrales(event)"] button[type="submit"]');
  if (btnGuardarUmb) btnGuardarUmb.classList.toggle("oculto", !editarUmbrales);

  const activa = document.querySelector(".vista.active");
  if (rol === "cajero" && activa && activa.id !== "vista-caja") {
    irVista("vista-caja");
  } else if (!verCaja && activa && activa.id === "vista-caja") {
    irVista("vista-red");
  }
}

async function mostrarLogin(requerido) {
  const login = document.getElementById("pantalla-login");
  const main = document.querySelector("main.shell");
  const salir = document.getElementById("btn-salir");
  const nav = document.querySelector(".nav-tabs");
  if (requerido) {
    login.classList.remove("oculto");
    main.classList.add("oculto");
    salir.classList.add("oculto");
    if (nav) nav.classList.add("oculto");
    document.getElementById("badge-usuario").classList.add("oculto");
    try {
      const s = await fetch("/api/sesion").then((x) => x.json());
      const macTxt = s.mac_cliente ? `MAC ${s.mac_cliente}` : "MAC local";
      document.getElementById("info-hw-cliente").textContent = `Equipo detectado: ${s.ip_cliente || "?"} · ${macTxt}`;
    } catch (_e) {}
    document.getElementById("inp-clave-web").focus();
  } else {
    login.classList.add("oculto");
    main.classList.remove("oculto");
    if (nav) nav.classList.remove("oculto");
  }
}

async function iniciarSesion(ev) {
  ev.preventDefault();
  const usuario = document.getElementById("inp-usuario-web").value;
  const clave = document.getElementById("inp-clave-web").value;
  const nombre_dispositivo = document.getElementById("inp-alias-web").value.trim();
  const r = await fetch("/api/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ usuario, clave, nombre_dispositivo }),
  });
  if (r.ok) {
    document.getElementById("inp-clave-web").value = "";
    document.getElementById("msg-login").textContent = "";
    document.getElementById("btn-salir").classList.remove("oculto");
    umbralesCargadosEnFormulario = false;
    await mostrarLogin(false);
    cargarEstado();
  } else {
    document.getElementById("msg-login").textContent = "Usuario o contraseña incorrectos.";
  }
}

async function cerrarSesion() {
  await fetch("/api/logout", { method: "POST" });
  estadoGlobal.sesion = null;
  mostrarLogin(true);
}

async function cargarEstado() {
  try {
    const r = await fetch("/api/estado");
    if (r.status === 401) {
      mostrarLogin(true);
      return;
    }
    await mostrarLogin(false);
    const ses = await fetch("/api/sesion").then((x) => x.json()).catch(() => ({}));
    if (ses.requiere_clave) document.getElementById("btn-salir").classList.remove("oculto");
    const d = await r.json();
    estadoGlobal.sesion = d.sesion || ses.sesion || null;
    aplicarPermisosVista(estadoGlobal.sesion);
    const ind = document.getElementById("indicador-red");
    const ipLan = d.ip_lan || "127.0.0.1";
    const puertoSrv = (d.salud && d.salud.puerto) || 8443;
    const urlLan = `https://${ipLan}:${puertoSrv}`;

    document.getElementById("lbl-servidor").textContent = `${ipLan}:${puertoSrv}`;
    document.getElementById("cmd-url-lan").textContent = urlLan;
    document.getElementById("cmd-rodrigo").textContent = `python3 agente_puertos.py --url ${urlLan} --nodo laptop-rodrigo`;
    document.getElementById("cmd-fernanda").textContent = `python3 cliente_admin.py --url ${urlLan} --nodo laptop-fernanda`;

    if (!d.conectado) {
      ind.className = "status-dot offline";
      ind.textContent = "Desconectado";
      document.getElementById("kpi-tls").textContent = "Inactivo";
      return;
    }

    ind.className = "status-dot online";
    ind.textContent = "Conectado";
    document.getElementById("kpi-tls").textContent = d.salud.version_tls || "TLS";

    estadoGlobal.incidencias = d.incidencias || [];
    estadoGlobal.nodos = d.nodos || [];
    estadoGlobal.umbrales = d.umbrales || null;

    if (d.umbrales && d.umbrales.actualizado_en) {
      document.getElementById("u-meta").textContent = `Por: ${d.umbrales.actualizado_por || "sistema"} (${horaCorta(d.umbrales.actualizado_en)})`;
    }
    poblarFormularioUmbrales(d.umbrales, false);
    renderNodos();
    renderIncidencias();
    renderAlertasYLogs(d.alertas || [], d.contadores || {}, d.logs || []);
  } catch (_e) {
    const ind = document.getElementById("indicador-red");
    ind.className = "status-dot offline";
    ind.textContent = "Sin red";
  }
}

document.addEventListener("DOMContentLoaded", () => {
  renderCatalogo();
  renderCuenta();
  renderVentas();
  cargarEstado();
  setInterval(cargarEstado, 5000);
});
