#!/usr/bin/env python3
"""Privileged collector (macOS only): power, temps, GPU, every process's sockets.

Runs as a LaunchDaemon (root) and writes /var/run/simpledash-metrics.json for the
unprivileged web app to read. Everything here degrades to null on failure.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

OUT = Path("/var/run/simpledash-metrics.json")
INTERVAL = int(os.environ.get("SIMPLEDASH_INTERVAL", "10"))
# This macOS has no `smc` sampler: requesting one makes powermetrics exit with an error
# and print nothing. Supported set only (tasks battery network disk interrupts
# cpu_power thermal sfi gpu_power ane_power).
SAMPLERS = "cpu_power,gpu_power,thermal"


def run(cmd, timeout=8):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.stdout, p.stderr
    except Exception as e:
        return "", repr(e)


def power_and_temps():
    out, err = run(
        ["powermetrics", "-n", "1", "-i", "200", "-f", "text", "-s", SAMPLERS], 12
    )
    power, sensors = {}, {}

    def num(pat):
        m = re.search(pat, out)
        return float(m.group(1)) if m else None

    for label, key in (("CPU Power", "cpu_w"), ("GPU Power", "gpu_w")):
        mw = num(r"%s:\s*([\d.]+)\s*mW" % label)
        if mw is not None:
            power[key] = round(mw / 1000.0, 2)
    m = num(r"Combined Power \(CPU \+ GPU \+ ANE\):\s*([\d.]+)\s*mW")
    if m is not None:
        power["combined_w"] = round(m / 1000.0, 2)
    # temperatures, if this macOS ever exposes them through a sampler
    for m in re.finditer(r"^(.+?temperature.*?):\s*([\d.]+)\s*C", out, re.M | re.I):
        sensors[m.group(1).strip()[:48]] = round(float(m.group(2)), 1)
    m = re.search(r"Thermal pressure:\s*(\w+)", out)
    if m:
        sensors["thermal pressure"] = m.group(1)
    if not out:
        power["error"] = (err.strip().splitlines() or ["powermetrics returned nothing"])[0][:120]
    return power, sensors


def gpu():
    txt, _ = run(["ioreg", "-r", "-d", "1", "-c", "IOAccelerator", "-w", "0"])
    out = {}
    for key, label in (
        ("Device Utilization %", "util"),
        ("Renderer Utilization %", "renderer"),
        ("Tiler Utilization %", "tiler"),
        ("Alloc system memory", "mem_alloc"),
        ("In use system memory (driver)", "mem_inuse"),
    ):
        m = re.search(r'"%s"=(\d+)' % re.escape(key), txt)
        if m:
            out[label] = int(m.group(1))
    m = re.search(r'"model"\s*=\s*<"([^"]+)"', txt) or re.search(r"\"IOClass\" = \"([^\"]+)\"", txt)
    if m:
        out["name"] = m.group(1)
    return out or None


def listeners():
    txt, _ = run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-F", "pcn"], 10)
    rows, pid, cmd, seen = [], None, None, set()
    for line in txt.splitlines():
        if line.startswith("p"):
            pid = int(line[1:] or 0)
        elif line.startswith("c"):
            cmd = line[1:]
        elif line.startswith("n"):
            host, _, port = line[1:].rpartition(":")
            try:
                port = int(port)
            except ValueError:
                continue
            key = (pid, host, port)
            if key in seen:
                continue
            seen.add(key)
            rows.append(
                {
                    "process": cmd,
                    "pid": pid,
                    "addr": host or "*",
                    "port": port,
                    "proto": "tcp",
                    "family": "ipv6" if ":" in host else "ipv4",
                }
            )
    return rows


def snapshot():
    power, sensors = power_and_temps()
    return {
        "ts": time.time(),
        "power": power,
        "sensors": sensors,
        "gpu": gpu(),
        "listeners": listeners(),
    }


def main():
    while True:
        try:
            data = snapshot()
            tmp = OUT.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            os.chmod(tmp, 0o644)
            os.replace(tmp, OUT)
        except Exception as e:  # never die; the dashboard just shows stale data
            print("collector error: %r" % (e,), flush=True)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    if "--once" in sys.argv:
        print(json.dumps(snapshot(), indent=1))
    else:
        main()
