"""Trusted reverse-proxy authentication.

The deployment's ingress (oauth2-proxy, Authelia, Cloudflare Access, an internal gateway)
authenticates the person and forwards identity headers. Skein trusts them only when this
provider is explicitly enabled, and optionally only when the proxy also presents a shared
secret header.
"""

from __future__ import annotations

from typing import Any

from skein.auth import Principal, token_matches
from skein.auth_providers.claims import principal_from_claims

SECRET_HEADER = "X-Skein-Auth-Secret"


class HeaderAuthenticator:
    name = "headers"

    def __init__(self, config: Any) -> None:
        self.login_url = config.auth_login_url
        self.logout_url = config.auth_logout_url
        self.session_cookie = config.auth_session_cookie
        self._config = config
        self._secret = config.auth_proxy_secret

    async def authenticate(self, request: Any) -> Principal | None:
        if self._secret and not token_matches(
            request.headers.get(SECRET_HEADER), self._secret
        ):
            return None
        user = request.headers.get(self._config.auth_header_user, "").strip()
        if not user:
            return None
        claims = {
            "sub": user,
            "name": request.headers.get(self._config.auth_header_name, ""),
            "email": request.headers.get(self._config.auth_header_email, ""),
            self._config.auth_groups_field: request.headers.get(
                self._config.auth_header_groups, ""
            ),
            self._config.auth_role_field: request.headers.get(
                self._config.auth_header_role, ""
            ),
            "internal": True,
        }
        return principal_from_claims(
            claims,
            provider=self.name,
            config=self._config,
            default_internal=True,
        )


__all__ = ["SECRET_HEADER", "HeaderAuthenticator"]
