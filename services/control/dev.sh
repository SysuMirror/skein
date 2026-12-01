#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
export PYTHONPATH=src
export SKEIN_DB="${SKEIN_DB:-data/console-preview.db}"
export SKEIN_BLOB_ROOT="${SKEIN_BLOB_ROOT:-data/blobs}"
export SKEIN_TOKEN="${SKEIN_TOKEN:-dev}"
if [ -z "${SKEIN_NODE_TOKENS:-}" ]; then
  export SKEIN_NODE_TOKENS='{"node-local":"dev-node"}'
fi
export SKEIN_PUBLIC_URL="${SKEIN_PUBLIC_URL:-http://127.0.0.1:7800}"
export SKEIN_AUTH_PROVIDER="${SKEIN_AUTH_PROVIDER:-http}"
export SKEIN_AUTH_VERIFY_URL="${SKEIN_AUTH_VERIFY_URL:-http://127.0.0.1:13099/session/verify}"
export SKEIN_AUTH_REVOKE_URL="${SKEIN_AUTH_REVOKE_URL:-http://127.0.0.1:13099/session/revoke}"
export SKEIN_AUTH_SESSION_COOKIE="${SKEIN_AUTH_SESSION_COOKIE:-dev_sid}"
export SKEIN_AUTH_LOGIN_URL="${SKEIN_AUTH_LOGIN_URL:-http://localhost:13099/login}"
export SKEIN_AUTH_LOGOUT_URL="${SKEIN_AUTH_LOGOUT_URL:-http://localhost:13099/logout}"
export SKEIN_AUTH_DEFAULT_ROLE="${SKEIN_AUTH_DEFAULT_ROLE:-member}"
node ../../deploy/dev/mock-auth.mjs &
AUTH_PID=$!
trap 'kill "$AUTH_PID" 2>/dev/null || true' EXIT
python -m skein
