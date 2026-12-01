"""One authentication middleware for the whole control plane.

It resolves the caller once per request, then the permission dependencies in ``skein.api``
only look at ``request.state.principal``. Public connector traffic, node registration and
the static console bundle are exempt; the console's own API reads the same principal.
"""

from __future__ import annotations

import json
from typing import Any

from skein.auth import (
    Authenticator,
    AuthRejected,
    AuthUnavailable,
    Principal,
    token_matches,
)

PUBLIC_PREFIXES = (
    "/health",
    "/metrics",
    "/api/v1",
    "/api/agent/channel",
    "/api/session",
    "/internal/worker/turn",
    "/console",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/favicon.ico",
)
PUBLIC_EXACT = ("/",)


def _header(scope: Any, name: str) -> str:
    for key, value in scope.get("headers") or []:
        key_text = key.decode("latin-1") if isinstance(key, bytes) else str(key)
        if key_text.lower() == name:
            return value.decode("latin-1") if isinstance(value, bytes) else str(value)
    return ""


def _public(path: str) -> bool:
    if path in PUBLIC_EXACT:
        return True
    return any(path == prefix or path.startswith(f"{prefix}/") for prefix in PUBLIC_PREFIXES)


async def _reply(send: Any, status: int, detail: str) -> None:
    raw = json.dumps({"detail": detail}, ensure_ascii=False).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(raw)).encode()),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": raw})


class AuthMiddleware:
    def __init__(
        self,
        app: Any,
        authenticator: Authenticator | None,
        machine_token: str,
    ) -> None:
        self.app = app
        self.authenticator = authenticator
        self.machine_token = machine_token

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        if _public(path):
            if path.startswith("/api/session/logout"):
                await self.app(scope, receive, send)
            elif path.startswith("/api/session"):
                await self._session_path(scope, receive, send)
            else:
                await self.app(scope, receive, send)
            return
        if not path.startswith("/internal"):
            await self.app(scope, receive, send)
            return
        try:
            principal = await self._principal(scope)
        except AuthRejected as exc:
            await _reply(send, exc.status, exc.code)
            return
        except AuthUnavailable:
            await _reply(send, 503, "auth_unavailable")
            return
        if principal is None:
            await _reply(send, 401, "sign_in_required")
            return
        scope.setdefault("state", {})["principal"] = principal
        await self.app(scope, receive, send)

    async def _session_path(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            principal = (
                await self._principal(scope) if self.authenticator is not None else None
            )
        except AuthRejected as exc:
            await _reply(send, exc.status, exc.code)
            return
        except AuthUnavailable:
            await _reply(send, 503, "auth_unavailable")
            return
        scope.setdefault("state", {})["principal"] = principal
        await self.app(scope, receive, send)

    async def _principal(self, scope: Any) -> Principal | None:
        master = _header(scope, "x-skein-token")
        if master:
            if not token_matches(master, self.machine_token):
                raise AuthRejected("invalid_token", 401)
            return Principal.machine()
        authorization = _header(scope, "authorization")
        if authorization.lower().startswith("bearer skein_ct_"):
            raise AuthRejected("connector_key_not_allowed", 403)
        if self.authenticator is None:
            raise AuthRejected("auth_not_configured", 503)
        return await self.authenticator.authenticate(_Request(scope))


class _Request:
    """Minimal request surface authenticators need: headers and cookies."""

    def __init__(self, scope: Any) -> None:
        self.scope = scope
        self.headers = _Headers(scope)
        self.cookies = self.headers.cookies()


class _Headers:
    def __init__(self, scope: Any) -> None:
        self._items: dict[str, str] = {}
        for key, value in scope.get("headers") or []:
            key_text = key.decode("latin-1") if isinstance(key, bytes) else str(key)
            value_text = value.decode("latin-1") if isinstance(value, bytes) else str(value)
            self._items.setdefault(key_text.lower(), value_text)

    def get(self, name: str, default: str = "") -> str:
        return self._items.get(name.lower(), default)

    def cookies(self) -> dict[str, str]:
        raw = self.get("cookie")
        found: dict[str, str] = {}
        for part in raw.split(";"):
            key, separator, value = part.strip().partition("=")
            if separator and key:
                found[key.strip()] = value.strip()
        return found


__all__ = ["PUBLIC_EXACT", "PUBLIC_PREFIXES", "AuthMiddleware"]
