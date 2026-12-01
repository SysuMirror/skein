"""Transcript store: index rows in the domain database, bytes in content-addressed files.

A transcript turn is keyed by ``(worker_id, turn_index)``. Uploading the same turn with the
same hash is idempotent; a different hash is a conflict, because it means two writers
disagree about the worker's history.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path


class TurnConflict(RuntimeError):
    pass


@dataclass(frozen=True)
class Turn:
    worker_id: str
    ticket_id: str
    turn_index: int
    sha256: str
    bytes: int
    head_sha: str | None
    branch: str | None


def blob_path(root: Path, sha256: str) -> Path:
    return Path(root) / sha256[:2] / sha256[2:]


def put_blob(root: Path, data: bytes) -> tuple[str, int]:
    sha = hashlib.sha256(data).hexdigest()
    path = blob_path(root, sha)
    if path.exists():
        return sha, path.stat().st_size
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return sha, len(data)


def get_blob(root: Path, sha256: str) -> bytes:
    return blob_path(root, sha256).read_bytes()


class TranscriptStore:
    def __init__(self, conn: sqlite3.Connection, root: str | Path) -> None:
        self._conn = conn
        self._root = Path(root)

    def append_turn(
        self,
        worker_id: str,
        ticket_id: str,
        turn_index: int,
        data: bytes,
        head_sha: str | None = None,
        branch: str | None = None,
    ) -> Turn:
        sha, size = put_blob(self._root, data)
        row = self._conn.execute(
            "SELECT sha256 FROM transcript_turns WHERE worker_id = ? AND turn_index = ?",
            (worker_id, turn_index),
        ).fetchone()
        if row is not None:
            if row["sha256"] == sha:
                return self._turn(worker_id, turn_index)
            raise TurnConflict(
                f"turn {turn_index} of worker {worker_id} already has {row['sha256'][:12]}"
            )
        now = time.time()
        self._conn.execute(
            "INSERT INTO transcript_turns"
            " (worker_id, ticket_id, turn_index, sha256, bytes, head_sha, branch, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (worker_id, ticket_id, turn_index, sha, size, head_sha, branch, now),
        )
        self._conn.execute(
            "UPDATE workers SET last_seen = ?, updated_at = ? WHERE id = ?",
            (now, now, worker_id),
        )
        return Turn(worker_id, ticket_id, turn_index, sha, size, head_sha, branch)

    def turns(self, worker_id: str) -> list[Turn]:
        rows = self._conn.execute(
            "SELECT worker_id, ticket_id, turn_index, sha256, bytes, head_sha, branch"
            " FROM transcript_turns WHERE worker_id = ? ORDER BY turn_index",
            (worker_id,),
        ).fetchall()
        return [
            Turn(
                row["worker_id"],
                row["ticket_id"],
                row["turn_index"],
                row["sha256"],
                row["bytes"],
                row["head_sha"],
                row["branch"],
            )
            for row in rows
        ]

    def _turn(self, worker_id: str, turn_index: int) -> Turn:
        row = self._conn.execute(
            "SELECT worker_id, ticket_id, turn_index, sha256, bytes, head_sha, branch"
            " FROM transcript_turns WHERE worker_id = ? AND turn_index = ?",
            (worker_id, turn_index),
        ).fetchone()
        return Turn(
            row["worker_id"],
            row["ticket_id"],
            row["turn_index"],
            row["sha256"],
            row["bytes"],
            row["head_sha"],
            row["branch"],
        )
