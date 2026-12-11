# v1.0.0 — first release

One zip, three operating systems, a browser that does the setup.

**What it is.** A dashboard for the machine it runs on: CPU, memory, disks, network, GPU,
temperatures, every listening TCP port with its logs, and a shell in the browser. The title
is read from the firmware, so it says *MacBook Pro* on a MacBook and *XPS 13* on a Dell.

**Install.** Unpack, then `install.command` (macOS), `./install.sh` (Linux), `install.bat`
(Windows), or `python3 install.py` anywhere. The wizard opens on `127.0.0.1`, detects the
machine, lists the dependencies, and polls every 5 s — install them from the page or run the
command it prints yourself, and it moves on by itself. Setup then shows the detected machine
name, a free port and a generated password, all editable. The last screen lists every address
the dashboard answers on.

**What gets installed on your machine.** This is the whole list; the README repeats it with
sizes and paths:

- **Python 3.9+** — a prerequisite. The installer cannot provide it; it tells you where to get
  it and stops.
- **`psutil`** (~2 MB) — installed into a private virtual environment at
  `~/.simpledash/runtime/venv` (Windows: `%LOCALAPPDATA%\simpledash`). Your system Python is
  not touched.
- **one login item** (< 4 KB) — a launchd agent, a systemd user unit, or a Task Scheduler
  entry, so the dashboard starts at login and restarts if it dies.
- **`~/.simpledash/config.json`** (< 1 KB, mode 600) — name, port, user, password hash.
- **macOS only, off by default:** a root launchd daemon running `collector.py` adds package
  watts and GPU utilisation. The installer prints the single `sudo` command; the dashboard
  works without it.

No package manager state, no kernel extension, no certificate, no DNS change, no telemetry,
nothing leaves the machine. `nginx` is not used: auth is built into the app, so there is one
process and no privileged port.

**Uninstall.** `python3 uninstall.py` — stops and removes the login item, optionally deletes
`~/.simpledash`. The source folder stays.

**Limits worth knowing.** HTTP only, so basic auth is base64 rather than encryption; anyone
who can read the traffic can read the password. The terminal on Windows is line mode, because
the standard library has no PTY there. Temperatures and watts are absent on hardware that
does not expose them — a blank card, never a made-up number. The terminal is a real shell with
your privileges; `"terminal": false` in the config turns it off.

Verify: `python3 tests/verify.py` — 13 checks, stdlib only, no network.
