"""Per-OS hardware, listener, log and terminal adapters.

One class per OS, one shared base. The base does everything psutil can do the
same way everywhere; subclasses fill in what only that OS knows: model name,
temperatures, GPU use, package watts and how to list listening sockets.

Every optional probe returns None/{} on failure. A dashboard that shows nothing
for a metric is fine; one that raises is not.
"""
import csv
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"


def run(cmd, timeout=8, cwd=None):
    """Run argv, return (stdout, stderr). Never raises."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           cwd=cwd, errors="replace")
        return p.stdout or "", p.stderr or ""
    except Exception as e:
        return "", repr(e)


def ps_json(script, timeout=20):
    """Run a PowerShell snippet that emits JSON. Returns parsed value or None."""
    out, _ = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                 timeout=timeout)
    out = out.strip()
    if not out:
        return None
    try:
        return json.loads(out)
    except Exception:
        return None


# ---------------------------------------------------------------- parsers
# Pure functions, tested with fixtures in tests/verify.py.

def parse_ss(text):
    """`ss -tlnpH` lines -> listener rows. `*` and `0.0.0.0` both mean any."""
    rows = []
    for line in text.splitlines():
        f = line.split()
        if len(f) < 4 or f[0] not in ("LISTEN", "LISTENING"):
            continue
        local = f[3]
        addr, _, port = local.rpartition(":")
        addr = addr.strip("[]") or "*"
        try:
            port = int(port)
        except ValueError:
            continue
        proc, pid = "unknown", 0
        m = re.search(r'users:\(\("([^"]+)",(?:pid=)?(\d+)', line)
        if m:
            proc, pid = m.group(1), int(m.group(2))
        rows.append({"process": proc, "pid": pid, "addr": addr, "port": port,
                     "proto": "tcp", "family": "ipv6" if ":" in addr else "ipv4"})
    return rows


def parse_proc_net_tcp(text, port_hex_ok=True):
    """Fallback for systems without `ss`: /proc/net/tcp{,6}, state 0A = LISTEN."""
    rows = []
    for line in text.splitlines()[1:]:
        f = line.split()
        if len(f) < 4 or f[3] != "0A":
            continue
        addr_hex, _, port_hex = f[1].partition(":")
        try:
            port = int(port_hex, 16)
        except ValueError:
            continue
        try:
            raw = bytes.fromhex(addr_hex)
        except ValueError:
            continue
        if len(raw) == 4:
            addr = ".".join(str(b) for b in raw[::-1])
        elif len(raw) == 16:
            addr = socket.inet_ntop(socket.AF_INET6, raw)
        else:
            continue
        rows.append({"process": "unknown", "pid": 0, "addr": addr, "port": port,
                     "proto": "tcp", "family": "ipv6" if ":" in addr else "ipv4"})
    return rows


def parse_lsof(text):
    """`lsof -nP -iTCP -sTCP:LISTEN -F pcn` field output -> listener rows."""
    rows, pid, cmd, seen = [], 0, "unknown", set()
    for line in text.splitlines():
        if line.startswith("p"):
            try:
                pid = int(line[1:] or 0)
            except ValueError:
                pid = 0
        elif line.startswith("c"):
            cmd = line[1:] or "unknown"
        elif line.startswith("n"):
            addr = line[1:]
            host, _, port = addr.rpartition(":")
            try:
                port = int(port)
            except ValueError:
                continue
            key = (pid, host, port)
            if key in seen:  # lsof repeats a wildcard bind once per address family
                continue
            seen.add(key)
            rows.append({"process": cmd, "pid": pid, "addr": host.strip("[]") or "*",
                         "port": port, "proto": "tcp",
                         "family": "ipv6" if ":" in host else "ipv4"})
    return rows


def parse_cim_conns(obj):
    """Get-NetTCPConnection JSON -> listener rows. Accepts dict or list."""
    if obj is None:
        return []
    if isinstance(obj, dict):
        obj = [obj]
    rows = []
    for c in obj:
        try:
            port = int(c.get("LocalPort") or 0)
        except (TypeError, ValueError):
            continue
        if not port:
            continue
        addr = (c.get("LocalAddress") or "*").strip("[]") or "*"
        proc = c.get("Proc") or c.get("OwningProcess") or "unknown"
        try:
            pid = int(c.get("OwningProcess") or 0)
        except (TypeError, ValueError):
            pid = 0
        rows.append({"process": str(proc) if not callable(proc) else "unknown",
                     "pid": pid, "addr": addr, "port": port, "proto": "tcp",
                     "family": "ipv6" if ":" in addr else "ipv4"})
    return rows


def parse_hwmon(root="/sys/class/hwmon"):
    """sysfs hwmon tree -> {"chip/label": celsius}. Millidegrees in, C out."""
    out = {}
    root = Path(root)
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        try:
            chip = (d / "name").read_text().strip()
        except Exception:
            chip = d.name
        for f in sorted(d.glob("temp*_input")):
            try:
                c = int(f.read_text().strip()) / 1000.0
            except Exception:
                continue
            if not 5 < c < 130:  # 0.2 C readings are unpopulated sensors, not hardware
                continue
            label = None
            lf = f.with_name(f.name.replace("_input", "_label"))
            if lf.exists():
                try:
                    label = lf.read_text().strip()
                except Exception:
                    label = None
            out[(label or chip)[:40]] = round(c, 1)
    return out


def parse_cpuinfo(text):
    """x86 `model name`, or ARM `Model`/`Hardware` from /proc/cpuinfo."""
    for pat in (r"^model name\s*:\s*(.+)$", r"^Model\s*:\s*(.+)$", r"^Hardware\s*:\s*(.+)$"):
        m = re.search(pat, text, re.M)
        if m:
            return m.group(1).strip()
    return ""


def parse_thermal_zone(obj):
    """MSAcpi_ThermalZoneTemperature JSON (tenths of Kelvin) -> C."""
    if obj is None:
        return {}
    if isinstance(obj, dict):
        obj = [obj]
    out = {}
    for z in obj:
        try:
            t = float(z.get("CurrentTemperature")) / 10.0 - 273.15
        except (TypeError, ValueError):
            continue
        if 0 < t < 130:
            out[(z.get("InstanceName") or "thermal").rsplit("\\", 1)[-1][:30]] = round(t, 1)
    return out


def parse_system_profiler(text):
    """SPHardwareDataType -> (Model Name, Chip)."""
    model = chip = ""
    for line in text.splitlines():
        k, _, v = line.partition(":")
        v = v.strip()
        if k.strip() == "Model Name":
            model = v
        elif k.strip() == "Chip":
            chip = v
    return model, chip


def parse_os_release(text):
    d = dict(re.findall(r'^([A-Z_]+)=(.*)$', text, re.M))
    v = d.get("PRETTY_NAME") or d.get("NAME") or ""
    return v.strip().strip('"') or "Linux"


def parse_ioreg_gpu(text):
    """`ioreg -r -d 1 -c IOAccelerator -w 0` -> util/renderer/tiler/mem/name.
    Reads without root, which is why GPU works even with no collector daemon."""
    out, keys = {}, (("Device Utilization %", "util"), ("Renderer Utilization %", "renderer"),
                     ("Tiler Utilization %", "tiler"), ("Alloc system memory", "mem_alloc"),
                     ("In use system memory (driver)", "mem_inuse"))
    for key, label in keys:
        m = re.search(r'"%s"=(\d+)' % re.escape(key), text)
        if m:
            out[label] = int(m.group(1))
    m = re.search(r'"model"\s*=\s*<"([^"]+)"', text) or re.search(r'"IOClass" = "([^"]+)"', text)
    if m:
        out["name"] = m.group(1)
    return out or None


def parse_nvidia_smi(text):
    """`nvidia-smi --query-gpu=name,utilization.gpu --format=csv,noheader,nounits`."""
    for row in csv.reader(io.StringIO(text)):
        if len(row) < 2:
            continue
        try:
            return {"name": row[0].strip(), "util": int(float(row[1]))}
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------- platform

class Platform:
    """Base: everything psutil answers identically on every OS."""

    name = "generic"
    label = "This machine"
    supports_pty = not IS_WIN

    def __init__(self):
        self._cache = {}
        self._prev = {}

    # --- static identity, cached forever
    def _once(self, key, fn):
        if key not in self._cache:
            try:
                self._cache[key] = fn()
            except Exception:
                self._cache[key] = ""
        return self._cache[key]

    def machine_name(self):
        return self._once("machine", lambda: socket.gethostname().split(".")[0] or "This machine")

    def os_name(self):
        import platform as _p
        return self._once("os", lambda: "%s %s" % (_p.system(), _p.release()))

    def build(self):
        import platform as _p
        return self._once("build", lambda: _p.version())

    def cpu_name(self):
        import platform as _p
        return self._once("cpu", lambda: _p.processor() or "CPU")

    def kernel(self):
        import platform as _p
        return self._once("kernel", lambda: _p.release())

    def hostname(self):
        return socket.gethostname()

    # --- live
    def gpu(self):
        return None

    def power(self):
        return None

    def sensors(self):
        return {}

    def listeners(self):
        return []

    def disks(self):
        out, seen = [], set()
        skip = ("/System/Volumes", "/private", "/run", "/snap", "/boot/efi", "/var/snap")
        try:
            parts = psutil.disk_partitions(all=False)
        except Exception:
            parts = []
        for p in parts:
            if p.fstype in ("", "squashfs", "devfs", "tmpfs") or p.mountpoint in seen:
                continue
            if p.mountpoint.startswith(skip):
                continue
            try:
                d = psutil.disk_usage(p.mountpoint)
            except Exception:
                continue
            if d.total < 1 << 30 and d.percent < 1:  # synthetic mounts read as 100%-free noise
                continue
            seen.add(p.mountpoint)
            out.append({"mount": p.mountpoint, "total": d.total, "used": d.used,
                        "free": d.free, "percent": d.percent})
            if len(out) >= 6:
                break
        return out

    def primary_ipv4(self):
        """Ask the routing table which local address reaches the internet.
        A UDP connect sends nothing; it just picks the source address."""
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            pass
        try:
            for name, addrs in psutil.net_if_addrs().items():
                if name.startswith(("lo", "Loopback")):
                    continue
                for a in addrs:
                    if a.family == socket.AF_INET and not a.address.startswith("127."):
                        return a.address
        except Exception:
            pass
        return "127.0.0.1"

    def new_term(self, shell=None):
        return UnixTerm(shell) if not IS_WIN else WinTerm()

    def log_targets(self, spec):
        """Service log spec -> concrete targets, newest-agnostic.
        A target is {"kind":"file","path":..} or {"kind":"journal","unit":..}."""
        out = []
        for item in spec or []:
            if isinstance(item, dict):
                if item.get("journal"):
                    out.append({"kind": "journal", "unit": item["journal"]})
                continue
            pat = os.path.expanduser(item)
            p = Path(pat)
            if any(ch in item for ch in "*?["):
                out.extend({"kind": "file", "path": str(f)} for f in sorted(p.parent.glob(p.name)))
            elif p.is_file():
                out.append({"kind": "file", "path": str(p)})
        return out

    def all_sensors(self):
        return self.sensors()


class MacOS(Platform):
    name, label = "macos", "macOS"
    METRICS = Path("/var/run/simpledash-metrics.json")

    def _sh(self, cmd, timeout=8):
        return run(cmd, timeout)[0].strip()

    def machine_name(self):
        def probe():
            txt = self._sh(["system_profiler", "SPHardwareDataType", "-detailLevel", "mini"], 20)
            model, chip = parse_system_profiler(txt)
            if model and chip and chip not in model:
                return "%s · %s" % (model, chip)
            return model or self._sh(["sysctl", "-n", "hw.model"]) or socket.gethostname()
        return self._once("machine", probe)

    def os_name(self):
        return self._once("os", lambda: ("%s %s" % (
            self._sh(["sw_vers", "-productName"]),
            self._sh(["sw_vers", "-productVersion"]))).strip())

    def build(self):
        return self._once("build", lambda: self._sh(["sw_vers", "-buildVersion"]))

    def cpu_name(self):
        return self._once("cpu", lambda: self._sh(["sysctl", "-n", "machdep.cpu.brand_string"]))

    def kernel(self):
        return self._once("kernel", lambda: self._sh(["uname", "-r"]))

    def _metrics(self):
        try:
            if time.time() - self.METRICS.stat().st_mtime > 90:
                return {}
            return json.loads(self.METRICS.read_text())
        except Exception:
            return {}

    def gpu(self):
        g = self._metrics().get("gpu")
        if g:
            return g
        now = time.time()
        if now - self._cache.get("_gpu_t", 0) > 10:
            self._cache["_gpu"] = parse_ioreg_gpu(
                run(["ioreg", "-r", "-d", "1", "-c", "IOAccelerator", "-w", "0"], 6)[0])
            self._cache["_gpu_t"] = now
        g = self._cache.get("_gpu")
        if g and str(g.get("name", "")).startswith("AGX"):
            g["name"] = self.cpu_name() or "Apple GPU"  # ioreg only names the driver class
        return g

    def power(self):
        return self._metrics().get("power")

    def sensors(self):
        res = {}
        smc = Path(__file__).resolve().parent / "smcscan"
        if smc.exists():
            now = time.time()
            if now - self._cache.get("_smc_t", 0) > 10:
                try:
                    out = run([str(smc)], 8)[0]
                    c = {k: v["c"] for k, v in json.loads(out).items()}
                    packed = {}
                    cpu = [v for k, v in c.items() if k.startswith("Tp0")]
                    if cpu:
                        packed["cpu max"] = round(max(cpu), 1)
                        packed["cpu avg"] = round(sum(cpu) / len(cpu), 1)
                    gpu = [v for k, v in c.items() if k.startswith("Tg0") and v > 10]
                    if gpu:
                        packed["gpu max"] = round(max(gpu), 1)
                    rest = sorted(((v, k) for k, v in c.items()
                                   if not k.startswith(("Tp0", "Tg0")) and v > 10), reverse=True)
                    for v, k in rest[:2]:
                        packed[k] = round(v, 1)
                    self._cache["_smc"] = packed
                    self._cache["_smc_t"] = now
                except Exception:
                    self._cache["_smc"] = self._cache.get("_smc", {})
        res.update(self._cache.get("_smc", {}))
        res.update(self._metrics().get("sensors") or {})
        return res

    def all_sensors(self):
        """Every SMC key, for the Sensors page. Separate cache: it is 110 keys."""
        smc = Path(__file__).resolve().parent / "smcscan"
        now = time.time()
        if not smc.exists():
            return {}
        if now - self._cache.get("_smc_all_t", 0) < 15:
            return self._cache.get("_smc_all", {})
        res = {}
        try:
            for k, v in json.loads(run([str(smc)], 8)[0]).items():
                c = v.get("c") if isinstance(v, dict) else None
                if isinstance(c, (int, float)) and 5 < c < 130:
                    res[k] = round(c, 1)
        except Exception:
            pass
        res = dict(sorted(res.items(), key=lambda kv: -kv[1])[:60])
        self._cache["_smc_all"] = res
        self._cache["_smc_all_t"] = now
        return res

    def listeners(self):
        rows = self._metrics().get("listeners")
        if rows:
            return rows
        return parse_lsof(run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-F", "pcn"], 8)[0])

    def disks(self):
        out = super().disks()
        seen = {d["mount"] for d in out}
        for vol in sorted(Path("/Volumes").glob("*")) if Path("/Volumes").is_dir() else []:
            if vol.name.startswith((".", "Macintosh")) or str(vol) in seen:
                continue
            try:
                d = psutil.disk_usage(str(vol))
            except Exception:
                continue
            out.append({"mount": str(vol), "total": d.total, "used": d.used,
                        "free": d.free, "percent": d.percent})
        return out


class Linux(Platform):
    name, label = "linux", "Linux"
    SYS = Path("/sys/class")

    def machine_name(self):
        def probe():
            for p, suffix in ((Path("/sys/class/dmi/id/product_name"), ""),
                              (Path("/sys/class/dmi/id/product_version"), "")):
                try:
                    v = p.read_text().strip()
                except Exception:
                    continue
                if v and v.lower() not in ("to be filled by o.e.m.", "system product name",
                                           "default string", "not specified", "none"):
                    return v
            try:  # Raspberry Pi and friends have no DMI
                return Path("/proc/device-tree/model").read_text().strip("\x00 \n")
            except Exception:
                pass
            return socket.gethostname()
        return self._once("machine", probe)

    def os_name(self):
        def probe():
            try:
                return parse_os_release(Path("/etc/os-release").read_text())
            except Exception:
                return "Linux"
        return self._once("os", probe)

    def build(self):
        return self._once("build", lambda: "kernel %s" % os.uname().release)

    def cpu_name(self):
        return self._once("cpu", lambda: parse_cpuinfo(Path("/proc/cpuinfo").read_text())
                          or (psutil.cpu_freq().max and "CPU") or "CPU")

    def kernel(self):
        return self._once("kernel", lambda: os.uname().release)

    def gpu(self):
        out = self._cache.get("_gpu")
        if out is not None:
            return out or None
        out = {}
        if shutil.which("nvidia-smi"):
            out = parse_nvidia_smi(run(["nvidia-smi", "--query-gpu=name,utilization.gpu",
                                        "--format=csv,noheader,nounits"], 6)[0]) or {}
        if not out:
            for card in sorted(self.SYS.glob("drm/card[0-9]")):
                try:
                    util = int((card / "device/gpu_busy_percent").read_text().strip())
                    out = {"name": card.name, "util": util}
                    break
                except Exception:
                    continue
        self._cache["_gpu"] = out
        return out or None

    def power(self):
        """RAPL energy counters give package watts on Intel; hwmon/battery cover AMD
        laptops. Both need a delta between two reads, so the sampler calls this."""
        now = time.time()
        res = {}
        for base in sorted(Path("/sys/class/powercap").glob("intel-rapl:[0-9]")):
            try:
                uj = int((base / "energy_uj").read_text().strip())
            except Exception:
                continue
            prev = self._prev.get(str(base))
            self._prev[str(base)] = (uj, now)
            if prev and now > prev[1] and uj >= prev[0]:
                res["cpu_w"] = round((uj - prev[0]) / 1e6 / (now - prev[1]), 1)
            break
        for hw in sorted(self.SYS.glob("hwmon/hwmon*")):
            for f in sorted(hw.glob("power1_average")):
                try:
                    res.setdefault("cpu_w", round(int(f.read_text().strip()) / 1e6, 1))
                except Exception:
                    pass
        for bat in sorted(self.SYS.glob("power_supply/BAT*")):
            try:
                res["battery_w"] = round(int((bat / "power_now").read_text().strip()) / 1e6, 1)
            except Exception:
                pass
        return res or None

    def sensors(self):
        return parse_hwmon(self.SYS / "hwmon")

    def listeners(self):
        out, _ = run(["ss", "-tlnpH"], 8)
        if out.strip():
            return parse_ss(out)
        rows = []
        for f in ("/proc/net/tcp", "/proc/net/tcp6"):
            try:
                rows.extend(parse_proc_net_tcp(Path(f).read_text()))
            except Exception:
                continue
        return rows


class Windows(Platform):
    name, label = "windows", "Windows"

    def _cim(self, cls, props):
        sel = ",".join(props)
        return ps_json("ConvertTo-Json -InputObject @(Get-CimInstance Win32_%s | "
                       "Select-Object %s) -Compress" % (cls, sel))

    def machine_name(self):
        def probe():
            o = self._cim("ComputerSystem", ["Manufacturer", "Model"])
            o = o[0] if isinstance(o, list) and o else (o or {})
            model = (o.get("Model") or "").strip()
            maker = (o.get("Manufacturer") or "").strip()
            if model and model.lower() not in ("system product name", "to be filled by o.e.m.",
                                               "default string"):
                if maker and maker.lower() not in ("system manufacturer", "to be filled by o.e.m."):
                    return "%s %s" % (maker, model)
                return model
            return socket.gethostname()
        return self._once("machine", probe)

    def os_name(self):
        def probe():
            o = self._cim("OperatingSystem", ["Caption"])
            o = o[0] if isinstance(o, list) and o else (o or {})
            return (o.get("Caption") or "Windows").replace("Microsoft ", "").strip()
        return self._once("os", probe)

    def build(self):
        def probe():
            o = self._cim("OperatingSystem", ["Version", "BuildNumber"])
            o = o[0] if isinstance(o, list) and o else (o or {})
            return "build %s" % (o.get("BuildNumber") or o.get("Version") or "?")
        return self._once("build", probe)

    def cpu_name(self):
        def probe():
            o = self._cim("Processor", ["Name"])
            o = o[0] if isinstance(o, list) and o else (o or {})
            return (o.get("Name") or "").strip() or "CPU"
        return self._once("cpu", probe)

    def kernel(self):
        return self._once("kernel", lambda: platform_release())

    def gpu(self):
        smi = parse_nvidia_smi(run(["nvidia-smi", "--query-gpu=name,utilization.gpu",
                                    "--format=csv,noheader,nounits"], 6)[0])
        if smi:
            return smi
        o = self._cim("VideoController", ["Name"])
        o = o[0] if isinstance(o, list) and o else (o or {})
        return {"name": (o.get("Name") or "GPU").strip()} if o.get("Name") else None

    def sensors(self):
        return parse_thermal_zone(ps_json(
            "ConvertTo-Json -InputObject @(Get-CimInstance -Namespace root/wmi "
            "-ClassName MSAcpi_ThermalZoneTemperature -ErrorAction SilentlyContinue | "
            "Select-Object InstanceName,CurrentTemperature) -Compress", 10))

    def listeners(self):
        now = time.time()
        if now - self._cache.get("_ls_t", 0) < 8:
            return self._cache.get("_ls", [])
        o = ps_json(
            "ConvertTo-Json -InputObject @(Get-NetTCPConnection -State Listen "
            "-ErrorAction SilentlyContinue | "
            "Select-Object LocalAddress,LocalPort,OwningProcess) -Compress", 20)
        rows = parse_cim_conns(o)
        names = {}
        if rows:
            pids = sorted({r["pid"] for r in rows if r["pid"]})
            if pids:
                txt = ps_json("ConvertTo-Json -InputObject @(Get-Process -Id %s "
                              "-ErrorAction SilentlyContinue | "
                              "Select-Object Id,ProcessName) -Compress" % ",".join(map(str, pids)))
                for it in (txt if isinstance(txt, list) else [txt] if txt else []):
                    try:
                        names[int(it.get("Id"))] = it.get("ProcessName")
                    except Exception:
                        continue
        for r in rows:
            r["process"] = names.get(r["pid"], r["process"])
        self._cache["_ls"], self._cache["_ls_t"] = rows, now
        return rows

    def disks(self):
        return super().disks()


def platform_release():
    import platform as _p
    return _p.release()


# ---------------------------------------------------------------- terminal

class UnixTerm:
    """Real PTY shell. One per browser tab, reaped when nobody polls it."""

    def __init__(self, shell=None):
        import pty
        self._pty = pty
        shell = shell or os.environ.get("SHELL") or "/bin/sh"
        os.environ.setdefault("TERM", "xterm-256color")
        pid, master = pty.fork()
        if pid == 0:
            try:
                os.chdir(os.path.expanduser("~"))
                os.environ["TERM"] = "xterm-256color"
                argv = [shell, "-l"] if Path(shell).name in ("zsh", "bash", "fish") else [shell]
                os.execvp(shell, argv)
            except Exception:
                os._exit(1)
        self.pid, self.master = pid, master
        self.last = time.time()
        self.buf = bytearray()
        self.base = 0
        self.lock = threading.Lock()
        self.alive = True
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        import select as _select
        while True:
            try:
                r, _, _ = _select.select([self.master], [], [], 0.2)
                if r:
                    chunk = os.read(self.master, 65536)
                    if not chunk:
                        break
                    with self.lock:
                        self.buf += chunk
                        if len(self.buf) > 262144:
                            drop = len(self.buf) - 200000
                            del self.buf[:drop]
                            self.base += drop
            except Exception:
                break
        self.alive = False

    def output(self, offset):
        self.last = time.time()
        with self.lock:
            offset = max(offset, self.base)
            return bytes(self.buf[offset - self.base:]), self.base + len(self.buf)

    def write(self, text):
        self.last = time.time()
        try:
            os.write(self.master, text.encode())
        except Exception:
            pass

    def resize(self, rows, cols):
        try:
            import fcntl
            import struct
            import termios
            fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        except Exception:
            pass

    def close(self):
        for fn in (lambda: os.killpg(self.pid, 15), lambda: os.close(self.master)):
            try:
                fn()
            except Exception:
                pass


class WinTerm:
    """No PTY in the Windows stdlib, so this is a line-mode command runner:
    keystrokes echo locally, Enter runs the line in PowerShell at the tracked cwd.
    upgrade: swap for ConPTY (pywinpty) if interactive shells are ever needed."""

    alive = True
    pid = 0

    def __init__(self):
        self.cwd = Path.home()
        self.buf = bytearray()
        self.base = 0
        self.line = ""
        self.last = time.time()
        self.lock = threading.Lock()
        with self.lock:
            self._emit("Simple Server Dashboard - PowerShell on %s\r\n"
                       "line mode: no live PTY on Windows; Ctrl-C does not interrupt "
                       "(commands time out after 120 s)\r\n\n%s PS> "
                       % (socket.gethostname(), self.cwd))

    def _emit(self, text):
        self.buf += text.encode("utf-8", "replace")
        if len(self.buf) > 262144:
            drop = len(self.buf) - 200000
            del self.buf[:drop]
            self.base += drop

    def output(self, offset):
        self.last = time.time()
        with self.lock:
            offset = max(offset, self.base)
            return bytes(self.buf[offset - self.base:]), self.base + len(self.buf)

    def resize(self, rows, cols):
        return None

    def write(self, text):
        self.last = time.time()
        if self.alive and not self.lock.locked():
            self._handle(text)

    def _handle(self, text):
        with self.lock:
            for ch in text:
                if ch in "\r\n":
                    self._exec(self.line.strip())
                    self.line = ""
                    self._emit("\n%s PS> " % Path(self.cwd))
                elif ch in "\x7f\x08":
                    if self.line:
                        self.line = self.line[:-1]
                        self._emit("\b \b")
                elif ch in "\x03":
                    self.line = ""
                    self._emit("^C\n%s PS> " % Path(self.cwd))
                elif ch == "\x0c":
                    self.buf, self.base = bytearray(), self.base + len(self.buf)
                    self._emit("%s PS> " % Path(self.cwd))
                elif ch.isprintable():
                    self.line += ch
                    self._emit(ch)

    def _exec(self, cmd):
        if not cmd:
            return
        low = cmd.lower()
        if low in ("clear", "cls"):
            self.buf = bytearray()
            self.base += 0
            return
        if low.startswith("cd ") or low == "cd":
            target = cmd[2:].strip().strip('"') or str(Path.home())
            p = Path(self.cwd) / os.path.expandvars(target)
            try:
                p = p.resolve()
                if p.is_dir():
                    self.cwd = p
                else:
                    self._emit("\ncd: not a directory: %s" % target)
            except Exception:
                self._emit("\ncd: %s" % target)
            return
        try:
            p = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                cwd=str(self.cwd), capture_output=True, text=True, timeout=120,
                errors="replace")
            self._emit((p.stdout or "") + (p.stderr or ""))
        except subprocess.TimeoutExpired:
            self._emit("\n[timed out after 120 s]")
        except Exception as e:
            self._emit("\n[%s]" % e)

    def close(self):
        self.alive = False


# ---------------------------------------------------------------- factory

def current():
    if IS_MAC:
        return MacOS()
    if IS_WIN:
        return Windows()
    return Linux()


if __name__ == "__main__":
    p = current()
    print(json.dumps({"platform": p.name, "machine": p.machine_name(), "os": p.os_name(),
                      "cpu": p.cpu_name(), "kernel": p.kernel(), "build": p.build(),
                      "ipv4": p.primary_ipv4(), "sensors": p.sensors(), "gpu": p.gpu(),
                      "power": p.power(), "listeners": p.listeners()[:5],
                      "disks": p.disks()}, indent=1, default=str))
