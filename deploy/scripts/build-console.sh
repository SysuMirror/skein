#!/usr/bin/env bash
# Build the console for a checkout, installing dependencies only when the public
# node_modules tree is missing, incomplete, or does not match package-lock.json.
#
# Usage: build-console.sh <console-dir> [lock-state-file]
# A caller that persists state outside the checkout (for example a private deploy
# wrapper) may pass lock-state-file; it is written only after a successful npm ci.
set -euo pipefail

CONSOLE_DIR="${1:?usage: build-console.sh <console-dir> [lock-state-file]}"
STATE_FILE="${2:-}"

if [ ! -d "$CONSOLE_DIR" ] || ! command -v npm >/dev/null 2>&1; then
  exit 0
fi

cd "$CONSOLE_DIR"
LOCK_HASH="$(sha256sum package-lock.json | awk '{print $1}')"

needs_install=1
if [ -n "$STATE_FILE" ] \
  && [ -x node_modules/.bin/vue-tsc ] \
  && [ -f node_modules/.package-lock.json ] \
  && [ -f "$STATE_FILE" ] \
  && [ "$(cat "$STATE_FILE")" = "$LOCK_HASH" ]; then
  needs_install=0
fi

if [ "$needs_install" -eq 1 ]; then
  npm ci --no-audit --no-fund
  if [ -n "$STATE_FILE" ]; then
    printf '%s\n' "$LOCK_HASH" > "$STATE_FILE"
  fi
fi

npm run build
