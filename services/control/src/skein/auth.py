"""Authentication primitives shared by the middleware and external authenticators.

Skein does not authenticate people itself: an authenticator (built-in or plugin) resolves a
request to an :class:`Principal`. Authorization stays in ``skein.access`` and only looks at
``Principal.kind`` and ``Principal.role``.
"""

from __future__ import annotations

import hmac
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

from skein import access
from skein.access import MACHINE, SESSION

CURRENT_PRINCIPAL: ContextVar[Principal | None] = ContextVar("skein_principal", default=None)

MACHINE_SUB = "skein:machine"


class AuthUnavailable(Exception):
    """The external authenticator is unreachable / rate limited / returned 5xx."""


class AuthRejected(Exception):
    """The request carries no valid identity, or the identity is not allowed in."""

    def __init__(self, code: str, status: int = 401) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


def token_matches(presented: object, expected: str) -> bool:
    """Constant-time token comparison; non-ASCII input is fine."""
    if not isinstance(presented, str):
        return False
    return hmac.compare_digest(presented.encode(), (expected or "").encode())


@dataclass(frozen=True)
class Principal:
    """A resolved caller.

    ``sub`` / ``name`` / ``email`` / ``groups`` come from the external identity system.
    ``role`` is the authorization role mapped by the authenticator; ``kind`` separates a
    signed-in person from a machine token.
    """

    sub: str
    name: str = ""
    email: str = ""
    picture: str = ""
    groups: tuple[str, ...] = ()
    kind: str = SESSION
    role: str | None = None
    provider: str = ""

    @property
    def label(self) -> str:
        return self.name or self.email or self.sub

    @property
    def is_machine(self) -> bool:
        return self.kind == MACHINE

    @property
    def is_signed_in(self) -> bool:
        return self.kind == SESSION

    @property
    def admin(self) -> bool:
        return access.at_least(self.role, access.ADMIN)

    @property
    def super_admin(self) -> bool:
        return self.role == access.OWNER

    def allows(self, permission: str) -> bool:
        return access.allows(self.kind, self.role, permission)

    def permissions(self) -> list[str]:
        return access.permissions_of(self.kind, self.role)

    def as_dict(self) -> dict[str, Any]:
        return {
            "sub": self.sub,
            "name": self.name,
            "email": self.email,
            "picture": self.picture,
            "groups": list(self.groups),
            "role": self.role,
            "admin": self.admin,
            "super_admin": self.super_admin,
        }

    @classmethod
    def machine(cls) -> Principal:
        return cls(sub=MACHINE_SUB, name="machine", kind=MACHINE, role="machine")


class Authenticator(Protocol):
    """Resolve an HTTP request to a Principal, or None when it carries no identity.

    Implementations may raise :class:`AuthUnavailable` when their upstream is down and
    :class:`AuthRejected` when the identity exists but is not allowed in.

    Optional members:

    ``login_url`` / ``logout_url``   browser locations for the console (plain attributes).
    ``session_cookie``               cookie the middleware should protect against cross-site
                                     writes and clear on logout.
    ``async logout(request)``        server-side revoke on logout; may return a redirect URL.
    ``async aclose()``               release upstream clients on shutdown.
    """

    name: str

    async def authenticate(self, request: Any) -> Principal | None: ...


__all__ = [
    "CURRENT_PRINCIPAL",
    "MACHINE",
    "MACHINE_SUB",
    "SESSION",
    "AuthRejected",
    "AuthUnavailable",
    "Authenticator",
    "Principal",
    "token_matches",
]
