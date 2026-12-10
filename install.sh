#!/usr/bin/env bash
# Linux: ./install.sh  — opens the installer in your browser.
set -euo pipefail
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null; then
  echo "Python 3 was not found. Install it with your package manager, e.g.:"
  echo "  sudo apt install python3 python3-venv   # Debian/Ubuntu"
  echo "  sudo dnf install python3                 # Fedora"
  exit 1
fi
exec python3 install.py "$@"
