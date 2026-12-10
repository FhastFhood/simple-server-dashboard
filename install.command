#!/bin/bash
# macOS: double-click this in Finder. It opens the installer in your browser.
cd "$(dirname "$0")" || exit 1
PY=$(command -v python3 || true)
if [ -z "$PY" ]; then
  echo "Python 3 was not found. Install it from https://www.python.org/downloads/ and run this again."
  read -r -p "press return to close" _
  exit 1
fi
exec "$PY" install.py "$@"
