/* Wizard state machine. The server owns the step; this file only renders it.
   Polling: 5 s idle, 1 s while an operation streams. */

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

const S = { state: null, step: "", busy: false, setup: null, adv: false };

const STEPS = {
  install: [
    ["01", "This machine", "what it found"],
    ["02", "Dependencies", "python + psutil"],
    ["03", "Setup", "name, port, password"],
    ["04", "Install", "services and config"],
    ["05", "Done", "address to open"],
  ],
  uninstall: [
    ["01", "Check", "what is installed"],
    ["02", "Remove", "services and files"],
    ["03", "Done", "changed your mind?"],
  ],
};

async function api(path, body) {
  const o = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const r = await fetch(path, o);
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}

async function pull() {
  try {
    S.state = await api("/api/state");
    $("#poll-led").classList.remove("off");
    render();
  } catch (e) {
    $("#poll-led").classList.add("off");
    $("#poll-text").textContent = "agent offline";
  }
  clearTimeout(S.timer);
  const fast = S.state && (S.state.busy || S.state.step === "running");
  S.timer = setTimeout(pull, fast ? 1000 : 5000);
}

/* ---------- shell ---------- */
function shell() {
  const st = S.state;
  const mode = st.view || "install";
  $("#chip-mode").textContent = mode === "uninstall" ? "uninstall" : "install";
  $("#chip-platform").textContent = st.host.platform + " · " + st.host.arch;
  const idx = { intro: 0, deps: 1, setup: 2, running: 3, done: 4,
                "u-check": 0, "u-running": 1, "u-done": 2 }[st.step] ?? 0;
  $("#steps").innerHTML = STEPS[mode].map(([n, t, s], i) =>
    `<li class="${i < idx ? "done" : i === idx ? "here" : ""}">
       <span class="n">${i < idx ? "✓" : n}</span>
       <span>${t}<small>${s}</small></span>
     </li>`).join("");
  $("#foot-left").textContent = st.host.machine + " · " + st.host.os;
  $("#foot-right").textContent = "v" + st.version + (st.dry_run ? " · DRY RUN" : "");
}

/* ---------- views ---------- */
const V = {};

V.intro = (st) => `
  <h1>Set up Simple Server Dashboard</h1>
  <p class="lead">A password-protected page that shows this machine's CPU, memory, disks,
  temperatures, listening ports, logs and a shell. It runs as you, on one port, and starts
  itself at login.</p>

  <div class="machine">
    <div>
      <div class="name">${esc(st.host.machine)}</div>
      <div class="sub">${esc(st.host.os)} · ${esc(st.host.cpu)}</div>
      <div class="sub mono small dim">${esc(st.host.hostname)} · ${esc(st.host.ipv4)}</div>
    </div>
    <div class="kv">
      <div><span>platform</span><span>${esc(st.host.platform)}</span></div>
      <div><span>python</span><span>${esc(st.host.python)}</span></div>
      <div><span>install to</span><span>${esc(st.host.data_dir)}</span></div>
    </div>
  </div>

  <div class="note">The next step checks the two things this app needs: a Python
  3.9+ interpreter and the <b>psutil</b> package. Nothing else is installed, no system
  service is touched, and no data leaves this machine. The full list is on the next page.</div>

  <div class="bar">
    <button class="btn" id="go">Check dependencies <span class="k">→</span></button>
    <span class="spacer"></span>
    <button class="btn ghost slim" id="uninstall-link">I want to uninstall instead</button>
  </div>`;

V.deps = (st) => `
  <h1>Dependencies</h1>
  <p class="lead">Everything below is required for the dashboard to work. You can let the
  installer do it, or run the command yourself in another terminal and verify.</p>

  <div class="deps">
    ${st.deps.map((d) => `
      <div class="dep ${d.ok ? "ok" : ""}">
        <span class="led2"></span>
        <div>
          <div class="t">${esc(d.title)}
            ${d.kind === "python" ? '<span class="tag">required</span>' : ""}
            ${d.optional ? '<span class="tag">optional</span>' : ""}
          </div>
          <div class="why">${esc(d.why)}${d.ok && d.found ? " · " + esc(d.found) : ""}</div>
          ${d.ok ? "" : `<div class="cmd">${esc(d.manual)}</div>`}
        </div>
        <div class="acts">
          ${d.ok ? '<span class="mono small" style="color:var(--ok)">ready</span>'
                 : `<button class="btn ghost slim" data-manual="${d.id}">I did it myself</button>
                    <button class="btn slim" data-install="${d.id}">Install</button>`}
        </div>
      </div>`).join("")}
  </div>

  ${st.deps.every((d) => d.ok) ? "" : `
  <div class="note">Packages go into a private virtual environment at
  <span class="mono">${esc(st.host.venv)}</span>, not into your system Python.
  Approximate download: <b>~2 MB</b> for psutil.</div>`}

  <div class="bar">
    <button class="btn ghost" id="back">Back</button>
    ${st.deps.every((d) => d.ok)
      ? `<button class="btn" id="go">Continue <span class="k">→</span></button>`
      : `<button class="btn" id="all">Install everything <span class="k">⏎</span></button>
         <button class="btn ghost" id="recheck">Re-check</button>`}
    <span class="spacer"></span>
    <button class="btn ghost slim" id="log-open">show log</button>
  </div>`;

V.setup = (st) => {
  const d = st.setup_default;
  S.setup = S.setup || { ...d, autostart: true, collector: st.host.platform === "macos" };
  const s = S.setup;
  const fixed = st.host.platform === "windows";
  return `
  <h1>Setup</h1>
  <p class="lead">Detected values are filled in. Change anything you like now, or later in
  <span class="mono">config.json</span>.</p>

  <div class="form">
    <div class="field">
      <label>Machine name · the title of the dashboard</label>
      <input type="text" id="f-name" value="${esc(s.name)}" maxlength="60" spellcheck="false">
      <div class="hint">detected as <b>${esc(st.host.machine)}</b> — this is what the tab bar and
      the login prompt say. Nothing leaves this machine.</div>
    </div>

    <div class="row2">
      <div class="field">
        <label>Port</label>
        <input type="number" id="f-port" min="1024" max="65535" value="${esc(s.port)}">
        <div class="hint">${st.free_ports.length
          ? "free right now: <b>" + st.free_ports.join(", ") + "</b>" : "nothing standard is free, pick one"}</div>
      </div>
      <div class="field">
        <label>Who can open it</label>
        <select id="f-bind">
          <option value="0.0.0.0" ${s.bind === "0.0.0.0" ? "selected" : ""}>whole LAN — 0.0.0.0</option>
          <option value="127.0.0.1" ${s.bind === "127.0.0.1" ? "selected" : ""}>this machine only — 127.0.0.1</option>
        </select>
        <div class="hint">LAN mode asks for the password on every new browser.</div>
      </div>
    </div>

    <div class="row2">
      <div class="field">
        <label>Login user</label>
        <input type="text" id="f-user" value="${esc(s.user)}" maxlength="32" spellcheck="false" autocomplete="off">
      </div>
      <div class="field">
        <label>Password</label>
        <div style="display:flex;gap:8px">
          <input type="password" id="f-pass" value="${esc(s.password)}" spellcheck="false" autocomplete="new-password">
          <button class="btn ghost slim" id="eye" title="show / hide">show</button>
          <button class="btn ghost slim" id="regen" title="generate another">new</button>
        </div>
        <div class="hint">generated for you; stored only as a pbkdf2 hash in config.json</div>
      </div>
    </div>

    <div class="field">
      <label>At login</label>
      <label class="check"><input type="checkbox" id="f-auto" ${s.autostart ? "checked" : ""}>
        <span><b>Start the dashboard when you log in</b>
        ${fixed ? "a scheduled task in Task Scheduler"
                : st.host.platform === "linux" ? "a systemd user unit (systemctl --user)"
                : "a launchd agent in ~/Library/LaunchAgents"}</span></label>
      ${st.host.platform === "macos" ? `
      <label class="check" style="margin-top:10px"><input type="checkbox" id="f-col" ${s.collector ? "checked" : ""}>
        <span><b>Also sample package watts and GPU</b>
        needs one sudo command in Terminal — the installer prints it at the end; the
        dashboard works without it</span></label>` : ""}
    </div>
  </div>

  <div class="note">Files written: <span class="mono">${esc(st.host.data_dir)}/config.json</span>
  and the login item${st.host.platform === "macos" ? ", plus <span class=\"mono\">~/Library/LaunchAgents/com.simpledash.agent.plist</span>" :
   st.host.platform === "linux" ? ", plus <span class=\"mono\">~/.config/systemd/user/simpledash.service</span>" :
   ", plus a Task Scheduler entry"}. Nothing else on the system changes.</div>

  <div class="bar">
    <button class="btn ghost" id="back">Back</button>
    <button class="btn" id="install">Install <span class="k">⏎</span></button>
    <span class="spacer"></span>
    <span class="mono small dim" id="err" style="color:var(--bad)"></span>
  </div>`;
};

V.running = (st) => `
  <h1>Installing</h1>
  <p class="lead">${esc(st.progress_title || "Working…")} Every command and its output is
  written to the log below.</p>
  <div class="prog">
    ${st.progress.map((p) => `
      <div class="prow ${p.status}">
        <span class="st">${p.status === "ok" ? "✓" : p.status === "bad" ? "✕" : p.status === "run" ? "›" : "·"}</span>
        <span>${esc(p.title)}<div class="dim small mono" style="margin-top:2px">${esc(p.command || "")}</div></span>
        <span class="ms">${p.ms != null ? p.ms + " ms" : p.status === "run" ? '<span class="spin"></span>' : ""}</span>
      </div>`).join("")}
  </div>
  <div class="logwrap" style="height:auto">
    <pre class="log" id="logtext" style="max-height:260px">${esc(st.log)}</pre>
    <div class="bar" style="margin:0">
      <button class="btn ghost slim" id="log-open">open full log</button>
      <span class="spacer"></span>
      <span class="mono small dim">${st.busy ? "running…" : "finished"}</span>
      ${st.busy ? "" : st.failed ? '<button class="btn ghost" id="back">Back to setup</button>'
                                : '<button class="btn" id="done">Continue <span class="k">→</span></button>'}
    </div>
  </div>`;

V.done = (st) => `
  <h1>It is running</h1>
  <p class="lead">Open this from any device on the same network. The password is the one you
  just set.</p>

  <div class="bigurl"><span id="url">${esc(st.url)}</span>
    <button class="btn slim" id="copy-url">copy</button></div>

  <div class="ips">
    ${st.addresses.map((a) => `
      <div class="iprow">
        <span class="if">${esc(a.name)}</span>
        <span class="a">http://${esc(a.ip)}:${st.port}</span>
        <span class="u">${esc(a.note || "")}</span>
      </div>`).join("")}
  </div>

  ${st.collector_command ? `
  <div class="note">Optional, sensors and package watts: run this once in Terminal, then the
  Uptime page fills in.<div class="cmd" style="margin-top:8px">${esc(st.collector_command)}</div></div>` : ""}

  <div class="note">Uninstall any time with <span class="mono">${esc(st.uninstall_hint)}</span>.</div>

  <div class="bar">
    <button class="btn" id="open">Open dashboard <span class="k">⏎</span></button>
    <span class="spacer"></span>
    <button class="btn ghost slim" id="log-open">show log</button>
    <button class="btn ghost slim" id="uninstall-link">Uninstall</button>
  </div>`;

V["u-check"] = (st) => `
  <h1>Uninstall</h1>
  <p class="lead">This stops the dashboard and removes the login item. The source folder stays
  where it is, so you can install again.</p>
  <div class="deps">
    ${st.uninstall_items.map((i) => `
      <div class="dep ${i.found ? "" : "ok"}">
        <span class="led2"></span>
        <div><div class="t">${esc(i.title)}</div>
          <div class="why mono">${esc(i.path || "")}</div></div>
        <div class="acts"><span class="mono small ${i.found ? "" : "dim"}"
          style="${i.found ? "color:var(--sig)" : ""}">${i.found ? "present" : "absent"}</span></div>
      </div>`).join("")}
  </div>
  <div class="field" style="margin-top:16px;max-width:620px">
    <label>Type <span class="mono">remove</span> to confirm</label>
    <input type="text" id="f-confirm" placeholder="remove" autocomplete="off" spellcheck="false">
    <label class="check" style="margin-top:12px"><input type="checkbox" id="f-purge">
      <span><b>Also delete config and the private virtual environment</b>
      ${esc(st.host.data_dir)} — your logs and settings go with it</span></label>
  </div>
  <div class="bar">
    <button class="btn danger" id="uninstall" disabled>Uninstall</button>
    <span class="spacer"></span>
    <button class="btn ghost slim" id="log-open">show log</button>
  </div>`;

V["u-running"] = V.running;
V["u-done"] = (st) => `
  <h1>Removed</h1>
  <p class="lead">The services and login item are gone. Nothing is running on port
  ${st.port} any more.</p>
  <pre class="log" style="max-height:320px">${esc(st.log)}</pre>
  <div class="bar">
    <button class="btn ghost" id="quit">Close this window</button>
    <span class="spacer"></span>
    <button class="btn ghost slim" id="log-open">show log</button>
  </div>`;

/* ---------- render ---------- */
let renderedKey = "";
function render() {
  const st = S.state;
  shell();
  const key = st.step + ":" + (st.busy ? "b" : "") + ":" + JSON.stringify(st.deps.map((d) => d.ok)) +
              ":" + st.progress.length + ":" + (st.failed ? 1 : 0);
  const view = V[st.step];
  if (!view) { $("#stage").innerHTML = `<p>unknown step ${esc(st.step)}</p>`; return; }

  // The setup form keeps what the user typed: only re-render it when the step changes.
  const keepSetup = st.step === "setup" && renderedKey.startsWith("setup:") && $("#f-name");
  if (keepSetup) { wire(); return; }
  if (renderedKey === key && st.step !== "running" && st.step !== "u-running") { return; }

  renderedKey = key;
  $("#stage").innerHTML = `<div class="fade">${view(st)}</div>`;
  $("#stage").scrollTop = 0;
  if (st.step === "running" || st.step === "u-running") {
    const p = $("#logtext");
    if (p) p.scrollTop = p.scrollHeight;
  }
  wire();
}

/* auto-advance out of the deps page the moment everything is present */
function maybeAdvance() {
  const st = S.state;
  if (st.step !== "deps" || !st.deps.every((d) => d.ok) || S.adv) return;
  S.adv = true;
  clearTimeout(S.timer);
  $("#rail-hint").textContent = "all dependencies present — moving on";
  setTimeout(() => api("/api/step", { step: "setup" }).then(pull), 1200);
}

/* ---------- wiring ---------- */
function wire() {
  const st = S.state;
  const on = (sel, ev, fn) => { const el = $(sel); if (el) el[ev] = fn; };

  on("#go", "onclick", () => api("/api/step", { step: st.step === "intro" ? "deps" : "setup" }).then(pull));
  on("#back", "onclick", () => api("/api/step", { step: st.step === "running" ? "setup" : "intro" }).then(() => { S.setup = null; pulled(); }));
  on("#all", "onclick", async () => {
    const missing = st.deps.filter((d) => !d.ok && d.kind === "pip").map((d) => d.id);
    if (!missing.length) return;
    $("#all").disabled = true;
    await api("/api/action", { name: "install-dep", ids: missing });
    pull();
  });
  on("#recheck", "onclick", () => pull());
  on("#log-open", "onclick", () => { $("#logtext").textContent = S.state.log; $("#logbox").showModal(); });
  on("#log-close", "onclick", () => $("#logbox").close());
  on("#log-copy", "onclick", () => navigator.clipboard.writeText(S.state.log || ""));

  document.querySelectorAll("[data-install]").forEach((b) => b.onclick = async () => {
    b.disabled = true; b.innerHTML = '<span class="spin"></span>';
    await api("/api/action", { name: "install-dep", ids: [b.dataset.install] });
    pull();
  });
  document.querySelectorAll("[data-manual]").forEach((b) => b.onclick = async () => {
    b.disabled = true;
    const r = await api("/api/action", { name: "verify-dep", id: b.dataset.manual });
    b.disabled = false;
    b.textContent = r.ok ? "verified" : "not found yet";
    pull();
  });

  /* setup form */
  if (st.step === "setup") {
    const bind = (id, key) => { const el = $(id); if (el) el.oninput = el.onchange = () => { S.setup[key] = el.value; }; };
    bind("#f-name", "name"); bind("#f-port", "port"); bind("#f-bind", "bind");
    bind("#f-user", "user"); bind("#f-pass", "password");
    if ($("#f-auto")) $("#f-auto").onchange = (e) => { S.setup.autostart = e.target.checked; };
    if ($("#f-col")) $("#f-col").onchange = (e) => { S.setup.collector = e.target.checked; };
    if ($("#eye")) $("#eye").onclick = () => {
      const f = $("#f-pass"); f.type = f.type === "password" ? "text" : "password";
      $("#eye").textContent = f.type === "password" ? "show" : "hide";
    };
    if ($("#regen")) $("#regen").onclick = async () => {
      const r = await api("/api/password");
      S.setup.password = r.password;
      $("#f-pass").value = r.password;
    };
    if ($("#install")) $("#install").onclick = async () => {
      const btn = $("#install");
      btn.disabled = true; btn.innerHTML = '<span class="spin"></span>';
      try {
        const r = await api("/api/install", {
          name: S.setup.name, port: +S.setup.port, bind: S.setup.bind,
          user: S.setup.user, password: S.setup.password,
          autostart: !!S.setup.autostart, collector: !!S.setup.collector,
        });
        if (!r.ok) { $("#err").textContent = r.error; btn.disabled = false; btn.textContent = "Install"; }
        pull();
      } catch (e) {
        $("#err").textContent = String(e).slice(0, 160);
        btn.disabled = false; btn.textContent = "Install";
      }
    };
  }

  /* done */
  on("#copy-url", "onclick", () => navigator.clipboard.writeText($("#url").textContent));
  on("#open", "onclick", () => api("/api/open", {}));
  on("#quit", "onclick", () => window.close());

  /* uninstall */
  on("#f-confirm", "oninput", (e) => { const b = $("#uninstall"); if (b) b.disabled = e.target.value.trim() !== "remove"; });
  on("#uninstall", "onclick", async () => {
    const b = $("#uninstall"); b.disabled = true;
    await api("/api/uninstall", { purge: !!($("#f-purge") || {}).checked });
    pull();
  });

  const u = $("#uninstall-link");
  if (u) u.onclick = () => api("/api/mode", { view: "uninstall" }).then(pull);

  maybeAdvance();
}

function pulled() { clearTimeout(S.timer); pull(); }

document.addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || e.target.tagName === "INPUT") return;
  for (const id of ["#go", "#install", "#done", "#open", "#all"]) {
    const b = $(id); if (b && !b.disabled && b.offsetParent) { b.click(); e.preventDefault(); return; }
  }
});

pull();
