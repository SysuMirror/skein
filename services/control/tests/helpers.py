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
from skein.node_tokens import NodeTokenStore

TOKEN = "unit-token"
NODE_TOKEN = "unit-node-token"
NODE_ID = "n1"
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
    node_tokens = kwargs.pop("node_tokens", None)
    if node_tokens is None:
        node_tokens = NodeTokenStore(conn)
        node_tokens.declare(NODE_ID, kwargs.pop("node_token", NODE_TOKEN))
    app = create_app(
        conn,
        str(tmp_path / "blobs"),
        kwargs.pop("token", TOKEN),
        node_tokens=node_tokens,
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


def seed_runbook(
    conn,
    *,
    service_id: str,
    environment: str = "",
    title: str = "runbook",
    preconditions=None,
    actions=None,
    rollback=None,
    observe_window_s: int = 300,
    max_attempts: int = 3,
    enable: bool = True,
) -> tuple[str, int]:
    """Insert one runbook version directly (there is no authoring API yet)."""
    import time
    import uuid

    now = time.time()
    runbook_id = "rb-" + uuid.uuid4().hex[:8]
    conn.execute(
        "INSERT INTO runbooks (id, service_id, environment, title, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (runbook_id, service_id, environment, title, now, now),
    )
    conn.execute(
        "INSERT INTO runbook_versions"
        " (runbook_id, version, state, preconditions, actions, rollback, escalation,"
        "  approval, observe_window_s, max_attempts, created_at)"
        " VALUES (?, 1, ?, ?, ?, ?, '', '', ?, ?, ?)",
        (
            runbook_id,
            "enabled" if enable else "draft",
            json.dumps(preconditions or []),
            json.dumps(actions or []),
            json.dumps(rollback or []),
            observe_window_s,
            max_attempts,
            now,
        ),
    )
    return runbook_id, 1


def draft_runbook_version(
    conn,
    runbook_id: str,
    *,
    preconditions=None,
    actions=None,
    rollback=None,
    observe_window_s: int = 300,
    max_attempts: int = 3,
) -> int:
    """Append a draft version to an existing runbook; returns its version number."""
    import time

    version = int(
        conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM runbook_versions WHERE runbook_id = ?",
            (runbook_id,),
        ).fetchone()[0]
    )
    conn.execute(
        "INSERT INTO runbook_versions"
        " (runbook_id, version, state, preconditions, actions, rollback, escalation,"
        "  approval, observe_window_s, max_attempts, created_at)"
        " VALUES (?, ?, 'draft', ?, ?, ?, '', '', ?, ?, ?)",
        (
            runbook_id,
            version,
            json.dumps(preconditions or []),
            json.dumps(actions or []),
            json.dumps(rollback or []),
            observe_window_s,
            max_attempts,
            time.time(),
        ),
    )
    return version
