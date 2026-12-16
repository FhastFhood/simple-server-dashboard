#!/usr/bin/env python3
"""Simple Server Dashboard - interactive installer.

    python3 install.py            # wizard on 127.0.0.1, opens a browser
    python3 install.py --dry-run   # same wizard, writes nothing outside its sandbox
    python3 install.py --uninstall # remove the services and the login item

The wizard is served from wizard/ on loopback only. Every action prints the exact
command it runs and its output, so nothing happens silently.

No third-party imports here on purpose: psutil is the thing being installed, so
this file has to run before it exists.
"""
import argparse
import hashlib
import json
import os
import platform
import random
import re
import shutil
import socket
import string
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WIZARD = ROOT / "wizard"
APP = ROOT / "app.py"
VERSION = "1.0.1"
IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
PLAT = "macos" if IS_MAC else "windows" if IS_WIN else "linux"

if IS_WIN:
    DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "simpledash"
else:
    DATA = Path(os.environ.get("SIMPLEDASH_DATA") or Path.home() / ".simpledash")

VENV = DATA / "runtime" / "venv"
PY = VENV / ("Scripts/python.exe" if IS_WIN else "bin/python")
LOGS = DATA / "logs"
LABEL_AGENT = "com.simpledash.agent"
SYSTEMD = Path.home() / ".config/systemd/user/simpledash.service"
PLIST = Path.home() / ("Library/LaunchAgents/%s.plist" % LABEL_AGENT)
TASK = "SimpleServerDashboard"
DRY = False


# ---------------------------------------------------------------- logging

class Log:
    def __init__(self):
        self.lines = []
        self.lock = threading.Lock()

    def add(self, text="", level=""):
        """One line per call, timestamped. Levels are only for the human eye;
        the wizard shows the raw text verbatim."""
        with self.lock:
            ts = time.strftime("%H:%M:%S")
            for ln in str(text).splitlines() or [""]:
                tag = {"ok": "  [ok]", "bad": "  [fail]"}.get(level, "")
                self.lines.append("%s  %s%s" % (ts, ln, tag))
            del self.lines[:-900]

    def text(self, limit=60_000):
        with self.lock:
            return "\n".join(self.lines)[-limit:]


LOG = Log()


def step(title, cmd=None):
    LOG.add("")
    LOG.add("== %s" % title)
    if cmd:
        LOG.add("   $ %s" % cmd)


# ---------------------------------------------------------------- process

def clean_env():
    """Drop PYTHONPATH/PYTHONHOME: a launcher that inherited a virtualenv makes the
    installed package invisible to the service, which is the classic launchd failure."""
    env = os.environ.copy()
    for k in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"):
        env.pop(k, None)
    env["PYTHONUNBUFFERED"] = "1"
    if IS_MAC:
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    return env


def run(cmd, timeout=300, cwd=None, quiet=False):
    """Run argv, log the exact command and its output. Returns (rc, stdout)."""
    printable = " ".join(str(c) if " " not in str(c) else '"%s"' % c for c in cmd)
    if not quiet:
        LOG.add("   $ %s" % printable)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           cwd=cwd, env=clean_env(), errors="replace")
    except FileNotFoundError:
        LOG.add("   not found: %s" % cmd[0], "bad")
        return 127, ""
    except subprocess.TimeoutExpired:
        LOG.add("   timed out after %ss" % timeout, "bad")
        return 124, ""
    out = (p.stdout or "") + (p.stderr or "")
    for ln in out.strip().splitlines()[-40:]:
        LOG.add("   " + ln)
    return p.returncode, out


def probe(cmd, timeout=10):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           env=clean_env(), errors="replace")
        return p.returncode == 0, (p.stdout or "").strip()
    except Exception:
        return False, ""


# ---------------------------------------------------------------- detection

_HOST = {}


def device_info():
    """Cached: the macOS probe shells out to system_profiler, which costs ~200 ms.
    Called on every poll, so it is read once per run."""
    if _HOST:
        return _HOST
    _HOST.update(_probe_device())
    return _HOST


def _probe_device():
    name = platform.node()
    osname = "%s %s" % (platform.system(), platform.release())
    cpu = platform.processor() or platform.machine()
    if IS_MAC:
        ok, out = probe(["system_profiler", "SPHardwareDataType", "-detailLevel", "mini"], 25)
        model = chip = ""
        for line in out.splitlines():
            k, _, v = line.partition(":")
            if k.strip() == "Model Name":
                model = v.strip()
            elif k.strip() == "Chip":
                chip = v.strip()
        if model:
            name = "%s · %s" % (model, chip) if chip and chip not in model else model
        ok, out = probe(["sw_vers", "-productVersion"])
        osname = "macOS %s" % out if out else osname
        ok, out = probe(["sysctl", "-n", "machdep.cpu.brand_string"])
        cpu = out or cpu
    elif IS_WIN:
        ok, out = probe(["powershell", "-NoProfile", "-Command",
                         "(Get-CimInstance Win32_ComputerSystem).Model"])
        model = out.strip()
        if model and model.lower() not in ("system product name", "to be filled by o.e.m."):
            name = model
        ok, out = probe(["powershell", "-NoProfile", "-Command",
                         "(Get-CimInstance Win32_OperatingSystem).Caption"])
        if out:
            osname = out.replace("Microsoft ", "").strip()
        ok, out = probe(["powershell", "-NoProfile", "-Command",
                         "(Get-CimInstance Win32_Processor).Name"])
        cpu = out.strip() or cpu
    else:
        try:
            model = Path("/sys/class/dmi/id/product_name").read_text().strip()
            if model and model.lower() not in ("system product name", "to be filled by o.e.m.",
                                               "default string"):
                name = model
        except Exception:
            pass
        try:
            release = Path("/etc/os-release").read_text()
            m = re.search(r'^PRETTY_NAME="?([^"\n]+)', release, re.M)
            if m:
                osname = m.group(1)
        except Exception:
            pass
        try:
            m = re.search(r"^model name\s*:\s*(.+)$", Path("/proc/cpuinfo").read_text(), re.M)
            cpu = m.group(1).strip() if m else cpu
        except Exception:
            pass
    return {"machine": name.strip() or socket.gethostname(), "os": osname,
            "cpu": cpu.strip(), "hostname": socket.gethostname(), "platform": PLAT,
            "arch": platform.machine(), "python": platform.python_version(),
            "data_dir": str(DATA), "venv": str(VENV), "root": str(ROOT),
            "ipv4": primary_ipv4()}


def primary_ipv4():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def port_free(port, host="0.0.0.0"):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
        s.close()
        return True
    except OSError:
        return False


def addresses():
    """Every non-loopback IPv4 this page could be reached on.
    psutil gives the full list once it is installed; before that the routing-table
    guess is still correct for the primary interface, just less complete."""
    out = []
    try:
        import psutil
        for name, addrs in psutil.net_if_addrs().items():
            if name.startswith(("lo", "Loopback", "utun", "tun", "docker", "veth", "br-",
                                "awdl", "llw", "anpi", "gif", "stf")):
                continue
            for a in addrs:
                if a.family == socket.AF_INET and not a.address.startswith("127."):
                    note = ""
                    if IS_MAC:
                        note = {"en0": "Wi-Fi or Ethernet", "en1": "second interface"}.get(name, "")
                    out.append({"name": name, "ip": a.address, "note": note})
    except Exception:
        out.append({"name": "primary", "ip": primary_ipv4(), "note": "default route"})
    seen, uniq = set(), []
    for a in out:
        if a["ip"] in seen:
            continue
        seen.add(a["ip"])
        uniq.append(a)
    if not uniq:
        uniq.append({"name": "loopback", "ip": "127.0.0.1", "note": "this machine only"})
    if IS_MAC:
        host = socket.gethostname()
        if not host.endswith(".local"):
            host += ".local"
        uniq.append({"name": "mDNS", "ip": host, "note": "works on any interface"})
    return uniq


def gen_password(n=4):
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "-".join("".join(random.choice(alphabet) for _ in range(n)) for _ in range(3))


# ---------------------------------------------------------------- dependencies

def venv_cmd():
    """The manual command that does exactly what Install does: a private env, then psutil.
    A --user install into the system Python would leave the service importing it from
    whichever interpreter happens to be first on PATH."""
    return '"%s" -m venv "%s" && "%s" -m pip install psutil' % (sys.executable, VENV, PY)


def dep_list():
    host = device_info()
    venv_ok, venv_ver = (PY.exists(), "")
    found, how = probe_psutil()
    return [
        {"id": "python", "title": "Python 3.9+", "kind": "python", "optional": False,
         "why": "the dashboard is a Python program and this installer is running on it",
         "ok": sys.version_info >= (3, 9), "found": "using %s" % host["python"],
         "manual": "install Python 3.9+ from python.org, then run this installer again"},
        {"id": "psutil", "title": "psutil", "kind": "pip", "optional": False,
         "why": "reads cpu load, memory, disks, network and processes on every OS",
         "ok": found, "found": how if found else "",
         "manual": venv_cmd()},
    ]


def probe_psutil():
    """Check the private venv first, then whatever interpreter is running this."""
    for py, label in ((PY, "private env at %s" % VENV), (Path(sys.executable), "system python")):
        if not py.exists():
            continue
        ok, out = probe([str(py), "-c",
                         "import psutil,sys;print(psutil.__version__)"])
        if ok and out:
            return True, "psutil %s in %s" % (out.splitlines()[0], label)
    return False, ""


def ensure_venv():
    if PY.exists():
        LOG.add("   virtualenv already present: %s" % VENV)
        return True
    step("create a private virtual environment")
    LOG.add("   this keeps psutil out of your system Python; about 15 MB on disk")
    VENV.parent.mkdir(parents=True, exist_ok=True)
    rc, out = run([sys.executable, "-m", "venv", str(VENV)], timeout=180)
    if rc != 0 or not PY.exists():
        LOG.add("   venv creation failed; falling back to --user install", "bad")
        return False
    return True


def install_psutil():
    """Install into the venv so the service sees it regardless of the login shell's
    PYTHONPATH. Falls back to --user and prints the manual command if both fail."""
    rc = None
    if ensure_venv():
        step("install psutil into the private environment")
        rc, out = run([str(PY), "-m", "pip", "install", "--disable-pip-version-check",
                       "--no-input", "psutil"], timeout=420)
        if rc == 0:
            LOG.add("   psutil installed", "ok")
            return True
        LOG.add("   private env install failed (rc=%s)" % rc, "bad")
    step("install psutil for the current interpreter")
    rc, out = run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                   "--no-input", "--user", "psutil"], timeout=420)
    if rc == 0:
        LOG.add("   psutil installed for the current user", "ok")
        return True
    LOG.add("   both installs failed. Run this yourself, then press 'I did it myself':", "bad")
    LOG.add("   " + venv_cmd())
    return False


# ---------------------------------------------------------------- config

def http_app_python():
    """Interpreter the service should use: the venv if it has psutil, else this one."""
    for py in (PY, Path(sys.executable)):
        if py.exists():
            ok, _ = probe([str(py), "-c", "import psutil"])
            if ok:
                return str(py)
    return sys.executable


def write_config(cfg):
    step("write config.json")
    p = Path(cfg["_path"])
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {k: v for k, v in cfg.items() if not k.startswith("_")}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    os.replace(tmp, p)
    LOG.add("   name=%s port=%s bind=%s user=%s terminal=%s"
            % (data["name"], data["port"], data["bind"], data["user"], data["terminal"]))
    LOG.add("   password stored as a pbkdf2 hash, file mode 600", "ok")
    return True


def hash_password(password, iterations=200_000):
    salt = os.urandom(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return "pbkdf2$%d$%s$%s" % (iterations, salt.hex(), h.hex())


# ---------------------------------------------------------------- autostart

def plist_xml(python, logdir):
    return """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>%(label)s</string>
  <key>ProgramArguments</key>
  <array><string>%(python)s</string><string>%(app)s</string></array>
  <key>WorkingDirectory</key><string>%(root)s</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>%(logdir)s/app.log</string>
  <key>StandardErrorPath</key><string>%(logdir)s/app.err.log</string>
  <key>ProcessType</key><string>Background</string>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
</dict>
</plist>
""" % {"label": LABEL_AGENT, "python": python, "app": APP, "root": ROOT, "logdir": logdir}


def systemd_unit(python, logdir):
    return """[Unit]
Description=Simple Server Dashboard
After=network-online.target

[Service]
Type=simple
WorkingDirectory=%(root)s
ExecStart=%(python)s %(app)s
Restart=always
RestartSec=3
StandardOutput=append:%(logdir)s/app.log
StandardError=append:%(logdir)s/app.err.log

[Install]
WantedBy=default.target
""" % {"python": python, "app": APP, "root": ROOT, "logdir": logdir}


def windows_launcher(python, logdir):
    return "\r\n".join([
        "@echo off",
        'cd /d "%s"' % ROOT,
        '"%s" "%s" > "%s\\app.log" 2>&1' % (win_pythonw(python), APP, logdir),
    ]) + "\r\n"


def win_pythonw(python):
    pw = str(Path(python).with_name("pythonw.exe"))
    return pw if Path(pw).exists() else python


def install_autostart(python):
    LOGS.mkdir(parents=True, exist_ok=True)
    if IS_MAC:
        step("write the login item")
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        PLIST.write_text(plist_xml(python, LOGS))
        LOG.add("   %s" % PLIST)
        if DRY:
            LOG.add("   [dry run] launchctl not called", "sig")
            return True
        rc, _ = run(["launchctl", "bootout", "gui/%d/%s" % (os.getuid(), LABEL_AGENT)],
                    quiet=True)
        rc, _ = run(["launchctl", "bootstrap", "gui/%d" % os.getuid(), str(PLIST)], timeout=30)
        if rc != 0:
            LOG.add("   bootstrap returned %s; trying load" % rc, "sig")
            run(["launchctl", "load", "-w", str(PLIST)], timeout=30)
        LOG.add("   launchd agent loaded", "ok")
        return True
    if IS_WIN:
        step("register the login task")
        cmd_file = DATA / "start-simpledash.cmd"
        cmd_file.write_text(windows_launcher(python, LOGS))
        if DRY:
            LOG.add("   [dry run] schtasks not called", "sig")
            return True
        rc, out = run(["schtasks", "/Create", "/F", "/SC", "ONLOGON", "/TN", TASK,
                       "/TR", '"%s"' % cmd_file], timeout=60)
        if rc != 0:
            LOG.add("   schtasks failed; falling back to the Startup folder", "bad")
            startup = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup"
            if startup.is_dir():
                (startup / "SimpleServerDashboard.cmd").write_text(windows_launcher(python, LOGS))
                LOG.add("   wrote %s" % (startup / "SimpleServerDashboard.cmd"), "ok")
                return True
            return False
        LOG.add("   scheduled task created", "ok")
        return True
    step("write the systemd user unit")
    SYSTEMD.parent.mkdir(parents=True, exist_ok=True)
    SYSTEMD.write_text(systemd_unit(python, LOGS))
    LOG.add("   %s" % SYSTEMD)
    if DRY:
        LOG.add("   [dry run] systemctl not called", "sig")
        return True
    rc, out = run(["systemctl", "--user", "daemon-reload"], timeout=30)
    if rc != 0:
        LOG.add("   systemd --user is not available here; use the start command instead", "bad")
        return False
    rc, _ = run(["systemctl", "--user", "enable", "--now", "simpledash.service"], timeout=60)
    LOG.add("   unit enabled and started" if rc == 0 else "   enable failed", "ok" if rc == 0 else "bad")
    return rc == 0


def start_detached(python):
    LOGS.mkdir(parents=True, exist_ok=True)
    step("start the dashboard")
    out = open(LOGS / "app.log", "ab")
    kw = {"stdout": out, "stderr": subprocess.STDOUT, "cwd": str(ROOT), "env": clean_env(),
          "stdin": subprocess.DEVNULL}
    if IS_WIN:
        kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen([python, str(APP)], **kw)
    LOG.add("   pid %d" % p.pid, "ok")
    return p.pid


def wait_http(port, timeout=25):
    import http.client
    end = time.time() + timeout
    step("verify it answers on http://127.0.0.1:%d/" % port)
    while time.time() < end:
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            c.request("GET", "/api/meta")
            r = c.getresponse()
            body = r.read(400).decode("utf-8", "replace")
            if r.status in (200, 401):
                LOG.add("   HTTP %d, %s" % (r.status, body[:120]), "ok")
                return True
        except Exception as e:
            last = e
            time.sleep(0.6)
    LOG.add("   no answer on port %d within %ss" % (port, timeout), "bad")
    LOG.add("   check %s" % (LOGS / "app.err.log"))
    return False


# ---------------------------------------------------------------- uninstall

def autostart_found():
    if IS_MAC:
        return PLIST.exists()
    if IS_WIN:
        rc, out = probe(["schtasks", "/Query", "/TN", TASK])
        return rc == 0
    return SYSTEMD.exists()


def uninstall_items():
    items = [{"title": "login item / service", "path": str(
        PLIST if IS_MAC else SYSTEMD if not IS_WIN else "Task Scheduler: " + TASK),
        "found": autostart_found()}]
    items.append({"title": "config.json", "path": str(DATA / "config.json"),
                  "found": (DATA / "config.json").exists()})
    items.append({"title": "private virtual environment", "path": str(VENV),
                  "found": VENV.exists()})
    if IS_MAC:
        items.append({"title": "collector daemon", "path":
                      "/Library/LaunchDaemons/com.simpledash.collector.plist",
                      "found": Path("/Library/LaunchDaemons/com.simpledash.collector.plist").exists()})
    return items


def uninstall(purge):
    step("stop the dashboard")
    if DRY:
        LOG.add("   [dry run] no service manager is called; the sandbox is still cleaned",
                "sig")
    elif IS_MAC:
        run(["launchctl", "bootout", "gui/%d/%s" % (os.getuid(), LABEL_AGENT)], timeout=30)
        if PLIST.exists():
            PLIST.unlink()
            LOG.add("   removed %s" % PLIST, "ok")
    elif IS_WIN:
        run(["schtasks", "/Delete", "/F", "/TN", TASK], timeout=60)
        startup = Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup/SimpleServerDashboard.cmd"
        if startup.exists():
            startup.unlink()
            LOG.add("   removed %s" % startup, "ok")
    else:
        run(["systemctl", "--user", "disable", "--now", "simpledash.service"], timeout=60)
        if SYSTEMD.exists():
            SYSTEMD.unlink()
        run(["systemctl", "--user", "daemon-reload"], timeout=30)
        LOG.add("   unit removed", "ok")
    LOG.add("   login item removed" if not DRY else "   [dry run] login item untouched",
            "ok" if not DRY else "sig")

    if Path("/Library/LaunchDaemons/com.simpledash.collector.plist").exists():
        step("remove the collector daemon (needs sudo)")
        LOG.add("   run this once in Terminal:", "sig")
        LOG.add("   sudo launchctl bootout system/com.simpledash.collector && "
                "sudo rm /Library/LaunchDaemons/com.simpledash.collector.plist")

    if purge:
        step("delete config and the private environment")
        for p in (DATA / "config.json", DATA / "runtime", DATA / "logs",
                  DATA / "start-simpledash.cmd", DATA / "install-collector.sh"):
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            elif p.exists():
                try:
                    p.unlink()
                except Exception:
                    pass
        try:
            if DATA.is_dir() and not any(DATA.iterdir()):
                DATA.rmdir()
        except Exception:
            pass
        LOG.add("   %s removed" % DATA, "ok")
    else:
        LOG.add("   config and virtualenv kept (tick the box to delete them)", "sig")
    LOG.add("")
    LOG.add("Done. The source folder is untouched: %s" % ROOT, "ok")


# ---------------------------------------------------------------- collector

def collector_command():
    if not IS_MAC:
        return None
    script = DATA / "install-collector.sh"
    plist = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.simpledash.collector</string>
  <key>ProgramArguments</key><array><string>%(python)s</string><string>%(py)s</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>/var/log/simpledash.collector.log</string>
  <key>StandardErrorPath</key><string>/var/log/simpledash.collector.err.log</string>
</dict></plist>
""" % {"python": http_app_python(), "py": ROOT / "collector.py"}
    body = """#!/bin/bash
# Adds the optional sampler: package watts, GPU counters, every process's sockets.
# It is the only part of this app that runs as root, and only reads.
set -e
cat > /Library/LaunchDaemons/com.simpledash.collector.plist <<'PLIST'
%s
PLIST
chown root:wheel /Library/LaunchDaemons/com.simpledash.collector.plist
chmod 644 /Library/LaunchDaemons/com.simpledash.collector.plist
launchctl bootout system/com.simpledash.collector 2>/dev/null || true
launchctl bootstrap system /Library/LaunchDaemons/com.simpledash.collector.plist
echo "collector running; the dashboard fills in power and GPU within 10 s"
""" % plist
    try:
        DATA.mkdir(parents=True, exist_ok=True)  # uninstall purges it; the done page still asks
        script.write_text(body)
        script.chmod(0o755)
        return "sudo bash %s" % script
    except Exception as e:
        LOG.add("could not write the collector helper: %r" % (e,), "bad")
        return None


# ---------------------------------------------------------------- state

class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.view = "install"
        self.step = "intro"
        self.busy = False
        self.failed = False
        self.progress = []
        self.progress_title = ""
        self.setup = None
        self.port = None
        self.password = ""

    def set(self, **kw):
        with self.lock:
            for k, v in kw.items():
                setattr(self, k, v)

    def as_dict(self):
        with self.lock:
            return {"view": self.view, "step": self.step, "busy": self.busy,
                    "failed": self.failed, "progress": list(self.progress),
                    "progress_title": self.progress_title, "port": self.port}


ST = State()


def state_payload():
    host = device_info()
    deps = dep_list()
    free = [p for p in (8080, 8081, 8443, 9080, 3000, 5000) if port_free(p)]
    cfgp = DATA / "config.json"
    installed = cfgp.exists() and autostart_found()

    port = ST.port or (int(json.loads(cfgp.read_text()).get("port") or 8080) if cfgp.exists() else 0)
    if not port:
        port = free[0] if free else 8080
    host_ip = primary_ipv4()
    url = "http://%s:%d" % (host_ip, port)
    s = ST.as_dict()
    if not ST.password:
        ST.set(password=gen_password())
    s.update({
        "version": VERSION, "dry_run": DRY, "host": host, "deps": deps,
        "free_ports": free[:4],
        "setup_default": {"name": host["machine"],
                          "port": port,
                          "bind": "0.0.0.0",
                          "user": (os.environ.get("USER") or os.environ.get("USERNAME") or "admin").lower()[:20],
                          "password": ST.password},
        "log": LOG.text(),
        "addresses": addresses(), "url": url,
        "collector_command": collector_command() if IS_MAC else None,
        "uninstall_hint": "python3 uninstall.py",
        "uninstall_items": uninstall_items(),
        "installed": installed,
    })
    if ST.setup:
        s["setup_default"].update({k: v for k, v in ST.setup.items() if k != "password"})
    return s


def worker(title, fn):
    def go():
        LOG.add("")
        LOG.add("### %s" % title)
        t0 = time.time()
        try:
            fn()
        except Exception as e:
            LOG.add("unhandled: %r" % (e,), "bad")
        LOG.add("### %s finished in %.1fs" % (title, time.time() - t0))
        ST.set(busy=False)
    ST.set(busy=True, failed=False)
    threading.Thread(target=go, daemon=True).start()


# ---------------------------------------------------------------- install flow

def do_install(body):
    name = str(body.get("name") or "").strip()[:60]
    port = int(body.get("port") or 0)
    bind = str(body.get("bind") or "0.0.0.0")
    user = str(body.get("user") or "").strip()[:32]
    pw = str(body.get("password") or "")
    if not name or not user or not pw:
        return False, "name, user and password are required"
    if not 1024 <= port <= 65535:
        return False, "port must be between 1024 and 65535"
    own = False
    try:
        own = int(json.loads((DATA / "config.json").read_text()).get("port") or 0) == port
    except Exception:
        own = False
    if not own and not port_free(port):
        return False, "port %d is already in use by something else" % port
    ST.set(setup={"name": name, "port": port, "bind": bind, "user": user,
                  "password": pw, "autostart": bool(body.get("autostart")),
                  "collector": bool(body.get("collector"))}, port=port)

    steps = [{"title": "config.json written", "status": "idle", "ms": None, "command": ""},
             {"title": "login item / service installed", "status": "idle", "ms": None, "command": ""},
             {"title": "dashboard answering on port %d" % port, "status": "idle", "ms": None, "command": ""}]
    ST.set(progress=steps, progress_title="Writing config", step="running")

    def go():
        t0 = time.time()
        ST.progress[0].update(status="run")
        write_config({"_path": str(DATA / "config.json"), "name": name, "port": port,
                      "bind": bind, "user": user, "pass": hash_password(pw),
                      "terminal": True, "services": {}, "ignore_ports": [], "desired": {}})
        ST.progress[0].update(status="ok", ms=int((time.time() - t0) * 1000))

        ST.set(progress_title="Installing the login item")
        t1 = time.time()
        ST.progress[1].update(status="run")
        python = http_app_python()
        if body.get("autostart"):
            ok = install_autostart(python)
        elif DRY:
            LOG.add("   [dry run] not starting anything", "sig")
            ok = True
        else:
            LOG.add("   autostart not selected; starting it once instead", "sig")
            start_detached(python)
            ok = True
        ST.progress[1].update(status="ok" if ok else "bad",
                              ms=int((time.time() - t1) * 1000))

        ST.set(progress_title="Checking it answers")
        t2 = time.time()
        ST.progress[2].update(status="run")
        if DRY:
            LOG.add("   [dry run] skipping the live check", "sig")
            ok = True
        else:
            # launchd/systemd may need a second; wait_http polls for 25 s
            ok = wait_http(port)
        ST.progress[2].update(status="ok" if ok else "bad",
                              ms=int((time.time() - t2) * 1000))
        ST.set(failed=not ok, step="done" if ok else "running")
        if ok:
            LOG.add("")
            LOG.add("Open %s" % ("http://%s:%d" % (primary_ipv4(), port)), "ok")

    worker("install", go)
    return True, None


# ---------------------------------------------------------------- http

class H(BaseHTTPRequestHandler):
    server_version = "simpledash-installer/" + VERSION

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _guard(self):
        """Loopback only, and POSTs need a header a cross-site form cannot set."""
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost", "[::1]", "::1"):
            self._send(403, {"error": "loopback only"})
            return False
        if self.command == "POST" and self.headers.get("X-Wizard") != "1":
            self._send(403, {"error": "missing X-Wizard header"})
            return False
        return True

    def do_GET(self):
        if not self._guard():
            return
        u = urllib.parse.urlparse(self.path)
        p = u.path
        if p == "/api/state":
            return self._send(200, state_payload())
        if p == "/api/password":
            pw = gen_password()
            ST.set(password=pw)
            return self._send(200, {"password": pw})
        f = {"": "index.html", "/": "index.html", "/wizard/wizard.css": "wizard.css",
             "/wizard/wizard.js": "wizard.js"}.get(p)
        if f and "/" not in f:
            path = WIZARD / f
            ctype = {".css": "text/css; charset=utf-8",
                     ".js": "application/javascript; charset=utf-8",
                     ".html": "text/html; charset=utf-8"}.get(path.suffix, "text/plain")
            return self._send(200, path.read_bytes(), ctype)
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._guard():
            return
        p = urllib.parse.urlparse(self.path).path
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                body = {}
        except Exception:
            body = {}

        if p == "/api/step":
            want = str(body.get("step") or "")
            if want not in ("intro", "deps", "setup"):
                return self._send(400, {"ok": False, "error": "bad step"})
            ST.set(step=want)
            return self._send(200, {"ok": True})

        if p == "/api/mode":
            view = str(body.get("view") or "install")
            ST.set(view="uninstall" if view == "uninstall" else "install",
                   step="u-check" if view == "uninstall" else "intro")
            return self._send(200, {"ok": True})

        if p == "/api/action":
            name = body.get("name")
            if name == "install-dep":
                ids = [i for i in (body.get("ids") or []) if i in ("psutil", "python")]
                if not ids:
                    return self._send(400, {"ok": False, "error": "nothing to do"})

                def go():
                    for d in ids:
                        if d == "psutil":
                            install_psutil()
                worker("install dependencies", go)
                return self._send(200, {"ok": True})
            if name == "verify-dep":
                ok, how = probe_psutil()
                LOG.add("probe psutil: %s" % (how or "not importable"), "ok" if ok else "bad")
                return self._send(200, {"ok": ok, "found": how})
            return self._send(400, {"ok": False, "error": "unknown action"})

        if p == "/api/install":
            ok, err = do_install(body)
            return self._send(200 if ok else 400, {"ok": ok, "error": err})

        if p == "/api/uninstall":
            purge = bool(body.get("purge"))

            def go():
                uninstall(purge)
                ST.set(step="u-done", busy=False, failed=False)
            ST.set(step="u-running")
            worker("uninstall", go)
            return self._send(200, {"ok": True})

        if p == "/api/open":
            url = "http://127.0.0.1:%d" % int(ST.port or 8080)
            try:
                webbrowser.open(url)
            except Exception:
                pass
            return self._send(200, {"ok": True, "url": url})

        return self._send(404, {"ok": False, "error": "not found"})


class Srv(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self):
        import socketserver
        socketserver.TCPServer.server_bind(self)
        self.server_name = "localhost"
        self.server_port = self.server_address[1]


def main(argv=None):
    global DRY, DATA, VENV, PY, LOGS, PLIST, SYSTEMD
    ap = argparse.ArgumentParser(description="Simple Server Dashboard installer")
    ap.add_argument("--port", type=int, default=0, help="wizard port (default: any free one)")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--dry-run", action="store_true",
                    help="wizard works, but nothing is installed or started")
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--version", action="version", version=VERSION)
    a = ap.parse_args(argv)

    if a.dry_run:
        DRY = True
        DATA = Path(tempfile.mkdtemp(prefix="simpledash-dry-"))
        VENV = DATA / "runtime" / "venv"
        PY = VENV / ("Scripts/python.exe" if IS_WIN else "bin/python")
        LOGS = DATA / "logs"
        # a dry run must not name, let alone touch, a real launchd/systemd path
        PLIST = DATA / "launchd" / ("%s.plist" % LABEL_AGENT)
        SYSTEMD = DATA / "systemd" / "simpledash.service"
        LOG.add("DRY RUN - writes go to %s" % DATA, "sig")

    if a.uninstall:
        ST.set(view="uninstall", step="u-check")

    LOG.add("Simple Server Dashboard installer %s" % VERSION)
    LOG.add("platform %s, python %s, app %s" % (PLAT, platform.python_version(), APP))

    srv = Srv(("127.0.0.1", a.port), H)
    port = srv.server_address[1]
    url = "http://127.0.0.1:%d/" % port
    LOG.add("wizard on %s" % url)
    print("installer ready: %s" % url, flush=True)
    if not a.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        if DRY:
            shutil.rmtree(DATA, ignore_errors=True)
            print("dry-run sandbox removed: %s" % DATA)
    return 0


if __name__ == "__main__":
    sys.exit(main())
