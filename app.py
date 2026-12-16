#!/usr/bin/env python3
"""Simple Server Dashboard - HTTP server for this machine's stats, services and shell.

Runs unprivileged on any port. Basic auth is built in, so there is no nginx to
install and nothing to run as root. The macOS collector daemon is optional: it
adds package watts, GPU utilisation and other users' sockets.

    python3 app.py                 # serve using ~/.simpledash/config.json
    python3 app.py --port 8080 --no-auth --bind 127.0.0.1
    python3 app.py --check         # print one stats snapshot and exit
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import platforms

VERSION = "1.0.1"
ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"

if sys.platform.startswith("win"):
    DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "simpledash"
else:
    DATA = Path(os.environ.get("SIMPLEDASH_DATA") or Path.home() / ".simpledash")

DEFAULTS = {
    "name": None,          # None = whatever this machine is called
    "port": 8080,
    "bind": "0.0.0.0",
    "user": "admin",
    "pass": "",            # pbkdf2$iterations$salt-hex$hash-hex
    "services": {},
    "ignore_ports": [],
    "terminal": True,
}

_terms = {}
_terms_lock = threading.Lock()
_conf = {"mtime": 0, "data": None}


# ---------------------------------------------------------------- config

def data_dir():
    return DATA


def config_path():
    return Path(os.environ.get("SIMPLEDASH_CONFIG") or DATA / "config.json")


def load_config():
    p = config_path()
    try:
        m = p.stat().st_mtime
        if _conf["mtime"] != m or _conf["data"] is None:
            cfg = json.loads(p.read_text())
            _conf["data"] = cfg
            _conf["mtime"] = m
        return _conf["data"]
    except Exception:
        return dict(DEFAULTS)


def cfg(key, default=None):
    if key in _over:
        return _over[key]
    v = load_config().get(key, DEFAULTS.get(key, default))
    return default if v is None else v


# ---------------------------------------------------------------- auth

def hash_password(password, iterations=200_000):
    salt = os.urandom(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return "pbkdf2$%d$%s$%s" % (iterations, salt.hex(), h.hex())


def check_password(password, stored):
    try:
        algo, iters, salt, want = stored.split("$")
        got = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iters))
        return algo == "pbkdf2" and hmac.compare_digest(got.hex(), want)
    except Exception:
        return False


# ---------------------------------------------------------------- helpers

def primary_ipv4():
    """Which local address reaches the outside world. UDP connect sends nothing."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def local_ip(handler):
    """The address this browser actually reached us on. primary_ipv4() guesses from the
    routing table, which picks the wrong interface on a multi-homed host (Ethernet on one
    subnet, Wi-Fi on another); the accepted socket knows."""
    try:
        return handler.connection.getsockname()[0]
    except Exception:
        return primary_ipv4()


def ipv4_all():
    """Every live non-loopback IPv4 right now, so the page prints the current address
    rather than a guess cached at boot."""
    out = []
    try:
        for name, addrs in psutil.net_if_addrs().items():
            for a in addrs:
                if a.family == socket.AF_INET and not a.address.startswith("127."):
                    out.append({"iface": name, "ip": a.address})
    except Exception:
        pass
    return out


def tail(path, max_bytes=180_000):
    try:
        st = os.stat(path)
        with open(path, "rb") as f:
            if st.st_size > max_bytes:
                f.seek(-max_bytes, os.SEEK_END)
            data = f.read()
        return {"path": path, "size": st.st_size, "mtime": st.st_mtime,
                "text": data.decode("utf-8", "replace")}
    except Exception as e:
        return {"path": path, "error": str(e), "text": ""}


def read_target(t):
    if t["kind"] == "journal":
        unit = t["unit"]
        if not shutil.which("journalctl"):
            return {"path": "journal:%s" % unit, "text": "journalctl not available here\n"}
        try:
            p = subprocess.run(["journalctl", "-u", unit, "-n", "400", "--no-pager",
                                "-o", "short-iso"], capture_output=True, text=True, timeout=10,
                               errors="replace")
            return {"path": "journal:%s" % unit, "text": p.stdout or p.stderr or "(empty)"}
        except Exception as e:
            return {"path": "journal:%s" % unit, "text": repr(e)}
    return tail(t["path"])


def shell_env():
    env = dict(os.environ)
    env.setdefault("TERM", "xterm-256color")
    return env


# ---------------------------------------------------------------- telemetry

_p = None


def plat():
    global _p
    if _p is None:
        _p = platforms.current()
    return _p


_live = {"cores": [], "percent": 0.0, "net": {}, "procs": {"cpu": [], "mem": []},
         "os": ""}
_over = {}
_prev_net = {}


def _net():
    now = time.time()
    addrs = psutil.net_if_addrs()
    io_c = psutil.net_io_counters(pernic=True)
    skip = ("lo", "loopback", "awdl", "llw", "anpi", "ap1", "gif", "stf", "utun",
            "bridge", "nan", "docker", "veth", "virbr")
    out = {}
    for name in addrs:
        if name.startswith(skip):
            continue
        v4 = [a.address for a in addrs[name] if a.family == socket.AF_INET]
        v6 = [a.address.split("%")[0] for a in addrs[name]
              if a.family == socket.AF_INET6 and not a.address.lower().startswith("fe80")]
        cur = io_c.get(name)
        if not cur:
            continue
        prev = _prev_net.get(name)
        dt = now - prev[2] if prev else 0
        rx_s = (cur.bytes_recv - prev[0]) / dt if prev and dt > 0 else 0
        tx_s = (cur.bytes_sent - prev[1]) / dt if prev and dt > 0 else 0
        _prev_net[name] = (cur.bytes_recv, cur.bytes_sent, now)
        if not v4 and not v6:
            continue
        out[name] = {"ipv4": v4, "ipv6": v6, "rx": cur.bytes_recv, "tx": cur.bytes_sent,
                     "rx_s": round(rx_s), "tx_s": round(tx_s)}
    return out


def sample_procs():
    """psutil's process cpu_percent is a delta between calls, so it needs a timer."""
    rows = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            rows.append((p.pid, (p.info["name"] or "?")[:24], p.cpu_percent(),
                         p.memory_percent(), p.memory_info().rss))
        except Exception:
            continue
    pack = lambda r: {"pid": r[0], "name": r[1], "cpu": round(r[2], 1),
                      "mem": round(r[3], 1), "rss": r[4]}
    _live["procs"] = {
        "cpu": [pack(r) for r in sorted(rows, key=lambda r: -r[2])[:5]],
        "mem": [pack(r) for r in sorted(rows, key=lambda r: -r[3])[:5]],
    }


def sampler():
    """Measure first, then sleep: the first page load a second after boot should
    already have a real reading instead of an empty core list."""
    psutil.cpu_percent(interval=None, percpu=True)
    _net()
    tick = 0
    while True:
        tick += 1
        try:
            c = psutil.cpu_percent(interval=None, percpu=True)
            _live["cores"] = c
            _live["percent"] = round(sum(c) / len(c), 1) if c else 0.0
            _live["net"] = _net()
            _live["os"] = plat().os_name()
            if tick % 3 == 0:
                sample_procs()
        except Exception:
            pass
        time.sleep(1)


def collector_age():
    if not hasattr(plat(), "METRICS"):
        return None
    try:
        return round(time.time() - plat().METRICS.stat().st_mtime)
    except Exception:
        return None


def snapshot():
    """Everything the home tab needs, assembled from the sampler's live values
    plus one direct psutil read. Called per poll; ~2 ms on a warm cache."""
    ps = psutil
    vm, sw = ps.virtual_memory(), ps.swap_memory()
    boot = ps.boot_time()
    try:
        load = list(os.getloadavg())
    except Exception:
        load = []
    freq = ps.cpu_freq()
    return {
        "ts": time.time(),
        "host": socket.gethostname(),
        "machine": cfg("name") or plat().machine_name(),
        "platform": plat().name,
        "ipv4": primary_ipv4(),
        "uptime_s": int(time.time() - boot),
        "boot": boot,
        "load": load,
        "cpu": {"percent": _live["percent"], "cores": _live["cores"],
                "count": ps.cpu_count(logical=True),
                "freq": getattr(freq, "current", None) if freq else None},
        "mem": {"total": vm.total, "used": vm.total - vm.available,
                "available": vm.available, "percent": vm.percent,
                "wired": getattr(vm, "wired", None), "active": getattr(vm, "active", None),
                "inactive": getattr(vm, "inactive", None),
                "compressed": getattr(vm, "compressed", None),
                "cached": getattr(vm, "cached", None),
                "swap_total": sw.total, "swap_used": sw.used},
        "sys": {"os": _live["os"] or plat().os_name(), "build": plat().build(),
                "cpu": plat().cpu_name(), "kernel": plat().kernel()},
        "disks": plat().disks(),
        "net": _live["net"] or _net(),
        "procs": _live["procs"],
        "gpu": plat().gpu(),
        "power": plat().power(),
        "sensors": plat().sensors(),
        "collector_age": collector_age(),
    }


# ---------------------------------------------------------------- services

NOISE = ("chrome", "google", "safari", "firefox", "msedge", "reportd", "rapportd",
         "controlce", "launchd", "kdc", "io.tailscale", "identitys", "svchost",
         "dns-sd", "systemd-resolve", "systemd-resolved", "avahi-daemon", "cupsd",
         "mdns", "ssh-agent", "spoolsv", "llw", "sharingd")


def isl(p):
    return (p.get("addr") or "").strip("[]").lower().startswith("fe80")


def services(host=None):
    conf = load_config()
    svcs = conf.get("services") or {}
    ignore = set(conf.get("ignore_ports") or [])
    ignore.add(int(conf.get("port") or 8080))
    noise = list(NOISE)
    rows = []
    for L in plat().listeners():
        port = L.get("port")
        if not port or port in ignore:
            continue
        if (L.get("process") or "").lower().startswith(tuple(noise)):
            continue
        rows.append(L)

    by_key = {}
    for L in rows:
        key = None
        for k, v in svcs.items():
            if L["port"] in (v.get("ports") or []):
                key = k
                break
        key = key or "port-%d" % L["port"]
        row = by_key.setdefault(key, {
            "key": key,
            "title": ((svcs.get(key) or {}).get("title")) or (L.get("process") or "unknown"),
            "link": None, "loopback_only": True, "ports": [],
            "logs": bool((svcs.get(key) or {}).get("logs")),
            "notes": (svcs.get(key) or {}).get("note"),
        })
        row["ports"].append(L)
        if not (str(L.get("addr", "")).startswith("127.") or L.get("addr") in ("::1", "[::1]")):
            row["loopback_only"] = False

    host = host or primary_ipv4()
    for r in by_key.values():
        # one link-local row per port is noise; keep it only when it is all we have
        real, have = [], set()
        for p in r["ports"]:
            if not isl(p):
                real.append(p)
                have.add(p["port"])
        for p in r["ports"]:
            if isl(p) and p["port"] not in have:
                real.append(p)
                have.add(p["port"])
        r["ports"] = sorted(real, key=lambda x: (x["family"], x["addr"], x["port"]))
        tmpl = (svcs.get(r["key"]) or {}).get("url")
        if tmpl:
            r["link"] = tmpl.replace("{host}", host)
    return sorted(by_key.values(), key=lambda r: (r["title"] or "").lower())


def service_log(key):
    svc = (load_config().get("services") or {}).get(key)
    if not svc:
        return {"files": [], "current": None, "past": []}
    targets = plat().log_targets(svc.get("logs") or [])
    files = [t["path"] for t in targets if t["kind"] == "file"]
    files.sort(key=lambda f: os.path.getmtime(f), reverse=True)
    others = ["journal:%s" % t["unit"] for t in targets if t["kind"] == "journal"]
    ordered = files + others
    return {"key": key, "title": svc.get("title", key),
            "current": ordered[0] if ordered else None,
            "past": ordered[1:], "files": ordered, "targets": targets}


# ---------------------------------------------------------------- http

class H(BaseHTTPRequestHandler):
    server_version = "SimpleServerDashboard/" + VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _file(self, path, ctype):
        try:
            path = path.resolve()
            if not str(path).startswith(str(STATIC.resolve())) or not path.is_file():
                raise FileNotFoundError
            data = path.read_bytes()
        except Exception:
            return self._send(404, {"error": "not found"})
        self._send(200, data, ctype)

    def _authorized(self):
        if not cfg("pass"):
            return True
        got = self.headers.get("Authorization") or ""
        try:
            scheme, b64 = got.split(" ", 1)
            user, _, pw = base64.b64decode(b64).decode("utf-8").partition(":")
        except Exception:
            return False
        ok_user = hmac.compare_digest(user, cfg("user") or "admin")
        ok_pass = check_password(pw, cfg("pass"))
        if not (ok_user and ok_pass):
            time.sleep(0.25)
        return ok_user and ok_pass

    def _challenge(self):
        realm = (cfg("name") or plat().machine_name()).replace('"', "")
        self._send(401, {"error": "auth required"},
                   extra={"WWW-Authenticate": 'Basic realm="%s"' % realm})

    def do_GET(self):
        if not self._authorized():
            return self._challenge()
        u = urllib.parse.urlparse(self.path)
        p, q = u.path, urllib.parse.parse_qs(u.query)
        if p in ("/", "/index.html"):
            return self._file(STATIC / "index.html", "text/html; charset=utf-8")
        if p.startswith("/static/"):
            name = urllib.parse.unquote(p[len("/static/"):])
            if "/" in name or "\\" in name or name.startswith("."):
                return self._send(404, {"error": "nope"})
            ctype = {".js": "application/javascript; charset=utf-8",
                     ".css": "text/css; charset=utf-8",
                     ".html": "text/html; charset=utf-8",
                     ".svg": "image/svg+xml", ".woff2": "font/woff2",
                     ".png": "image/png", ".ico": "image/x-icon"}.get(
                         Path(name).suffix, "application/octet-stream")
            return self._file(STATIC / name, ctype)
        if p == "/api/meta":
            return self._send(200, {"name": cfg("name") or plat().machine_name(),
                                    "platform": plat().label, "version": VERSION,
                                    "port": cfg("port"), "terminal": bool(cfg("terminal"))})
        if p == "/api/stats":
            d = snapshot()
            d["ipv4"] = local_ip(self)
            d["ipv4_all"] = ipv4_all()
            return self._send(200, d)
        if p == "/api/sensors":
            return self._send(200, {"temps": plat().all_sensors(), "ts": time.time()})
        if p == "/api/services":
            return self._send(200, {"services": services(local_ip(self)),
                                    "desired": load_config().get("desired") or {}})
        if p == "/api/service":
            key = (q.get("key") or [""])[0]
            info = service_log(key)
            want = (q.get("file") or [""])[0] or info.get("current")
            info["log"] = None
            if want:
                if want.startswith("journal:"):
                    info["log"] = read_target({"kind": "journal", "unit": want[8:]})
                else:
                    info["log"] = read_target({"kind": "file", "path": want})
            return self._send(200, info)
        if p == "/api/term/output":
            sid = (q.get("id") or [""])[0]
            try:
                off = int((q.get("offset") or ["0"])[0] or 0)
            except ValueError:
                off = 0
            with _terms_lock:
                t = _terms.get(sid)
            if not t:
                return self._send(404, {"error": "no session"})
            data, newoff = t.output(off)
            return self._send(200, {"data": data.decode("utf-8", "replace"),
                                    "offset": newoff, "alive": t.alive})
        return self._send(404, {"error": "not found"})

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        if not self._authorized():
            return self._challenge()
        p = urllib.parse.urlparse(self.path).path
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                body = {}
        except Exception:
            body = {}
        if not cfg("terminal") and p.startswith("/api/term"):
            return self._send(403, {"error": "terminal disabled in config"})
        if p == "/api/term/open":
            with _terms_lock:
                for k in [k for k, v in _terms.items() if not v.alive]:
                    _terms.pop(k, None)
                t = plat().new_term()
                sid = uuid.uuid4().hex
                _terms[sid] = t
            return self._send(200, {"id": sid})
        if p in ("/api/term/input", "/api/term/resize", "/api/term/close"):
            with _terms_lock:
                t = _terms.get(body.get("id", ""))
            if not t:
                return self._send(404, {"error": "no session"})
            if p.endswith("input"):
                t.write(body.get("data", ""))
            elif p.endswith("resize"):
                try:
                    t.resize(int(body.get("rows") or 24), int(body.get("cols") or 80))
                except Exception:
                    pass
            else:
                t.close()
                with _terms_lock:
                    _terms.pop(body.get("id", ""), None)
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "not found"})


def reaper():
    """A terminal tab that is closed without a beacon would keep a shell alive."""
    while True:
        time.sleep(60)
        now = time.time()
        with _terms_lock:
            for sid, t in list(_terms.items()):
                if not t.alive or now - t.last > 300:
                    t.close()
                    _terms.pop(sid, None)


class Srv(ThreadingHTTPServer):
    """TCPServer.server_bind() reverse-resolves the bind address, which stalls for
    seconds when the LAN resolver is slow. Nothing here reads server_name."""

    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self):
        import socketserver
        socketserver.TCPServer.server_bind(self)
        self.server_name = "localhost"
        self.server_port = self.server_address[1]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Simple Server Dashboard")
    ap.add_argument("--port", type=int)
    ap.add_argument("--bind")
    ap.add_argument("--no-auth", action="store_true")
    ap.add_argument("--check", action="store_true", help="print one snapshot and exit")
    ap.add_argument("--version", action="version", version=VERSION)
    a = ap.parse_args(argv)

    if a.port:
        _over["port"] = a.port
    if a.bind:
        _over["bind"] = a.bind
    if a.no_auth:
        _over["pass"] = ""

    if a.check:
        print(json.dumps(snapshot(), indent=1, default=str))
        return 0

    port = int(cfg("port", 8080))
    bind = str(cfg("bind", "0.0.0.0"))
    if bind not in ("127.0.0.1", "localhost", "::1") and not cfg("pass"):
        print("refusing to serve without a password on %s; use --bind 127.0.0.1" % bind,
              file=sys.stderr)
        return 2

    threading.Thread(target=sampler, daemon=True).start()
    threading.Thread(target=reaper, daemon=True).start()
    srv = Srv((bind, port), H)
    name = cfg("name") or plat().machine_name()
    print("%s - %s on http://%s:%d" % (name, plat().label, bind, port), flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
