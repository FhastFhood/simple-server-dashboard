# Simple Server Dashboard

A password-protected web page for the machine it runs on: CPU, memory, disks, network,
temperatures, every listening port with its logs, and a shell in the browser.

One Python file for the server, one for the installer. No framework, no database, no cloud.

- **Home** — CPU per core, memory, swap, disks, network throughput, top processes, GPU,
  package power, temperatures, uptime, kernel.
- **Services** — everything listening on TCP: port, address, process, PID. Click a row for
  every socket it holds and its log files, current and past.
- **Terminal** — an interactive shell (a real PTY on macOS and Linux, line mode on Windows).

The header names the machine it is installed on, read from the firmware: *MacBook Pro · M2 Pro*,
*Dell XPS 13 9310*, *Surface Laptop 5*. Rename it in setup or in `config.json`.

## Install

Download the release zip, unpack it, and run the launcher:

| OS | Run |
| --- | --- |
| macOS | double-click `install.command` |
| Linux | `./install.sh` |
| Windows | double-click `install.bat` |
| any | `python3 install.py` |

The installer opens in your browser on `127.0.0.1`. It detects the machine, then walks
through dependencies, setup and install, printing every command it runs.

```
python3 install.py              # the wizard
python3 install.py --dry-run    # click through it without installing anything
python3 uninstall.py            # stop and remove the login item
```

## What it installs

The installer asks before it does anything, and each step is reversible. This is the
complete list:

| Dependency | Why | Size | Where it goes |
| --- | --- | --- | --- |
| Python 3.9+ | the app is a Python program | must already exist | — |
| `psutil` | CPU, memory, disks, network, processes | ~2 MB download | private venv in `~/.simpledash/runtime/venv` |
| a login item | start at login and restart if it dies | < 4 KB | launchd agent / systemd user unit / Task Scheduler |
| `app.py` config | name, port, password hash | < 1 KB | `~/.simpledash/config.json`, mode 600 |

Optional, macOS only, off by default: a root launchd daemon running `collector.py` adds
package watts and GPU utilisation. It writes one JSON file to `/var/run` and nothing else.
The installer gives you the single `sudo` command; the dashboard works without it.

Nothing is added to your system Python, no package manager state is touched, no kernel
extension, no certificate, no DNS change, no data leaves the machine. `nginx` is **not**
used: the server does its own basic auth, so there is one process and no privileged port.

Uninstall removes the login item and, if you tick the box, `~/.simpledash`. The source
folder is never deleted.

## Support

| | macOS | Linux | Windows |
| --- | --- | --- | --- |
| stats | yes | yes | yes |
| model name | `system_profiler` | DMI / device-tree | CIM |
| temperatures | SMC (`smcscan`) | sysfs hwmon | ACPI WMI, often absent |
| GPU | ioreg | nvidia-smi, amdgpu | nvidia-smi, WMI name |
| package watts | `powermetrics`, needs root | RAPL / hwmon | not exposed |
| listening ports | lsof | `ss`, `/proc/net/tcp` | `Get-NetTCPConnection` |
| logs | files | files + `journalctl -u` | files |
| terminal | PTY | PTY | line mode (no PTY in the stdlib) |
| autostart | launchd agent | systemd user unit | Task Scheduler |

Anything a platform cannot report shows nothing rather than a wrong number.

## Configuration

`~/.simpledash/config.json`:

```json
{
  "name": "Workshop NAS",
  "port": 8080,
  "bind": "0.0.0.0",
  "user": "admin",
  "pass": "pbkdf2$200000$…",
  "terminal": true,
  "ignore_ports": [5000, 7000],
  "services": {
    "jellyfin": {
      "title": "Jellyfin",
      "ports": [8097],
      "url": "http://{host}:8097/web",
      "logs": ["/var/log/jellyfin/*.log"]
    },
    "ssh": {
      "title": "OpenSSH",
      "ports": [22],
      "logs": [{"journal": "ssh.service"}]
    }
  }
}
```

`services` is optional: without it the Services tab lists each listening port by process
name. With it you get proper titles, a click-through URL and log paths. Glob patterns work.
`{"journal": "unit"}` tails systemd on Linux; on macOS and Windows it shows a one-line
"journalctl not available" note instead of output.

Change the password with:

```
python3 -c "import app;print(app.hash_password('your new password'))"
```

and paste the result into `pass`.

## Security

- HTTP only, basic auth on every request including static files. On a LAN that is the same
  protection an unencrypted nginx would give you; anyone who can read the traffic can read
  the password. If that matters, put this behind a tunnel or a VPN.
- Refuses to bind a non-loopback address with no password set. `--bind 127.0.0.1` for tests.
- Passwords are stored as pbkdf2-sha256, 200k rounds; comparison is constant time.
- Static serving resolves the path and refuses anything outside `static/`.
- The terminal is a real shell with your privileges. Keep `terminal: true` only on hosts
  you trust; set it to `false` to serve stats and services only.

Example in the docs: `http://192.0.2.10:8080` (TEST-NET-1, not a real address).

## Development

```
python3 tests/verify.py     # everything: syntax, hygiene, parsers, api, installer, release
node --check static/app.js  # js syntax, if node is around
bash make-release.sh        # dist/simple-server-dashboard-vX.zip
```

`tests/verify.py` starts both servers on real ports and exercises the state machine in
`--dry-run`. It also greps the tree for secrets, personal paths and LAN addresses, which is
why the repo is safe to publish.

## License

MIT. See `LICENSE`.
