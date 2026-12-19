@echo off
cd /d "%~dp0"
set "PYTHONPATH=src"
if "%SKEIN_DB%"=="" set "SKEIN_DB=%~dp0data\dev.db"
if "%SKEIN_TOKEN%"=="" set "SKEIN_TOKEN=dev-token"
if "%SKEIN_AUTH_PROVIDER%"=="" set "SKEIN_AUTH_PROVIDER=http"
if "%SKEIN_AUTH_VERIFY_URL%"=="" set "SKEIN_AUTH_VERIFY_URL=http://127.0.0.1:13099/session/verify"
if "%SKEIN_AUTH_REVOKE_URL%"=="" set "SKEIN_AUTH_REVOKE_URL=http://127.0.0.1:13099/session/revoke"
if "%SKEIN_AUTH_SESSION_COOKIE%"=="" set "SKEIN_AUTH_SESSION_COOKIE=dev_sid"
if "%SKEIN_AUTH_LOGIN_URL%"=="" set "SKEIN_AUTH_LOGIN_URL=http://localhost:13099/login"
if "%SKEIN_AUTH_LOGOUT_URL%"=="" set "SKEIN_AUTH_LOGOUT_URL=http://localhost:13099/logout"
if "%SKEIN_AUTH_DEFAULT_ROLE%"=="" set "SKEIN_AUTH_DEFAULT_ROLE=member"
start "" /b node "%~dp0..\..\deploy\dev\mock-auth.mjs"
python -m skein
