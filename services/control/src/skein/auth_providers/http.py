"""External session verifier: call a deployment's own auth API on every new session.

This is the UniSSO-style integration. The contract is deliberately small:

- the browser holds a session cookie whose name the deployment configures;
- Skein POSTs that session value to ``SKEIN_AUTH_VERIFY_URL`` (JSON or form), optionally
  with a client id/secret;
- a 200 response carries ``{"sub", "name", "email", "role"/"groups"/admin flags}`` or the
  same object under ``{"user": ...}``;
- 401/403/404 means "not signed in"; 429/5xx/network means "auth service unavailable".

No vendor endpoint or cookie name is hard-coded; a UniSSO deployment points these settings
at ``/api/oauth/session/verify`` and ``unisso_sid``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx

from skein.auth import AuthRejected, AuthUnavailable, Principal
from skein.auth_providers.claims import principal_from_claims

UNAVAILABLE_TTL_S = 5.0
CACHE_MAX = 512


@dataclass(frozen=True)
class _Cached:
    principal: Principal | None
    expires_at: float
    code: str = ""
    status: int = 401
    unavailable: bool = False


class HTTPAuthenticator:
    name = "http"

    def __init__(self, config: Any, client: httpx.AsyncClient | None = None) -> None:
        self.verify_url = config.auth_verify_url
        self.revoke_url = config.auth_revoke_url
        self.session_cookie = config.auth_session_cookie
        self.login_url = config.auth_login_url
        self.logout_url = config.auth_logout_url
        self.verify_format = config.auth_verify_format
        self.client_id = config.auth_client_id
        self.client_secret = config.auth_client_secret
        self.timeout = config.auth_timeout_s
        self.cache_ttl = config.auth_cache_ttl_s
        self._config = config
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=self.timeout)
        self._cache: dict[str, _Cached] = {}

    async def authenticate(self, request: Any) -> Principal | None:
        session = request.cookies.get(self.session_cookie)
        if not session:
            return None
        now = time.monotonic()
        cached = self._cache.get(session)
        if cached is not None and cached.expires_at > now:
            return self._replay(cached)
        try:
            claims = await self._verify(session)
        except AuthUnavailable:
            self._remember(session, _Cached(None, now + UNAVAILABLE_TTL_S, unavailable=True))
            raise
        if claims is None:
            self._remember(session, _Cached(None, now + self.cache_ttl))
            return None
        try:
            principal = principal_from_claims(claims, provider=self.name, config=self._config)
        except AuthRejected as exc:
            self._remember(
                session,
                _Cached(None, now + self.cache_ttl, code=exc.code, status=exc.status),
            )
            raise
        self._remember(session, _Cached(principal, now + self.cache_ttl))
        return principal

    async def logout(self, request: Any) -> str:
        session = request.cookies.get(self.session_cookie)
        if session and self.revoke_url:
            try:
                await self._post(self.revoke_url, session)
            except (AuthUnavailable, httpx.HTTPError):  # logout must not fail the browser
                pass
        self._cache.pop(session or "", None)
        return self.logout_url

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _remember(self, session: str, entry: _Cached) -> None:
        if len(self._cache) >= CACHE_MAX:
            for key in list(self._cache)[: CACHE_MAX // 4]:
                self._cache.pop(key, None)
        self._cache[session] = entry

    def _replay(self, cached: _Cached) -> Principal | None:
        if cached.unavailable:
            raise AuthUnavailable("auth service unavailable")
        if cached.principal is None and cached.code:
            raise AuthRejected(cached.code, cached.status)
        return cached.principal

    async def _verify(self, session: str) -> dict | None:
        try:
            response = await self._post(self.verify_url, session)
        except (httpx.TimeoutException, httpx.HTTPError) as exc:
            raise AuthUnavailable(str(exc)) from exc
        if response.status_code in (401, 403, 404):
            return None
        if response.status_code == 429 or response.status_code >= 500:
            raise AuthUnavailable(f"auth service returned {response.status_code}")
        if response.status_code != 200:
            return None
        try:
            data = response.json()
        except ValueError as exc:
            raise AuthUnavailable("auth service returned invalid JSON") from exc
        return data if isinstance(data, dict) else None

    async def _post(self, url: str, session: str) -> httpx.Response:
        payload: dict[str, str] = {"session": session}
        if self.client_id:
            payload["client_id"] = self.client_id
        if self.client_secret:
            payload["client_secret"] = self.client_secret
        if self.verify_format == "form":
            return await self._client.post(url, data=payload)
        return await self._client.post(url, json=payload)


__all__ = ["HTTPAuthenticator"]
