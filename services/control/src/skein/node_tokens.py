"""Per-node credentials.

A node token is bound to one node id and can be revoked on its own. It can register that
node and upload transcripts for that node's workers; it cannot claim another node id or
read/write another node's workers.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
from dataclasses import dataclass

from skein import db

PREFIX = "snt_"
ID_PREFIX = "nt_"


@dataclass(frozen=True)
class IssuedNodeToken:
    id: str
    node_id: str
    token: str


@dataclass(frozen=True)
class NodeToken:
    id: str
    node_id: str
    created_at: float
    revoked_at: float | None

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "node_id": self.node_id,
            "created_at": self.created_at,
            "revoked_at": self.revoked_at,
        }


def _digest(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def _validate_node_id(node_id: str) -> str:
    value = (node_id or "").strip()
    if not value or len(value) > 128 or any(char.isspace() for char in value):
        raise ValueError("node_id must be 1-128 characters without whitespace")
    return value


class NodeTokenStore:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def issue(self, node_id: str, actor: str = "skein") -> IssuedNodeToken:
        node_id = _validate_node_id(node_id)
        raw = PREFIX + secrets.token_urlsafe(32)
        token_id = ID_PREFIX + secrets.token_hex(4)
        self._conn.execute(
            "INSERT INTO node_tokens (id, node_id, token_hash, created_at, revoked_at)"
            " VALUES (?, ?, ?, ?, NULL)",
            (token_id, node_id, _digest(raw), time.time()),
        )
        db.record_audit(
            self._conn, actor, "node.token.issue", {"token_id": token_id, "node_id": node_id}
        )
        return IssuedNodeToken(token_id, node_id, raw)

    def declare(self, node_id: str, token: str, actor: str = "env") -> bool:
        """Register a token supplied by configuration; keeps it idempotent."""
        node_id = _validate_node_id(node_id)
        raw = (token or "").strip()
        if not raw:
            raise ValueError("node token is empty")
        digest = _digest(raw)
        row = self._conn.execute(
            "SELECT id, node_id, revoked_at FROM node_tokens WHERE token_hash = ?", (digest,)
        ).fetchone()
        if row is not None:
            if str(row["node_id"]) != node_id:
                raise ValueError(f"token is already bound to node {row['node_id']}")
            # Revocation is permanent for this token. Re-declaring the same environment
            # value after a restart must not revive a credential an operator revoked;
            # issue or rotate a token instead.
            return False
        token_id = ID_PREFIX + secrets.token_hex(4)
        self._conn.execute(
            "INSERT INTO node_tokens (id, node_id, token_hash, created_at, revoked_at)"
            " VALUES (?, ?, ?, ?, NULL)",
            (token_id, node_id, digest, time.time()),
        )
        db.record_audit(
            self._conn, actor, "node.token.declare", {"token_id": token_id, "node_id": node_id}
        )
        return True

    def authenticate(self, token: object) -> str | None:
        if not isinstance(token, str) or not token:
            return None
        row = self._conn.execute(
            "SELECT node_id FROM node_tokens WHERE token_hash = ? AND revoked_at IS NULL",
            (_digest(token),),
        ).fetchone()
        return str(row["node_id"]) if row else None

    def list(self) -> list[NodeToken]:
        rows = self._conn.execute(
            "SELECT id, node_id, created_at, revoked_at FROM node_tokens"
            " ORDER BY created_at, id"
        ).fetchall()
        return [
            NodeToken(
                str(row["id"]),
                str(row["node_id"]),
                float(row["created_at"]),
                float(row["revoked_at"]) if row["revoked_at"] is not None else None,
            )
            for row in rows
        ]

    def rotate(self, node_id: str, actor: str = "skein") -> IssuedNodeToken:
        node_id = _validate_node_id(node_id)
        self._conn.execute(
            "UPDATE node_tokens SET revoked_at = ? WHERE node_id = ? AND revoked_at IS NULL",
            (time.time(), node_id),
        )
        return self.issue(node_id, actor)

    def revoke(self, token_id: str, actor: str = "skein") -> bool:
        cursor = self._conn.execute(
            "UPDATE node_tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (time.time(), token_id),
        )
        if cursor.rowcount != 1:
            return False
        db.record_audit(self._conn, actor, "node.token.revoke", {"token_id": token_id})
        return True


__all__ = ["PREFIX", "IssuedNodeToken", "NodeToken", "NodeTokenStore"]
