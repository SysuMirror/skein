"""Normalize external identity claims into a Principal and map groups to Skein roles.

Every authenticator returns the same shape; the role is decided here so deployments can use
one policy for OIDC-style claims, UniSSO-style flags, or trusted proxy headers.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from skein.access import ADMIN, OWNER, ROLES
from skein.auth import AuthRejected, Principal


def _flag(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _groups(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        raw = value.replace(";", ",").split(",")
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = []
    return tuple(str(item).strip() for item in raw if str(item).strip())


def _first(claims: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if name in claims and claims[name] not in (None, ""):
            return claims[name]
    return None


def _role(claims: Mapping[str, Any], groups: tuple[str, ...], config: Any) -> str:
    declared = str(claims.get(config.auth_role_field) or "").strip().lower()
    if declared in ROLES:
        return declared
    if _flag(_first(claims, "super_admin", "is_super_admin")):
        return OWNER
    if _flag(_first(claims, "admin", "is_admin")):
        return ADMIN
    declared_roles = claims.get("roles")
    if isinstance(declared_roles, (list, tuple, set)):
        roles = {str(item).strip().lower() for item in declared_roles}
        if OWNER in roles:
            return OWNER
        if ADMIN in roles:
            return ADMIN
    if groups and set(groups) & set(config.auth_owner_groups):
        return OWNER
    if groups and set(groups) & set(config.auth_admin_groups):
        return ADMIN
    default = (config.auth_default_role or "").strip().lower()
    return default if default in ROLES else ""


def principal_from_claims(
    claims: Any,
    *,
    provider: str,
    config: Any,
    default_internal: bool = False,
) -> Principal:
    """Turn an external user object into an authorized Principal.

    The HTTP contract accepts either the user object directly or ``{"user": {...}}``.
    A missing subject, a failed internal-account check, or an unmapped role is rejected.
    """
    if not isinstance(claims, Mapping):
        raise AuthRejected("invalid_identity", 401)
    user = claims.get("user")
    if isinstance(user, Mapping):
        claims = user
    sub = str(_first(claims, "sub", "id", "email") or "").strip()
    if not sub:
        raise AuthRejected("invalid_identity", 401)
    internal = _flag(claims.get("internal"), default_internal)
    if config.auth_require_internal and not internal:
        raise AuthRejected("not_internal", 403)
    groups = _groups(claims.get(config.auth_groups_field))
    role = _role(claims, groups, config)
    if not role:
        raise AuthRejected("not_authorized", 403)
    return Principal(
        sub=sub,
        name=str(_first(claims, "name", "display_name", "preferred_username") or ""),
        email=str(_first(claims, "email") or ""),
        picture=str(_first(claims, "picture", "avatar_url") or ""),
        groups=groups,
        role=role,
        provider=provider,
    )


__all__ = ["principal_from_claims"]
