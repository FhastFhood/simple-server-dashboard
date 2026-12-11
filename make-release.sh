#!/usr/bin/env bash
# Builds the release zip into dist/. Nothing private goes in: no .git, no compiled
# binary, no credentials, no logs, no caches.
#
#   bash make-release.sh           build dist/simple-server-dashboard-vX.zip
#   bash make-release.sh --check   build, then print the file list and exit
set -euo pipefail
cd "$(dirname "$0")"

VERSION=$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' app.py | head -1)
[ -n "$VERSION" ] || { echo "could not read VERSION from app.py"; exit 1; }
NAME="simple-server-dashboard-v$VERSION"
STAGE="dist/$NAME"

rm -rf "$STAGE" "dist/$NAME.zip"
mkdir -p "$STAGE"

# copy everything the app needs, then drop anything that must not ship
for f in app.py platforms.py collector.py smcscan.c install.py uninstall.py \
         README.md LICENSE config.example.json make-release.sh .gitignore \
         install.command install.sh install.bat; do
  [ -f "$f" ] && cp "$f" "$STAGE/"
done
mkdir -p "$STAGE/static" "$STAGE/wizard" "$STAGE/tests"
cp static/*.html static/*.css static/*.js "$STAGE/static/" 2>/dev/null || true
cp wizard/*.html wizard/*.css wizard/*.js "$STAGE/wizard/"
cp tests/verify.py "$STAGE/tests/"

# belt and braces: nothing from this list can survive into the stage
find "$STAGE" \( -name '.DS_Store' -o -name '*.pyc' -o -name '*.log' \
  -o -name 'htpasswd' -o -name 'smcscan' -o -name 'config.json' \) -delete
rm -rf "$STAGE/__pycache__" "$STAGE"/*/__pycache__

(cd dist && zip -q -r -X "$NAME.zip" "$NAME")

if [ "${1:-}" = "--check" ]; then
  unzip -l "dist/$NAME.zip"
  echo
  echo "release: dist/$NAME.zip  ($(du -h "dist/$NAME.zip" | cut -f1))"
fi
