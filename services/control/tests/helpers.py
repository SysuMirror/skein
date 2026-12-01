"""Shared test utilities: build a database, an app, and trusted-header identities."""

from __future__ import annotations

import json
from dataclasses import dataclass

from fastapi.testclient import TestClient

from skein import db
from skein.api import create_app
from skein.auth import Authenticator, Principal
from skein.auth_providers.headers import HeaderAuthenticator
from skein.config import Config

TOKEN = "unit-token"
NODE_TOKEN = "unit-node-token"
DEFAULT = object()

ADMIN = Principal(sub="u1", name="张三", email="a@example.com", role="admin")
MEMBER = Principal(sub="u2", name="李四", email="b@example.com", role="member")
OUTSIDER = Principal(sub="u3", name="王五", email="x@example.com", role="member")
OWNER = Principal(sub="u9", name="老板", email="root@example.com", role="owner")


def header_config(**overrides) -> Config:
    env = {
        "SKEIN_AUTH_PROVIDER": "headers",
        "SKEIN_AUTH_DEFAULT_ROLE": "member",
        **overrides,
    }
    return Config.from_env(env)


def default_authenticator() -> HeaderAuthenticator:
    return HeaderAuthenticator(header_config())


@dataclass
class Rig:
    client: TestClient
    conn: object
    authenticator: Authenticator | None
    config: Config

    def audit(self, action: str) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM audit WHERE action = ? ORDER BY id", (action,))
        return [{**dict(row), "detail": json.loads(row["detail"])} for row in rows]


def make_app(
    tmp_path,
    authenticator=DEFAULT,
    *,
    name: str = "app.db",
    config: Config | None = None,
    **kwargs,
) -> Rig:
    conn = db.connect(tmp_path / name)
    db.migrate(conn)
    if authenticator is DEFAULT:
        authenticator = default_authenticator()
    app = create_app(
        conn,
        str(tmp_path / "blobs"),
        kwargs.pop("token", TOKEN),
        node_token=kwargs.pop("node_token", NODE_TOKEN),
        authenticator=authenticator,
        **kwargs,
    )
    return Rig(TestClient(app), conn, authenticator, config or header_config())


def machine(token: str = TOKEN) -> dict[str, str]:
    return {"X-Skein-Token": token}


def signed_in(sub: str, role: str = "member", groups: str = "") -> dict[str, str]:
    """Headers understood by HeaderAuthenticator."""
    headers = {
        "X-Forwarded-User": sub,
        "X-Forwarded-Role": role,
    }
    if groups:
        headers["X-Forwarded-Groups"] = groups
    return headers
