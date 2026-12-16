const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];

const fmtB = (n) => {
  if (n == null) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return (v >= 100 ? v.toFixed(0) : v.toFixed(1)) + " " + u[i];
};
const pct = (n) => (n == null ? 0 : Math.round(n * 10) / 10);
const cls = (p) => (p >= 90 ? "bad" : p >= 70 ? "warn" : "");
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

function dur(s) {
  if (s == null) return "—";
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return (d ? d + "d " : "") + h + "h " + m + "m";
}

function spark(vals, max = 100, w = 240, h = 42) {
  if (!vals.length) return "";
  const step = w / Math.max(1, vals.length - 1);
  const y = (v) => (h - Math.min(h, Math.max(0, (v / max) * h))).toFixed(1);
  const pts = vals.map((v, i) => `${(i * step).toFixed(1)},${y(v)}`).join(" ");
  return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
    ${[0.25, 0.5, 0.75].map((p) => `<line x1="0" y1="${(h * p).toFixed(1)}" x2="${w}" y2="${(h * p).toFixed(1)}" stroke="rgba(255,255,255,.05)" stroke-width="1" vector-effect="non-scaling-stroke"/>`).join("")}
    <polygon class="sfill" points="0,${h} ${pts} ${w},${h}"/>
    <polyline class="sline" points="${pts}" fill="none" stroke-width="1.25"
      vector-effect="non-scaling-stroke" stroke-linejoin="round" stroke-linecap="round"/>
    <line x1="0" y1="${h - .5}" x2="${w}" y2="${h - .5}"
      stroke="rgba(255,255,255,.12)" stroke-width="1" vector-effect="non-scaling-stroke"/></svg>`;
}

/* ---------------- tabs ---------------- */
$$(".tabs button").forEach((b) => (b.onclick = () => {
  if (location.hash.startsWith("#/")) location.hash = "#"; // step off a detail page first
  $$(".tabs button").forEach((x) => x.classList.toggle("active", x === b));
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + b.dataset.tab));
  if (b.dataset.tab === "term") initTerm();
  if (b.dataset.tab === "services") { loadServices(); startSvcRefresh(); } else stopSvcRefresh();
}));

/* ---------------- home ---------------- */
const cpuHist = [], memHist = [], pwrHist = [], gpuHist = [], netHist = [];
let last = null;          // most recent /api/stats payload, kept for the detail pages
let detailKey = null;     // which detail page is open, null on the tabbed views
let failStreak = 0, offline = false;

const push = (arr, v, max = 90) => {
  if (v == null) return;
  arr.push(v);
  if (arr.length > max) arr.shift();
};

function track(s) {
  push(cpuHist, s.cpu.percent);
  push(memHist, s.mem.percent);
  push(pwrHist, (s.power || {}).combined_w);
  push(gpuHist, (s.gpu || {}).util);
  push(netHist, Object.values(s.net).reduce((a, v) => a + (v.rx_s || 0) + (v.tx_s || 0), 0));
}


function renderHome(s) {
  const m = s.mem;
  const cores = s.cpu.cores.map((c) => `<div class="core" title="${c}%"><i style="height:${Math.max(2, c)}%"></i></div>`).join("");
  const disks = s.disks.map((d) => `
    <div style="margin-top:10px">
      <div class="row"><span>${esc(d.mount)}</span><span class="kv">${fmtB(d.used)} / ${fmtB(d.total)}</span></div>
      <div class="bar ${cls(d.percent)}"><i style="width:${d.percent}%"></i></div>
    </div>`).join("");
  const temps = s.sensors && Object.keys(s.sensors).length
    ? Object.entries(s.sensors).map(([k, v]) => {
        const n = typeof v === "number";
        const t = n ? Math.max(1, Math.min(100, v)) : 0;
        const c = v >= 80 ? "bad" : v >= 65 ? "warn" : "";
        return `<div class="srow"><span>${esc(k)}</span><span class="kv">${n ? v + " °C" : esc(v)}</span></div>
          ${n ? `<div class="tbar ${c}"><i style="width:${t}%"></i></div>` : ""}`;
      }).join("")
    : `<div class="empty">this macOS exposes no die temperatures</div>`;
  const pw = s.power || {};
  const power = (pw.cpu_w != null || pw.combined_w != null) ? `
    ${pw.combined_w != null ? `<div class="big">${pw.combined_w}<span class="unit">W</span></div><div class="muted" style="margin-bottom:8px">combined</div>` : ""}
    <div class="row"><span class="muted">cpu</span><span class="kv">${pw.cpu_w ?? "—"} W</span></div>
    <div class="row"><span class="muted">gpu</span><span class="kv">${pw.gpu_w ?? "—"} W</span></div>
    <div class="row"><span class="muted">frequency</span><span class="kv">${s.cpu.freq ? s.cpu.freq + " MHz" : "—"}</span></div>
    <div class="row"><span class="muted">collector</span><span class="kv">${s.collector_age == null ? "down" : s.collector_age + "s"}</span></div>`
    : `<div class="muted">${esc(pw.error || "no collector data")}</div>`;
  const g = s.gpu || {};
  const gpu = (g.util != null) ? `
    <div class="big">${g.util}<span class="unit">%</span></div>
    <div class="row"><span class="muted">renderer</span><span class="kv">${g.renderer ?? "—"}%</span></div>
    <div class="row"><span class="muted">tiler</span><span class="kv">${g.tiler ?? "—"}%</span></div>
    <div class="row"><span class="muted">alloc mem</span><span class="kv">${fmtB((g.mem_alloc || 0))}</span></div>
    <div class="row"><span class="muted">device</span><span class="kv">${esc(g.name || "—")}</span></div>`
    : `<div class="muted">unavailable</div>`;
  const nets = Object.entries(s.net).map(([n, v]) => `
    <div class="row"><span>${esc(n)} <span class="muted">${esc(v.ipv4[0] || "")}</span></span>
    <span class="kv">↓${fmtB(v.rx_s)}/s ↑${fmtB(v.tx_s)}/s</span></div>
    <div class="row"><span>total</span><span class="kv">↓${fmtB(v.rx)} ↑${fmtB(v.tx)}</span></div>
    ${v.ipv6.length ? `<div class="row"><span>ipv6</span><span class="kv">${esc(v.ipv6[0].slice(0, 24))}…</span></div>` : ""}`).join("");

  $("#brand-name").textContent = s.machine || "Simple Server Dashboard";
  $("#host-name").textContent = [s.platform, s.host].filter(Boolean).join(" · ");
  document.title = s.machine || "Simple Server Dashboard";
  const chip = (t, on) => `<span class="chip${on ? " on" : ""}">${t}</span>`;
  const tops = (list, label, fmt) =>
    `<div class="tops"><div class="tops-label">${label}</div>${
      list && list.length ? list.map((p) =>
        `<div class="prow${p.cpu > 50 ? " hot" : ""}"><span class="pn" title="${esc(p.name)} · pid ${p.pid}">${esc(p.name)}</span><span class="kv">${fmt(p)}</span></div>`
      ).join("") : '<div class="prow"><span class="pn muted">sampling…</span></div>'
    }</div>`;

  $("#home-grid").innerHTML = `
  <div class="card">
    <div class="chead"><h3>CPU</h3>${chip(s.cpu.count + " cores")}</div>
    <div class="big">${pct(s.cpu.percent)}<span class="unit">%</span></div>
    ${spark(cpuHist)}
    <div class="cores">${cores}</div>
    <div class="row" style="margin-top:12px"><span>load</span><span class="kv">${s.load.map((x) => x.toFixed(2)).join("  ")}</span></div>
    ${tops(s.procs && s.procs.cpu, "top processes", (p) => p.cpu + "%")}
  </div>
  <div class="card">
    <div class="chead"><h3>Memory</h3>${chip(fmtB(m.total) + " total")}</div>
    <div class="big">${pct(m.percent)}<span class="unit">%</span></div>
    <div class="bar ${cls(m.percent)}"><i style="width:${m.percent}%"></i></div>
    <div class="row"><span>used</span><span class="kv">${fmtB(m.used)}</span></div>
    <div class="row"><span>available</span><span class="kv">${fmtB(m.available)}</span></div>
    <div class="row"><span>swap</span><span class="kv">${fmtB(m.swap_used)} / ${fmtB(m.swap_total)}</span></div>
    ${tops(s.procs && s.procs.mem, "top processes", (p) => p.mem + "% · " + fmtB(p.rss))}
  </div>
  <div class="card">
    <div class="chead"><h3>Disk</h3>${chip(s.disks.length + " mounts")}</div>
    <div class="big">${s.disks[0] ? pct(s.disks[0].percent) : "—"}<span class="unit">%</span></div>
    ${disks}
  </div>
  <div class="card">
    <div class="chead"><h3>Sensors</h3>${chip("temps", !!(s.sensors && Object.keys(s.sensors).length))}</div>
    ${temps}
  </div>
  <div class="card">
    <div class="chead"><h3>Power</h3>${chip(pw.combined_w != null ? "live" : "no data", pw.combined_w != null)}</div>
    ${power}
  </div>
  <div class="card">
    <div class="chead"><h3>GPU</h3>${chip("unified")}</div>
    ${gpu}
  </div>
  <div class="card">
    <div class="chead"><h3>Uptime</h3>${s.platform === "macos"
      ? chip(s.collector_age != null && s.collector_age <= 30 ? "sampler on" : "sampler off",
             s.collector_age != null && s.collector_age <= 30)
      : ""}</div>
    <div class="big">${dur(s.uptime_s)}</div>
    <div class="row" style="margin-top:10px"><span>booted</span><span class="kv">${new Date(s.boot * 1000).toLocaleDateString()}</span></div>
    <div class="row"><span>ipv4</span><span class="kv">${esc(s.ipv4)}</span></div>
    ${(s.ipv4_all || []).length > 1 ? `<div class="row"><span>also</span><span class="kv">${s.ipv4_all.filter((a) => a.ip !== s.ipv4).map((a) => esc(a.ip)).join(" · ")}</span></div>` : ""}
    <div class="row"><span>load</span><span class="kv">${s.load[0].toFixed(2)}</span></div>
    <div class="row"><span>kernel</span><span class="kv">${esc((s.sys || {}).kernel || "—")}</span></div>
    <div class="row"><span>os</span><span class="kv">${esc((s.sys || {}).os || "—")}</span></div>
  </div>
  <div class="card">
    <div class="chead"><h3>Network</h3>${chip(Object.keys(s.net).length + " ifaces")}</div>
    ${nets || '<div class="empty">no interfaces</div>'}
  </div>`;

  // Cards render in this exact order; the i-th card links to the i-th detail page.
  const KEYS = ["cpu", "mem", "disk", "sensors", "power", "gpu", "uptime", "net"];
  $$("#home-grid .card").forEach((c, i) =>
    c.querySelector(".chead").insertAdjacentHTML("beforeend", `<a class="more" href="#/${KEYS[i]}">details →</a>`)
  );
}

async function pollStats() {
  try {
    const r = await fetch("/api/stats");
    if (!r.ok) throw new Error("bad status");
    failStreak = 0;
    renderHomeSafe(await r.json());
  } catch (e) {
    // Three misses in a row means the backend is down, not a blip: say so instead
    // of leaving yesterday's numbers on screen looking live.
    if (++failStreak >= 3) setOffline(true);
  }
}

function renderHomeSafe(s) {
  last = s;
  track(s);
  if (detailKey) renderDetail();
  else renderHome(s);
}

function setOffline(off) {
  offline = off;
  document.body.classList.toggle("offline", off);
  const c = $("#clock");
  c.classList.toggle("warn", off);
  c.textContent = off ? "offline" : new Date().toLocaleTimeString();
}

/* ---------------- detail pages ---------------- */

const rowsHTML = (pairs) => pairs
  .filter(([, v]) => v != null && v !== "")
  .map(([k, v]) => `<div class="row"><span>${esc(k)}</span><span class="kv">${v}</span></div>`).join("");

const procsHTML = (list, fmt) => (list && list.length
  ? list.map((p) => `<div class="prow"><span class="pn" title="pid ${p.pid}">${esc(p.name)} <span class="muted">${p.pid}</span></span><span class="kv">${fmt(p)}</span></div>`).join("")
  : '<div class="prow"><span class="pn muted">sampling…</span></div>');

const bigSpark = (arr, max) => `<div class="bigspark">${spark(arr, max || Math.max(100, ...arr), 1000, 170)}</div>`;

const SECTIONS = {
  cpu: {
    title: "CPU",
    body: (s) => `
      <div class="big">${pct(s.cpu.percent)}<span class="unit">%</span></div>
      <div class="sub">last ${cpuHist.length}s sampled</div>
      ${bigSpark(cpuHist)}
      <div class="coregrid">${s.cpu.cores.map((c, i) =>
        `<div class="cbox"><span class="cnum">core ${i}</span><span class="cval">${pct(c)}%</span>
         <div class="tbar"><i style="width:${Math.max(1, Math.min(100, c))}%"></i></div></div>`).join("")}</div>
      <h4>Load</h4>
      ${rowsHTML([["1 min", s.load[0].toFixed(2)], ["5 min", s.load[1].toFixed(2)], ["15 min", s.load[2].toFixed(2)],
                  ["logical cores", s.cpu.count], ["frequency", s.cpu.freq ? s.cpu.freq + " MHz" : null],
                  ["processor", (s.sys || {}).cpu]])}
      <h4>Top processes by CPU</h4>
      ${procsHTML(s.procs && s.procs.cpu, (p) => p.cpu + "%")}`,
  },
  mem: {
    title: "Memory",
    body: (s) => {
      const m = s.mem;
      return `
      <div class="big">${pct(m.percent)}<span class="unit">%</span></div>
      <div class="sub">${fmtB(m.used)} of ${fmtB(m.total)} in use</div>
      ${bigSpark(memHist)}
      <div class="bar ${cls(m.percent)}"><i style="width:${m.percent}%"></i></div>
      <h4>Breakdown</h4>
      ${rowsHTML([["total", fmtB(m.total)], ["used", fmtB(m.used)], ["available", fmtB(m.available)],
                  ["wired", fmtB(m.wired)], ["active", fmtB(m.active)], ["inactive", fmtB(m.inactive)],
                  ["compressed", fmtB(m.compressed)], ["cached files", fmtB(m.cached)],
                  ["swap used", fmtB(m.swap_used) + " / " + fmtB(m.swap_total)]])}
      <h4>Top processes by memory</h4>
      ${procsHTML(s.procs && s.procs.mem, (p) => p.mem + "% · " + fmtB(p.rss))}`;
    },
  },
  disk: {
    title: "Disk",
    body: (s) => s.disks.map((d) => `
      <div class="dcard">
        <div class="chead"><h3>${esc(d.mount)}</h3><span class="chip">${pct(d.percent)}% used</span></div>
        <div class="big">${pct(d.percent)}<span class="unit">%</span></div>
        <div class="bar ${cls(d.percent)}"><i style="width:${d.percent}%"></i></div>
        ${rowsHTML([["total", fmtB(d.total)], ["used", fmtB(d.used)], ["free", fmtB(d.free)],
                    ["free share", pct(100 - d.percent) + " %"]])}
      </div>`).join("") || '<div class="empty">no mounts</div>',
  },
  sensors: {
    title: "Sensors",
    staticBody: true,
    body: () => `<div id="dtemps"><div class="empty">reading sensors…</div></div>`,
    after: () => { fillTemps(); clearInterval(tempTimer); tempTimer = setInterval(fillTemps, 10000); },
  },
  power: {
    title: "Power",
    body: (s) => {
      const p = s.power || {};
      const vals = Object.entries(p).filter(([, v]) => typeof v === "number");
      return `
      <div class="big">${p.combined_w != null ? p.combined_w : "—"}<span class="unit">W</span></div>
      <div class="sub">combined CPU + GPU + ANE</div>
      ${pwrHist.length ? bigSpark(pwrHist, Math.max(10, ...pwrHist) * 1.15) : ""}
      <h4>Now</h4>
      ${rowsHTML(vals.map(([k, v]) => [k.replace("_w", "").replace("_", " "), v + " W"]))}
      ${p.error ? `<div class="empty">${esc(p.error)}</div>` : ""}`;
    },
  },
  gpu: {
    title: "GPU",
    body: (s) => {
      const g = s.gpu || {};
      if (g.util == null) return '<div class="empty">this Mac exposes no accelerator stats</div>';
      return `
      <div class="big">${g.util}<span class="unit">%</span></div>
      <div class="sub">device utilization</div>
      ${gpuHist.length > 1 ? bigSpark(gpuHist) : ""}
      <h4>Details</h4>
      ${rowsHTML([["renderer", g.renderer + " %"], ["tiler", g.tiler + " %"],
                  ["allocated memory", fmtB(g.mem_alloc)], ["in use (driver)", fmtB(g.mem_inuse)],
                  ["device", g.name]])}`;
    },
  },
  uptime: {
    title: "Uptime",
    body: (s) => {
      const sys = s.sys || {};
      return `
      <div class="big">${dur(s.uptime_s)}</div>
      <div class="sub">since ${new Date(s.boot * 1000).toLocaleString()}</div>
      <h4>Machine</h4>
      ${rowsHTML([["host", esc(s.host)], ["ipv4", esc(s.ipv4)],
                  ["addresses", (s.ipv4_all || []).map((a) => esc(a.iface + " " + a.ip)).join(" · ")], ["os", esc(sys.os)], ["build", esc(sys.build)],
                  ["kernel", esc(sys.kernel)], ["processor", esc(sys.cpu)], ["boot", new Date(s.boot * 1000).toLocaleString()],
                  ["load 1 / 5 / 15", s.load.map((x) => x.toFixed(2)).join("  ")],
                  ["collector age", s.collector_age == null ? "not running" : s.collector_age + " s"]])}`;
    },
  },
  net: {
    title: "Network",
    body: (s) => {
      const ifs = Object.entries(s.net);
      if (!ifs.length) return '<div class="empty">no interfaces</div>';
      const total = ifs.reduce((a, [, v]) => a + (v.rx_s || 0) + (v.tx_s || 0), 0);
      return `
      <div class="big">${fmtB(total)}<span class="unit">/s</span></div>
      <div class="sub">all interfaces, in + out</div>
      ${netHist.length > 1 ? bigSpark(netHist, Math.max(1, ...netHist) * 1.15) : ""}
      ${ifs.map(([name, v]) => `
        <div class="dcard">
          <div class="chead"><h3>${esc(name)}</h3><span class="chip">↓${fmtB(v.rx_s)}/s ↑${fmtB(v.tx_s)}/s</span></div>
          ${rowsHTML([["ipv4", (v.ipv4 || []).join(", ") || null], ["ipv6", (v.ipv6 || []).join(", ") || null],
                      ["received", fmtB(v.rx)], ["sent", fmtB(v.tx)]])}
        </div>`).join("")}`;
    },
  },
};

async function fillTemps() {
  const box = $("#dtemps");
  if (!box) return;
  try {
    const d = await (await fetch("/api/sensors")).json();
    const t = Object.entries(d.temps || {});
    if (!t.length) { box.innerHTML = '<div class="empty">this machine exposes no readable temperatures</div>'; return; }
    const hottest = t[0][1];
    box.innerHTML = `<h4>${t.length} sensors, hottest first</h4>` + t.map(([k, v]) => {
      const c = v >= 80 ? "bad" : v >= 65 ? "warn" : "";
      return `<div class="srow"><span>${esc(k)}</span><span class="kv">${v} °C</span></div>
        <div class="tbar ${c}"><i style="width:${Math.min(100, (v / Math.max(100, hottest)) * 100)}%"></i></div>`;
    }).join("");
  } catch (e) { box.innerHTML = '<div class="empty">cannot read sensors</div>'; }
}

let renderedKey = null, tempTimer = null;

function renderDetail() {
  const sec = SECTIONS[detailKey];
  if (!sec || !last) return;
  if (sec.staticBody && renderedKey === detailKey) return; // sensors page: the timer below refreshes it
  renderedKey = detailKey;
  $("#detail-body").innerHTML = `
    <div class="dpage">
      <a class="back" href="#">← back to home</a>
      <div class="dhead"><h2>${esc(sec.title)}</h2>
        <span class="muted">${esc(last.host)} · ${new Date().toLocaleTimeString()}</span></div>
      <div class="dbody">${sec.body(last)}</div>
    </div>`;
  if (sec.after) sec.after();
}

function stopTemps() { clearInterval(tempTimer); tempTimer = null; }

function route() {
  const k = (location.hash.match(/^#\/([a-z]+)$/) || [])[1];
  if (!k || !SECTIONS[k]) {
    const onDetail = $("#tab-detail").classList.contains("active");
    detailKey = null;
    renderedKey = null;
    stopTemps();
    // A tab click already activated its own tab; only restore one if a detail page owned the view.
    if (!onDetail) return;
    $("#tab-detail").classList.remove("active");
    let active = $(".tabs button.active");
    if (!active) { // arrived from a detail page: fall back to Home
      active = $('.tabs button[data-tab="home"]');
      active.classList.add("active");
    }
    $("#tab-" + active.dataset.tab).classList.add("active");
    return;
  }
  detailKey = k;
  $$(".tabs button").forEach((b) => b.classList.remove("active")); // no tab owns a detail page
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-detail"));
  if (last) renderDetail();
}

window.addEventListener("hashchange", route);

/* ---------------- services ---------------- */
let svcData = [], svcSel = null, svcRefresh = null, svcLogRefresh = null;

async function loadServices() {
  try {
    const r = await fetch("/api/services");
    const d = await r.json();
    svcData = d.services || [];
    renderSvcList();
  } catch (e) { $("#svc-list").innerHTML = '<p class="muted">cannot reach backend</p>'; }
}

function renderSvcList() {
  if (!svcData.length) { $("#svc-list").innerHTML = '<div class="empty">nothing listening</div>'; return; }
  $("#svc-list").innerHTML = svcData.map((s) => {
    const ports = [...new Set(s.ports.map((p) => p.port))].sort((a, b) => a - b)
      .map((p) => `<span class="port-chip">${p}</span>`).join("");
    const v6 = s.ports.some((p) => p.family === "ipv6");
    return `<div class="svc ${s.key === svcSel ? "sel" : ""}" data-key="${esc(s.key)}" role="button" tabindex="0"
      aria-label="${esc(s.title)}, ports ${[...new Set(s.ports.map((p) => p.port))].join(" ")}">
      <span class="name">${esc(s.title)}</span>
      ${s.loopback_only ? '<span class="badge lo">loopback</span>' : ""}
      ${v6 ? '<span class="badge v6">v6</span>' : ""}
      <span class="ports">${ports}</span>
    </div>`;
  }).join("");
  $$(".svc").forEach((el) => {
    el.onclick = () => selectSvc(el.dataset.key);
    el.onkeydown = (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); selectSvc(el.dataset.key); }
    };
  });
}

async function selectSvc(key, file) {
  svcSel = key;
  renderSvcList();
  const q = `/api/service?key=${encodeURIComponent(key)}${file ? "&file=" + encodeURIComponent(file) : ""}`;
  const d = await (await fetch(q)).json();
  const svc = svcData.find((s) => s.key === key) || {};
  const rows = (svc.ports || []).map((p) => {
    const host = p.addr === "*" ? "" : p.addr;
    const url = `http://${host.includes(":") ? "[" + host + "]" : host}:${p.port}`;
    return `<tr><td>${esc(p.family)}</td><td>${esc(p.proto)}</td><td>${esc(host || "*")}</td>
      <td>${p.port}</td><td class="muted">${esc(p.process || "")} ${p.pid ? "(" + p.pid + ")" : ""}</td>
      <td>${host ? `<a href="${esc(url)}" target="_blank" rel="noreferrer">open</a>` : ""}</td></tr>`;
  }).join("");
  const files = d.files || [];
  const btns = files.map((f) => {
    const label = f.split("/").pop();
    return `<button class="${f === (d.log && d.log.path) ? "on" : ""}" data-file="${esc(f)}" title="${esc(f)}">${esc(label)}</button>`;
  }).join("");
  const log = d.log && d.log.text
    ? `<div class="logbox" id="logbox">${esc(d.log.text)}</div>`
    : `<div class="muted">no log file for this service</div>`;

  $("#svc-detail").innerHTML = `
    <div class="dhead"><h2>${esc(svc.title || key)}</h2>
      ${svc.link ? `<a class="dlink" href="${esc(svc.link)}" target="_blank" rel="noreferrer">${esc(svc.link)}</a>` : ""}
    </div>
    ${!svc.link && svc.loopback_only ? `<div class="dnote">bound to loopback — only reachable from this Mac</div>` : ""}
    ${svc.notes ? `<div class="dnote">${esc(svc.notes)}</div>` : ""}
    <h4>Ports</h4>
    <table class="port-tbl"><thead><tr><th>family</th><th>proto</th><th>bind</th><th>port</th><th>process</th><th></th></tr></thead>
    <tbody>${rows || '<tr><td colspan="6" class="muted">no sockets</td></tr>'}</tbody></table>
    <h4>Current log</h4>
    ${log}
    ${btns ? `<h4>Log files</h4><div class="files">${btns}</div>` : ""}`;

  $$("#svc-detail .files button").forEach((b) => (b.onclick = () => selectSvc(key, b.dataset.file)));
  if (d.log && d.log.path) {
    const box = $("#logbox");
    if (box) box.scrollTop = box.scrollHeight;
    clearInterval(svcLogRefresh);
    svcLogRefresh = setInterval(async () => {
      // A hidden tab still has #logbox in the DOM, so check the tab state too —
      // otherwise this keeps pulling 180 KB log tails while you're on Home.
      if (svcSel !== key || !document.getElementById("logbox")) return;
      if (document.hidden || !document.getElementById("tab-services").classList.contains("active")) return;
      const r = await (await fetch(`/api/service?key=${encodeURIComponent(key)}&file=${encodeURIComponent(d.log.path)}`)).json();
      const b = document.getElementById("logbox");
      if (!b || !r.log) return;
      const atBottom = b.scrollTop + b.clientHeight >= b.scrollHeight - 40;
      // don't clobber a selection the user is copying out of the log
      if (window.getSelection().toString() && b.contains(window.getSelection().anchorNode)) return;
      b.textContent = r.log.text;
      if (atBottom) b.scrollTop = b.scrollHeight;
    }, 3000);
  }
}

function startSvcRefresh() {
  stopSvcRefresh();
  svcRefresh = setInterval(loadServices, 10000);
}
function stopSvcRefresh() { clearInterval(svcRefresh); svcRefresh = null; }

/* ---------------- terminal ---------------- */
let term = null, termSid = null, termOffset = 0, termPoll = null, termFit = null, termOb = null;

const IS_MAC = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || "");
const MOD = IS_MAC ? "⌘" : "Ctrl+";

// ⌘/Ctrl + 1|2|3 switches tabs from anywhere, including from inside the terminal.
document.addEventListener("keydown", (e) => {
  if (!(IS_MAC ? e.metaKey : e.ctrlKey) || e.shiftKey || e.altKey) return;
  const tab = { "1": "home", "2": "services", "3": "term" }[e.key];
  if (!tab) return;
  e.preventDefault();
  const btn = document.querySelector(`.tabs button[data-tab="${tab}"]`);
  if (btn) btn.click();
});

// navigator.clipboard needs a secure context; this dashboard is plain http on the LAN,
// so copy falls back to execCommand and paste rides the browser's own paste event.
function copyText(t) {
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(t).catch(() => {});
    return;
  }
  const ta = document.createElement("textarea");
  ta.value = t;
  ta.style.cssText = "position:fixed;top:-1000px;opacity:0";
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand("copy"); } catch (e) { /* nothing else to try */ }
  ta.remove();
}

// Runs before xterm. Returning false stops xterm from writing the sequence,
// which is why the copy gesture must never fall through to ETX.
function termShortcuts(e) {
  if (e.type !== "keydown" || !term) return true;
  const k = e.key.toLowerCase();

  if (IS_MAC && e.metaKey && !e.ctrlKey) {
    if (k === "c") {
      const sel = term.getSelection();
      if (sel) copyText(sel);
      e.preventDefault();
      return false;
    }
    if (k === "k") { term.clear(); e.preventDefault(); return false; }
    // ⌘V is left alone: the browser fires a paste event that xterm already handles.
  }
  if (!IS_MAC && e.ctrlKey && e.shiftKey && k === "c") {
    const sel = term.getSelection();
    if (sel) copyText(sel);
    e.preventDefault();
    return false;
  }
  return true; // Ctrl+C and everything else goes to the shell as typed
}

async function initTerm() {
  if (term) { fitTerm(); term.focus(); return; }
  term = new Terminal({
    fontSize: 13,
    fontFamily: '"SF Mono", Menlo, monospace',
    cursorBlink: true,
    scrollback: 5000,
    macOptionIsMeta: true,
    theme: { background: "#090c0f", foreground: "#dde5ee", cursor: "#ffb454", selectionBackground: "rgba(255,180,84,.3)" },
  });
  termFit = new FitAddon.FitAddon();
  term.loadAddon(termFit);
  term.open(document.getElementById("term"));
  $("#term-hint").textContent =
    `${MOD}C copy · ${MOD}V paste · ${MOD}K clear · Ctrl+C interrupt · ${MOD}1–3 tabs`;
  term.attachCustomKeyEventHandler(termShortcuts);
  const { id } = await (await fetch("/api/term/open", { method: "POST", body: "{}" })).json();
  termSid = id;
  term.onResize(({ cols, rows }) =>
    fetch("/api/term/resize", { method: "POST", body: JSON.stringify({ id: termSid, cols, rows }) })
  );
  term.onData((d) => fetch("/api/term/input", { method: "POST", body: JSON.stringify({ id: termSid, data: d }) }));
  fitTerm();
  term.focus();
  termOb = new ResizeObserver(() => fitTerm());
  termOb.observe(document.getElementById("term"));
  termPoll = setInterval(pollTerm, 120);
}

// FitAddon measures real cell metrics; a hidden tab has none, so retry a couple of
// frames after the tab is revealed instead of fitting a zero-size box.
function fitTerm(tries = 3) {
  const el = document.getElementById("term");
  if (!term || !termFit || !el) return;
  requestAnimationFrame(() => {
    if (el.clientWidth < 60 || el.clientHeight < 40) {
      if (tries > 1) setTimeout(() => fitTerm(tries - 1), 120);
      return;
    }
    try { termFit.fit(); } catch (e) { /* metrics not ready */ }
  });
}

async function pollTerm() {
  if (!termSid) return;
  try {
    const r = await (await fetch(`/api/term/output?id=${termSid}&offset=${termOffset}`)).json();
    if (r.data) { term.write(r.data); termOffset = r.offset; }
  } catch (e) { /* transient */ }
}

/* ---------------- boot ---------------- */
route();
pollStats();
setInterval(pollStats, 2000);
setInterval(() => { if (!offline) $("#clock").textContent = new Date().toLocaleTimeString(); }, 1000);

// A closed tab should take its shell with it, not wait for the server's idle reaper.
window.addEventListener("pagehide", () => {
  if (!termSid) return;
  try {
    navigator.sendBeacon("/api/term/close", new Blob([JSON.stringify({ id: termSid })], { type: "application/json" }));
  } catch (e) { /* reaper will get it */ }
});
