#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

if [ -n "${SKEIN_DEPLOY_ENTRYPOINT:-}" ]; then
  exec "$SKEIN_DEPLOY_ENTRYPOINT" "$ROOT"
fi

if [ -d "$ROOT/services/console" ] && command -v npm >/dev/null 2>&1; then
  bash "$ROOT/deploy/scripts/build-console.sh" "$ROOT/services/console"
fi

export PYTHONPATH="$ROOT/services/control/src${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m skein serve
