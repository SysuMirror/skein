@echo off
cd /d "%~dp0"
set "SKEIN_DB=%~dp0data\console-preview.db"
set "SKEIN_BLOB_ROOT=%~dp0data\blobs"
set "SKEIN_TOKEN=dev"
set "SKEIN_NODE_TOKEN=dev-node"
set "SKEIN_PUBLIC_URL=http://127.0.0.1:7800"
set "SKEIN_SESSION_COOKIE_SECURE=0"
python -m skein
