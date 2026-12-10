#!/usr/bin/env python3
"""Verification harness for Simple Server Dashboard.

Runs everything that can be checked without the target hardware:

  1. syntax      every .py compiles, every .js parses (node --check when available)
  2. hygiene     no secrets, no personal paths, no LAN addresses, no binaries in the tree
  3. parsers     every per-OS output parser against real captured fixtures
  4. platform    each OS adapter instantiates and answers on the "wrong" OS without raising
  5. app api     real server on a real port: routes, stats shape, auth, traversal, terminal
  6. installer   real wizard in --dry-run: state machine, deps, setup, install, uninstall
  7. assets      every file the HTML references exists; no dead links
  8. release     the zip a release would ship contains the right files and nothing private

    python3 tests/verify.py            # all checks
    python3 tests/verify.py --quick    # skip the two servers
Exit code 0 means everything passed.
"""
import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PY = sys.executable
RESULTS = []
QUICK = "--quick" in sys.argv


def check(name):
    def deco(fn):
        t0 = time.time()
        try:
            detail = fn() or ""
            RESULTS.append((True, name, detail, time.time() - t0))
        except AssertionError as e:
            if os.environ.get("VERIFY_TRACE"):
                import traceback
                traceback.print_exc()
            RESULTS.append((False, name, str(e), time.time() - t0))
        except Exception as e:
            import traceback
            if os.environ.get("VERIFY_TRACE"):
                traceback.print_exc()
            RESULTS.append((False, name, "%s: %s" % (type(e).__name__, e), time.time() - t0))
        return fn
    return deco


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_port(port, timeout=25):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.4):
                return True
        except OSError:
            time.sleep(0.15)
    raise AssertionError("nothing listened on %d within %ss" % (port, timeout))


def http(url, headers=None, data=None, auth=None):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data is not None else None,
                                 headers=headers or {}, method="POST" if data is not None else "GET")
    if auth:
        req.add_header("Authorization", "Basic " +
                       base64.b64encode(("%s:%s" % auth).encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read().decode("utf-8", "replace"), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace"), dict(e.headers)


def server(cmd, env=None, port=None, cwd=ROOT):
    """Start a helper process, wait for its port, return (proc, port)."""
    e = os.environ.copy()
    e.update(env or {})
    proc = subprocess.Popen(cmd, cwd=str(cwd), env=e, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    if port:
        wait_port(port, 30)
    return proc, port


def stop(proc):
    try:
        proc.terminate()
        proc.wait(timeout=8)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


# ---------------------------------------------------------------- 1 syntax

@check("syntax: python")
def _():
    bad = []
    for f in ROOT.rglob("*.py"):
        if any(p in f.parts for p in ("__pycache__", ".git", "dist")):
            continue
        r = subprocess.run([PY, "-m", "py_compile", str(f)], capture_output=True, text=True)
        if r.returncode:
            bad.append("%s: %s" % (f.name, r.stderr.strip().splitlines()[-1]))
    assert not bad, "; ".join(bad)
    n = len([f for f in ROOT.rglob("*.py") if "__pycache__" not in f.parts])
    return "%d files compile" % n


@check("syntax: javascript")
def _():
    node = shutil.which("node")
    if not node:
        return "node not installed, skipped"
    bad, n = [], 0
    for f in list(ROOT.rglob("*.js")):
        if "xterm" in f.name or f.name == "addon-fit.js":
            continue  # vendored minified bundles
        n += 1
        r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
        if r.returncode:
            bad.append("%s: %s" % (f.name, r.stderr.strip()[:200]))
    assert not bad, "; ".join(bad)
    return "%d files parse" % n


# ---------------------------------------------------------------- 2 hygiene

PII = [
    (r"/Users/[A-Za-z][\w.-]+", "absolute macOS home path"),
    (r"/home/[a-z][\w.-]*", "absolute Linux home path"),
    (r"[Cc]:\\\\?Users\\\\?[\w.-]+", "absolute Windows home path"),
    (r"Phus" + "-Mac-", "this machine's hostname"),
    (r"\b192\.168\.\d+\.\d+\b", "private LAN address"),
    (r"\b172\.(1[6-9]|2\d|3[01])\.\d+\.\d+\b", "private LAN address"),
    (r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", "private LAN address"),
    (r"\$apr1\$", "htpasswd hash"),
    (r"BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY", "private key"),
    (r"gh[pousr]_[A-Za-z0-9]{20,}", "GitHub token"),
    (r"sk-[A-Za-z0-9]{20,}", "API key"),
    (r"\b[\w.+-]+@(?!example\.)[\w-]+\.[a-z]{2,}\b", "email address"),
]


@check("hygiene: no secrets or personal data")
def _():
    hits = []
    for f in ROOT.rglob("*"):
        if not f.is_file() or any(p in f.parts for p in
                                  (".git", "__pycache__", "dist", "smcscan")):
            continue
        if f.suffix in (".zip", ".png", ".jpg", ".woff2", ".pyc") or f.name == "smcscan":
            continue
        try:
            text = f.read_text(errors="ignore")
        except Exception:
            continue
        for pat, label in PII:
            for m in re.finditer(pat, text):
                line = text[:m.start()].count("\n") + 1
                hits.append("%s:%d %s (%s)" % (f.relative_to(ROOT), line, label, m.group(0)[:40]))
    allowed = [h for h in hits if not h.endswith("(1.0.0)")]
    assert not allowed, "; ".join(allowed[:8])
    return "%d patterns checked across the tree" % len(PII)


@check("hygiene: no binaries or env files tracked")
def _():
    bad = [str(f.relative_to(ROOT)) for f in ROOT.rglob("*")
           if f.is_file() and (f.name in ("htpasswd", ".env")
                               or f.suffix in (".pyc", ".log"))
           and "__pycache__" not in f.parts]
    assert not bad, "tracked: %s" % bad
    ignore = (ROOT / ".gitignore").read_text() if (ROOT / ".gitignore").exists() else ""
    assert re.search(r"^smcscan$", ignore, re.M), "the compiled smcscan binary is not gitignored"
    return "clean (smcscan is gitignored)"


# ---------------------------------------------------------------- 3 parsers

FIXTURES = {
    "lsof": """p383
crapportd
n*:49154
p383
crapportd
n[::1]:49154
p383
crapportd
n*:49154
p901
cnode
n127.0.0.1:8789
n*:8080
""",
    "ss": """State Recv-Q Send-Q Local Address:Port Peer Address:Port Process
LISTEN 0      4096   127.0.0.53%lo:53    0.0.0.0:*     users:(("systemd-resolve",pid=712,fd=13))
LISTEN 0      128          0.0.0.0:22    0.0.0.0:*     users:(("sshd",pid=801,fd=3))
LISTEN 0      128             [::]:22       [::]:*     users:(("sshd",pid=801,fd=4))
LISTEN 0      511                *:8097         *:*     users:(("jellyfin",pid=1502,fd=41))
""",
    "proctcp": """  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode
   0: 00000000:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000   999        0 21001
   1: 0100007F:1388 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 21002
   2: 0100007F:1F40 0100007F:9999 01 00000000:00000000 00:00000000 00000000  1000        0 21003
""",
    "cim": json.dumps([{"LocalAddress": "0.0.0.0", "LocalPort": 445, "OwningProcess": 4,
                        "Proc": "System"},
                       {"LocalAddress": "::", "LocalPort": 8080, "OwningProcess": 9911,
                        "Proc": "python"}]),
    "nvidia": "NVIDIA GeForce RTX 3060, 7\n",
    "cpuinfo": """processor\t: 0
model name\t: AMD Ryzen 7 5800X 8-Core Processor
cpu MHz\t\t: 3800.000
""",
    "osrelease": 'NAME="Pop!_OS"\nPRETTY_NAME="Pop!_OS 22.04 LTS"\nVERSION_ID="22.04"\n',
    "profiler": """Hardware:

    Hardware Overview:

      Model Name: MacBook Pro
      Model Identifier: Mac14,10
      Chip: Apple M2 Pro
      Total Number of Cores: 12
""",
    "ioreg": '"Device Utilization %"=17\n"Renderer Utilization %"=12\n"Alloc system memory"=2147483648\n"model" = <"Apple M2">\n',
    "thermal": json.dumps([{"InstanceName": "ACPI\\ThermalZone\\TZ0", "CurrentTemperature": 3362}]),
}


@check("parsers: per-OS fixtures")
def _():
    import platforms as P
    out = []

    rows = P.parse_lsof(FIXTURES["lsof"])
    assert len(rows) == 4, "lsof dedupe: expected 4 rows, got %d" % len(rows)
    assert rows[0]["port"] == 49154 and rows[0]["family"] == "ipv4"
    assert any(r["addr"] == "127.0.0.1" and r["port"] == 8789 for r in rows)
    out.append("lsof %d" % len(rows))

    rows = P.parse_ss(FIXTURES["ss"])
    assert len(rows) == 4, "ss: expected 4 rows, got %d" % len(rows)
    assert rows[0]["process"] == "systemd-resolve" and rows[0]["port"] == 53
    assert rows[3]["addr"] == "*" and rows[3]["port"] == 8097
    assert rows[2]["family"] == "ipv6", "ss ipv6 family"
    out.append("ss %d" % len(rows))

    rows = P.parse_proc_net_tcp(FIXTURES["proctcp"])
    assert len(rows) == 2, "/proc/net/tcp: only state 0A is LISTEN, got %d" % len(rows)
    assert {r["port"] for r in rows} == {8080, 5000}, "hex port decode"
    assert any(r["addr"] == "127.0.0.1" for r in rows), "little-endian ipv4 decode"
    out.append("procnet %d" % len(rows))

    rows = P.parse_cim_conns(json.loads(FIXTURES["cim"]))
    assert len(rows) == 2 and rows[1]["family"] == "ipv6" and rows[1]["process"] == "python"
    assert P.parse_cim_conns({"LocalAddress": "0.0.0.0", "LocalPort": 80})[0]["port"] == 80, \
        "single object must not need a list"
    assert P.parse_cim_conns(None) == []
    out.append("cim %d" % len(rows))

    ig = P.parse_ioreg_gpu(FIXTURES["ioreg"])
    assert ig and ig["util"] == 17 and ig["mem_alloc"] == 2147483648 and ig["name"] == "Apple M2", \
        "ioreg gpu: %r" % (ig,)
    assert P.parse_ioreg_gpu("nothing here") is None
    out.append("ioreg ok")

    g = P.parse_nvidia_smi(FIXTURES["nvidia"])
    assert g and g["util"] == 7 and "3060" in g["name"]
    assert P.parse_nvidia_smi("nonsense") is None
    out.append("nvidia ok")

    assert "Ryzen 7 5800X" in P.parse_cpuinfo(FIXTURES["cpuinfo"])
    assert P.parse_cpuinfo("no match here") == ""
    out.append("cpuinfo ok")

    assert P.parse_os_release(FIXTURES["osrelease"]) == "Pop!_OS 22.04 LTS"
    out.append("os-release ok")

    model, chip = P.parse_system_profiler(FIXTURES["profiler"])
    assert model == "MacBook Pro" and chip == "Apple M2 Pro", "profiler parse: %r %r" % (model, chip)
    out.append("profiler ok")

    t = P.parse_thermal_zone(json.loads(FIXTURES["thermal"]))
    assert list(t.values())[0] == 63.1, "kelvin/10 -> C: %r" % t
    out.append("thermal ok")

    with tempfile.TemporaryDirectory() as d:
        for chip_name, vals in (("coretemp", [45000, 61000, 200]), ("nvme", [38000])):
            hw = Path(d) / ("hwmon" + chip_name)
            hw.mkdir()
            (hw / "name").write_text(chip_name)
            for i, v in enumerate(vals, 1):
                (hw / ("temp%d_input" % i)).write_text(str(v))
                (hw / ("temp%d_label" % i)).write_text("%s temp %d" % (chip_name, i))
        s = P.parse_hwmon(d)
        assert s["coretemp temp 1"] == 45.0 and s["coretemp temp 2"] == 61.0
        assert "coretemp temp 3" not in s, "200 mC is noise and must be dropped"
    out.append("hwmon %d keys" % len(s))

    assert P.parse_hwmon("/nonexistent/dir") == {}
    return ", ".join(out)


# ---------------------------------------------------------------- 4 platform

REQUIRED = ("machine_name", "os_name", "build", "cpu_name", "kernel", "gpu", "power",
            "sensors", "listeners", "disks", "primary_ipv4", "log_targets", "new_term",
            "all_sensors")


@check("platform: three adapters, graceful on the wrong OS")
def _():
    import platforms as P
    here = P.current()
    assert isinstance(here, (P.MacOS, P.Linux, P.Windows))
    for cls in (P.Platform, P.MacOS, P.Linux, P.Windows):
        inst = cls()
        for m in REQUIRED:
            assert callable(getattr(inst, m, None)), "%s lacks %s()" % (cls.__name__, m)
        for m in ("machine_name", "os_name", "build", "cpu_name", "kernel"):
            v = getattr(inst, m)()
            assert isinstance(v, str), "%s.%s must return str, got %r" % (cls.__name__, m, type(v))
        assert isinstance(inst.listeners(), list)
        assert isinstance(inst.sensors(), dict)
        assert isinstance(inst.all_sensors(), dict)
        assert isinstance(inst.disks(), list)
        assert inst.gpu() is None or isinstance(inst.gpu(), dict)
        assert inst.power() is None or isinstance(inst.power(), dict)
        assert isinstance(inst.log_targets(["~/*.nope", {"journal": "x.service"}]), list)
        ip = inst.primary_ipv4()
        assert re.match(r"^\d{1,3}(\.\d{1,3}){3}$", ip), "ipv4 shape: %r" % ip
    assert here.name in ("macos", "linux", "windows")
    assert here.machine_name() and here.os_name()
    return "current=%s (%s), 4 classes conform" % (here.name, here.machine_name()[:40])


# ---------------------------------------------------------------- 5 app api

@check("app: http routes, stats shape, auth, traversal, terminal")
def _():
    tmp = tempfile.mkdtemp(prefix="sd-verify-app-")
    port = free_port()
    cfg = Path(tmp) / "config.json"
    cfg.write_text(json.dumps({"name": "Verify Box", "port": port, "bind": "127.0.0.1",
                               "user": "tester", "terminal": True,
                               "services": {}, "ignore_ports": []}))
    sys.path.insert(0, str(ROOT))
    import app as A
    stored = A.hash_password("correct-horse")
    cfg.write_text(json.dumps({"name": "Verify Box", "port": port, "bind": "127.0.0.1",
                               "user": "tester", "pass": stored, "terminal": True,
                               "services": {}, "ignore_ports": []}))
    assert A.check_password("correct-horse", stored), "hash roundtrip"
    assert not A.check_password("wrong", stored), "wrong password must fail"
    assert not A.check_password("x", "garbage"), "malformed hash must not raise"

    # a plain POSIX shell for the terminal test: zsh queries the terminal and waits
    # for answers only a real xterm.js client sends, so it never echoes under a test
    proc, _ = server([PY, str(ROOT / "app.py")],
                     {"SIMPLEDASH_CONFIG": str(cfg), "SHELL": "/bin/sh"}, port)
    try:
        base = "http://127.0.0.1:%d" % port
        code, _, hdrs = http(base + "/api/stats")
        assert code == 401, "no credentials must be 401, got %d" % code
        assert "www-authenticate" in {k.lower() for k in hdrs}, "401 needs a challenge header"

        code, _, _ = http(base + "/api/stats", auth=("tester", "wrong"))
        assert code == 401, "wrong password must be 401"

        auth = ("tester", "correct-horse")
        code, body, _ = http(base + "/api/meta", auth=auth)
        assert code == 200 and json.loads(body)["name"] == "Verify Box", body[:120]

        deadline = time.time() + 6
        while time.time() < deadline:
            code, body, _ = http(base + "/api/stats", auth=auth)
            s = json.loads(body)
            if s["cpu"]["cores"]:
                break
            time.sleep(0.4)
        for k in ("machine", "cpu", "mem", "disks", "sys", "net", "procs", "platform"):
            assert k in s, "stats missing %s" % k
        assert s["machine"] == "Verify Box", "config name must win over the model"
        assert isinstance(s["cpu"]["cores"], list) and len(s["cpu"]["cores"]) > 0, \
            "sampler produced no per-core readings"
        assert isinstance(s["mem"]["total"], int) and s["mem"]["total"] > 0
        assert isinstance(s["disks"], list)
        assert isinstance(s["sys"]["os"], str) and s["sys"]["os"]

        code, body, _ = http(base + "/api/services", auth=auth)
        assert code == 200 and isinstance(json.loads(body)["services"], list)

        code, body, _ = http(base + "/api/sensors", auth=auth)
        assert code == 200 and isinstance(json.loads(body)["temps"], dict)

        code, body, _ = http(base + "/", auth=auth)
        assert code == 200 and "<title>" in body.lower()

        for evil in ("/static/../app.py", "/static/..%2fapp.py", "/static/%2e%2e/app.py"):
            code, _, _ = http(base + evil, auth=auth)
            assert code == 404, "traversal not blocked: %s -> %d" % (evil, code)
        code, body, _ = http(base + "/nope", auth=auth)
        assert code == 404

        # terminal: open, poll, close
        code, body, _ = http(base + "/api/term/open", {"X": "1"}, data={}, auth=auth)
        assert code == 200, "term open -> %d" % code
        sid = json.loads(body)["id"]
        time.sleep(0.6)
        code, body, _ = http(base + "/api/term/output?id=%s&offset=0" % sid, auth=auth)
        d = json.loads(body)
        assert code == 200 and d["offset"] >= 0, "term output -> %d" % code
        code, _, _ = http(base + "/api/term/input", data={"id": sid, "data": "echo verify\r"},
                          auth=auth)
        assert code == 200
        time.sleep(0.8)
        code, body, _ = http(base + "/api/term/output?id=%s&offset=0" % sid, auth=auth)
        assert "verify" in json.loads(body)["data"], "shell did not echo"
        code, _, _ = http(base + "/api/term/close", data={"id": sid}, auth=auth)
        assert code == 200
        return "12 routes checked on port %d" % port
    finally:
        stop(proc)
        shutil.rmtree(tmp, ignore_errors=True)


@check("app: refuses public bind without a password")
def _():
    tmp = tempfile.mkdtemp(prefix="sd-verify-bind-")
    cfg = Path(tmp) / "config.json"
    cfg.write_text(json.dumps({"name": "x", "port": free_port(), "bind": "0.0.0.0",
                               "user": "a", "pass": ""}))
    r = subprocess.run([PY, str(ROOT / "app.py")], capture_output=True, text=True,
                       env={**os.environ, "SIMPLEDASH_CONFIG": str(cfg)}, timeout=20)
    shutil.rmtree(tmp, ignore_errors=True)
    assert r.returncode == 2, "expected exit 2, got %s (%s)" % (r.returncode, r.stderr[-160:])
    assert "password" in r.stderr
    return "exit 2 with an explanation"


# ---------------------------------------------------------------- 6 installer

@check("installer: state machine, deps, setup, install, uninstall")
def _():
    port = free_port()
    proc, _ = server([PY, str(ROOT / "install.py"), "--dry-run", "--no-browser",
                      "--port", str(port)], port=port)
    sandbox = None
    try:
        base = "http://127.0.0.1:%d" % port

        code, body, _ = http(base + "/api/state")
        st = json.loads(body)
        assert code == 200 and st["step"] == "intro", "step=%r" % st["step"]
        assert st["host"]["machine"] and st["host"]["platform"] in ("macos", "linux", "windows")
        assert isinstance(st["deps"], list) and {d["id"] for d in st["deps"]} == {"python", "psutil"}
        assert all(d["ok"] for d in st["deps"]), "deps must be satisfied on a dev machine"
        assert 1024 <= st["setup_default"]["port"] <= 65535
        assert st["dry_run"] is True, "harness must never install for real"
        assert st["setup_default"]["password"], "a generated password is required"
        pw1 = st["setup_default"]["password"]
        st2 = json.loads(http(base + "/api/state")[1])
        assert st2["setup_default"]["password"] == pw1, "password must not churn between polls"
        sandbox = Path(st["host"]["data_dir"])

        # CSRF guard: a POST without the header is refused
        code, _, _ = http(base + "/api/step", data={"step": "setup"})
        assert code == 403, "POST without X-Wizard must be 403, got %d" % code
        req = urllib.request.Request(base + "/api/state", headers={"Host": "evil.example"})
        try:
            urllib.request.urlopen(req, timeout=5)
            raise AssertionError("foreign Host header was accepted")
        except urllib.error.HTTPError as e:
            assert e.code == 403, "foreign host -> %d" % e.code

        H = {"X-Wizard": "1"}
        code, _, _ = http(base + "/api/step", H, data={"step": "bad"})
        assert code == 400, "unknown step must be rejected"

        code, body, _ = http(base + "/api/step", H, data={"step": "deps"})
        assert code == 200 and json.loads(http(base + "/api/state")[1])["step"] == "deps"

        # the deps page reports readiness, then the client advances to setup
        st = json.loads(http(base + "/api/state")[1])
        assert st["step"] == "deps", "step=%r" % st["step"]
        assert all(d["ok"] for d in st["deps"]), "deps must read ready on a dev machine"
        code, _, _ = http(base + "/api/step", H, data={"step": "setup"})
        assert code == 200 and json.loads(http(base + "/api/state")[1])["step"] == "setup"

        # install validation
        code, body, _ = http(base + "/api/install", H, data={"name": "", "port": 8080,
                                                             "user": "u", "password": "p"})
        assert code == 400 and not json.loads(body)["ok"], "empty name must be refused"
        code, body, _ = http(base + "/api/install", H, data={"name": "n", "port": 99999,
                                                             "user": "u", "password": "p"})
        assert code == 400, "out-of-range port must be refused"

        code, body, _ = http(base + "/api/install", H, data={
            "name": "Verify Box", "port": 8099, "bind": "127.0.0.1", "user": "tester",
            "password": "hunter2-hunter2", "autostart": True, "collector": False})
        assert code == 200 and json.loads(body)["ok"], body[:200]

        deadline = time.time() + 60
        st = None
        while time.time() < deadline:
            time.sleep(1)
            st = json.loads(http(base + "/api/state")[1])
            if st["step"] == "done" and not st["busy"]:
                break
        assert st and st["step"] == "done" and not st["failed"], \
            "dry-run install did not finish: %r" % (st or {}).get("step")
        assert len(st["progress"]) == 3 and all(p["status"] == "ok" for p in st["progress"]), \
            "progress rows: %r" % st["progress"]
        assert st["addresses"] and st["url"].startswith("http://")
        assert re.search(r":8099$", st["url"]), "url must carry the chosen port"

        cfg = json.loads((sandbox / "config.json").read_text())
        assert cfg["name"] == "Verify Box" and cfg["port"] == 8099
        assert cfg["pass"].startswith("pbkdf2$"), "password must be stored hashed"
        assert "hunter2" not in json.dumps(cfg), "plaintext password leaked into config"
        assert "hunter2" not in st["log"], "plaintext password leaked into the log"

        units = (list(sandbox.glob("**/*.plist")) + list(sandbox.glob("**/*.service"))
                 + list(sandbox.glob("**/start-simpledash.cmd")))
        assert units, "dry run did not write a service definition"
        text = units[0].read_text()
        assert str(ROOT / "app.py") in text, "service file does not point at app.py"
        assert "app.log" in text, "service file has no log path"
        if units[0].suffix == ".plist":
            assert "KeepAlive" in text and "<true/>" in text, \
                "launchd job must restart the app"

        # uninstall path
        code, _, _ = http(base + "/api/mode", H, data={"view": "uninstall"})
        assert code == 200 and json.loads(http(base + "/api/state")[1])["step"] == "u-check"
        code, _, _ = http(base + "/api/uninstall", H, data={"purge": True})
        deadline = time.time() + 30
        step = "u-running"
        while time.time() < deadline and step != "u-done":
            time.sleep(0.7)
            step = json.loads(http(base + "/api/state")[1])["step"]
        assert step == "u-done", "uninstall did not finish: %r" % step
        assert not (sandbox / "config.json").exists(), "purge left config.json behind"
        return "intro -> deps -> setup -> running -> done, then removed"
    finally:
        stop(proc)
        if sandbox and sandbox.exists():
            shutil.rmtree(sandbox, ignore_errors=True)


@check("installer: wizard assets served, loopback only")
def _():
    port = free_port()
    proc, _ = server([PY, str(ROOT / "install.py"), "--dry-run", "--no-browser",
                      "--port", str(port)], port=port)
    try:
        base = "http://127.0.0.1:%d" % port
        for p, needle in (("/", "<div class=\"wrap\">"),
                          ("/wizard/wizard.css", "--sig"),
                          ("/wizard/wizard.js", "/api/state")):
            code, body, _ = http(base + p)
            assert code == 200, "%s -> %d" % (p, code)
            assert needle in body, "%s missing %r" % (p, needle)
        code, _, _ = http(base + "/wizard/../install.py")
        assert code == 404
        return "3 assets, traversal blocked"
    finally:
        stop(proc)


# ---------------------------------------------------------------- 7 assets

@check("assets: every referenced file exists")
def _():
    import re as _re
    html = (ROOT / "static/index.html").read_text()
    refs = _re.findall(r'(?:src|href)="(/[^"]+)"', html)
    miss = []
    for r in refs:
        if r.startswith("/static/"):
            f = ROOT / r.lstrip("/")
            if not f.exists():
                miss.append(r)
    assert not miss, "missing: %s" % miss
    wz = (ROOT / "wizard/index.html").read_text()
    for r in _re.findall(r'(?:src|href)="(/wizard/[^"]+)"', wz):
        assert (ROOT / r.lstrip("/")).exists(), "missing %s" % r
    js = (ROOT / "static/app.js").read_text()
    for api in ("/api/stats", "/api/services", "/api/sensors", "/api/service",
                "/api/term/open", "/api/term/output"):
        assert api in js, "frontend never calls %s" % api
    assert "/api/meta" in js or "/api/stats" in js
    wzjs = (ROOT / "wizard/wizard.js").read_text()
    assert "X-Wizard" in wzjs, \
        "the wizard posts without the CSRF header; every button would 403"
    for api in ("/api/state", "/api/step", "/api/install", "/api/uninstall", "/api/password"):
        assert api in wzjs, "wizard never calls %s" % api
    return "%d static refs, all present" % len(refs)


@check("assets: no leftover product naming")
def _():
    hits = []
    for f in list((ROOT / "static").rglob("*")) + list((ROOT / "wizard").rglob("*")) + \
             [ROOT / "app.py", ROOT / "install.py", ROOT / "platforms.py"]:
        if not f.is_file() or f.suffix in (".js", ".css") and "xterm" in f.name:
            continue
        try:
            t = f.read_text()
        except Exception:
            continue
        for bad in ("mac mini", "macdash", "Macdash", "MACDASH", "mac-mini"):
            if bad in t:
                hits.append("%s: %s" % (f.name, bad))
    assert not hits, "; ".join(hits)
    return "clean"


# ---------------------------------------------------------------- 8 release

@check("release: zip contents")
def _():
    sys.path.insert(0, str(ROOT))
    r = subprocess.run(["bash", str(ROOT / "make-release.sh"), "--check"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, (r.stdout + r.stderr)[-600:]
    zips = sorted((ROOT / "dist").glob("*.zip"))
    assert zips, "no zip produced"
    z = zips[-1]
    names = zipfile.ZipFile(str(z)).namelist()
    need = ["app.py", "platforms.py", "collector.py", "smcscan.c", "install.py",
            "uninstall.py", "README.md", "LICENSE", "wizard/index.html",
            "static/index.html", "static/app.js", "tests/verify.py"]
    base = names[0].split("/")[0] + "/"
    flat = [n[len(base):] for n in names]
    for f in need:
        assert f in flat, "release is missing %s" % f
    bad = [n for n in flat if any(x in n for x in
                                 (".git/", "__pycache__", "htpasswd", "simpledash-dry",
                                  ".DS_Store", "/smcscan")) or n.endswith("smcscan")]
    assert not bad, "release contains private junk: %s" % bad[:5]
    return "%d files, %d KB" % (len(names), z.stat().st_size // 1024)


# ---------------------------------------------------------------- report

def main():
    total = len(RESULTS)
    ok = sum(1 for r in RESULTS if r[0])
    print("\nverify: %d checks, %d passed, %d failed   (%s)" %
          (total, ok, total - ok, "quick" if QUICK else "full"))
    print("-" * 78)
    for good, name, detail, dt in RESULTS:
        mark = "PASS" if good else "FAIL"
        print("%s  %-46s %5.1fs  %s" % (mark, name, dt, detail[:120]))
    print("-" * 78)
    if ok != total:
        print("FAILED. Fix the checks above before shipping anything.")
        return 1
    print("all clear")
    return 0


if __name__ == "__main__":
    sys.exit(main())
