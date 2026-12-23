#!/usr/bin/env bash
# Build the console and package it inside the control-plane wheel.
# Output: wheelhouse/skein_control-<version>-py3-none-any.whl
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT/services/console"
if [ ! -d node_modules ]; then npm ci; fi
npm run build
DEST="$ROOT/services/control/src/skein/console_dist"
rm -rf "$DEST"
mkdir -p "$DEST"
cp -r dist "$DEST/dist"
cd "$ROOT/services/control"
python -m pip wheel --no-deps -w "$ROOT/wheelhouse" .
echo "wheel written under $ROOT/wheelhouse"
