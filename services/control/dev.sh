#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
export PYTHONPATH=src
export SKEIN_DB="${SKEIN_DB:-data/console-preview.db}"
export SKEIN_BLOB_ROOT="${SKEIN_BLOB_ROOT:-data/blobs}"
export SKEIN_TOKEN="${SKEIN_TOKEN:-dev}"
export SKEIN_NODE_TOKEN="${SKEIN_NODE_TOKEN:-dev-node}"
export SKEIN_PUBLIC_URL="${SKEIN_PUBLIC_URL:-http://127.0.0.1:7800}"
export SKEIN_SESSION_COOKIE_SECURE="${SKEIN_SESSION_COOKIE_SECURE:-0}"
exec python -m skein
