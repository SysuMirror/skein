"""Durable Router memory: scoped notes with redaction, TTL, dedup keys and keyword recall.

Memory is a small, explicit table rather than a second conversation store: the Router (or
an operator through the internal API) writes a fact, preference or decision under a scope
(global, thread or ticket); recall searches active entries by words/tags; context bundles
inline the entries relevant to one ticket. Secret-shaped text is redacted before storage.
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from skein import db, store

SCOPES = ("global", "thread", "ticket")
MAX_CONTENT_CHARS = 4000
MAX_TAGS = 10
MAX_KEY_CHARS = 120
MAX_TTL_S = 10 * 365 * 86400


def _redact(text: object) -> str:
    from skein.context import redact

    return redact(text)


def _clean_tags(raw: object) -> list[str]:
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",")]
    elif isinstance(raw, (list, tuple)):
        items = [str(part).strip() for part in raw]
    else:
        items = []
    out: list[str] = []
    for item in items:
        clean = " ".join(_redact(item).split())[:40]
        if clean and clean not in out:
            out.append(clean)
        if len(out) >= MAX_TAGS:
            break
    return out


def _clean_refs(raw: object) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for key, value in list(raw.items())[:20]:
        name = str(key).strip()[:40]
        if not name:
            continue
        if isinstance(value, (int, float, bool)) or value is None:
            out[name] = value
        else:
            out[name] = _redact(str(value))[:200]
    return out


def resolve_scope_id(conn: sqlite3.Connection, scope: str, scope_id: str) -> str:
    if scope == "global":
        return ""
    raw = str(scope_id or "").strip()
    if not raw:
        raise ValueError(f"scope_id is required for {scope} scope")
    if scope == "ticket":
        ticket = store.ticket_ref(conn, raw)
        if ticket is None:
            raise ValueError("scope ticket not found")
        return str(ticket["id"])
    if scope == "thread":
        row = conn.execute(
            "SELECT id FROM threads WHERE id = ? OR thread_key = ? LIMIT 1",
            (raw, raw),
        ).fetchone()
        if row is None:
            raise ValueError("scope thread not found")
        return str(row["id"])
    raise ValueError(f"scope must be one of {', '.join(SCOPES)}")


def _row(row: sqlite3.Row, *, snippet_chars: int = 0) -> dict:
    content = str(row["content"])
    item = {
        "id": str(row["id"]),
        "scope": str(row["scope"]),
        "scope_id": str(row["scope_id"] or ""),
        "key": str(row["key"] or ""),
        "content": content[:1200] if snippet_chars else content,
        "tags": db.json_list(row["tags"]),
        "refs": db.json_object(row["refs"]),
        "source": str(row["source"] or ""),
        "confidence": float(row["confidence"] or 0),
        "created_by": str(row["created_by"] or ""),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "expires_at": row["expires_at"],
    }
    if snippet_chars:
        compact = " ".join(content.split())
        item["snippet"] = (
            compact[: snippet_chars - 1] + "…"
            if len(compact) > snippet_chars
            else compact
        )
    return item


def remember(
    conn: sqlite3.Connection,
    content: str,
    *,
    scope: str = "global",
    scope_id: str = "",
    key: str = "",
    tags: object = None,
    refs: object = None,
    confidence: float = 1.0,
    ttl_s: float | None = None,
    source: str = "router",
    actor: str = "",
) -> dict:
    """Create or update one active memory; a non-empty key upserts within its scope."""
    clean_scope = str(scope or "global").strip().lower()
    if clean_scope not in SCOPES:
        raise ValueError(f"scope must be one of {', '.join(SCOPES)}")
    clean_content = _redact(str(content or "").strip())
    if not clean_content:
        raise ValueError("content is required")
    if len(clean_content) > MAX_CONTENT_CHARS:
        raise ValueError(f"content is at most {MAX_CONTENT_CHARS} characters")
    clean_scope_id = resolve_scope_id(conn, clean_scope, scope_id)
    clean_key = " ".join(str(key or "").split())[:MAX_KEY_CHARS]
    clean_tags = _clean_tags(tags)
    clean_refs = _clean_refs(refs)
    try:
        confidence_value = max(0.0, min(float(confidence), 1.0))
    except (TypeError, ValueError):
        confidence_value = 1.0
    expires_at: float | None = None
    if ttl_s is not None:
        try:
            ttl = float(ttl_s)
        except (TypeError, ValueError) as exc:
            raise ValueError("ttl_s must be a positive number") from exc
        if not 0 < ttl <= MAX_TTL_S:
            raise ValueError("ttl_s is out of range")
        expires_at = time.time() + ttl
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = None
        if clean_key:
            existing = conn.execute(
                "SELECT * FROM memories WHERE scope = ? AND scope_id = ? AND key = ?"
                " AND deleted_at IS NULL",
                (clean_scope, clean_scope_id, clean_key),
            ).fetchone()
        if existing is not None:
            memory_id = str(existing["id"])
            conn.execute(
                "UPDATE memories SET content = ?, tags = ?, refs = ?, source = ?,"
                " confidence = ?, created_by = ?, updated_at = ?, expires_at = ?"
                " WHERE id = ?",
                (
                    clean_content,
                    json.dumps(clean_tags, ensure_ascii=False),
                    json.dumps(clean_refs, ensure_ascii=False),
                    source.strip()[:32] or "router",
                    confidence_value,
                    actor.strip()[:120] or str(existing["created_by"] or ""),
                    now,
                    expires_at,
                    memory_id,
                ),
            )
            verb = "memory.update"
        else:
            memory_id = db.new_id()
            conn.execute(
                "INSERT INTO memories"
                " (id, scope, scope_id, key, content, tags, refs, source, confidence,"
                "  created_by, created_at, updated_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    memory_id,
                    clean_scope,
                    clean_scope_id,
                    clean_key,
                    clean_content,
                    json.dumps(clean_tags, ensure_ascii=False),
                    json.dumps(clean_refs, ensure_ascii=False),
                    source.strip()[:32] or "router",
                    confidence_value,
                    actor.strip()[:120],
                    now,
                    now,
                    expires_at,
                ),
            )
            verb = "memory.create"
        db.record_audit(
            conn,
            actor.strip()[:120] or "memory",
            verb,
            {
                "memory_id": memory_id,
                "scope": clean_scope,
                "scope_id": clean_scope_id,
                "key": clean_key,
            },
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
    return _row(row)


def recall(
    conn: sqlite3.Connection,
    query: str = "",
    *,
    scope: str = "",
    scope_id: str = "",
    tag: str = "",
    limit: int = 5,
    now: float | None = None,
) -> list[dict]:
    """Keyword recall over active, unexpired memories (every query word must match)."""
    now = now if now is not None else time.time()
    clauses = [
        "deleted_at IS NULL",
        "(expires_at IS NULL OR expires_at > ?)",
    ]
    params: list[object] = [now]
    clean_scope = str(scope or "").strip().lower()
    if clean_scope:
        if clean_scope not in SCOPES:
            raise ValueError(f"scope must be one of {', '.join(SCOPES)}")
        clauses.append("scope = ?")
        params.append(clean_scope)
        if clean_scope != "global":
            try:
                normalized = resolve_scope_id(conn, clean_scope, scope_id)
            except ValueError:
                return []
            clauses.append("scope_id = ?")
            params.append(normalized)
    if tag:
        clauses.append("tags LIKE ? ESCAPE '\\'")
        escaped_tag = _like_escape(_redact(tag).strip()[:40])
        params.append(f'%"{escaped_tag}"%')
    words = " ".join(str(query or "").split()).split()[:6]
    clean_words = [_redact(word) for word in words if _redact(word).strip()]
    if clean_words:
        # Any query word may match (so mixed-language or imperfect queries still recall);
        # candidates are ranked by how many distinct words they match, then recency.
        any_clauses: list[str] = []
        for word in clean_words:
            like = f"%{_like_escape(word)}%"
            any_clauses.append(
                "(key LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\'"
                " OR tags LIKE ? ESCAPE '\\')"
            )
            params.extend([like, like, like])
        clauses.append("(" + " OR ".join(any_clauses) + ")")
    size = max(1, min(int(limit), 20))
    rows = conn.execute(
        "SELECT * FROM memories WHERE "
        + " AND ".join(clauses)
        + " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
        (*params, 100 if clean_words else size),
    ).fetchall()
    if not clean_words:
        return [_row(row, snippet_chars=220) for row in rows[:size]]
    scored: list[tuple[int, float, sqlite3.Row]] = []
    for row in rows:
        haystack = " ".join(
            (
                str(row["key"] or ""),
                str(row["content"] or ""),
                " ".join(str(item) for item in db.json_list(row["tags"])),
            )
        ).lower()
        score = sum(1 for word in clean_words if word.lower() in haystack)
        if score > 0:
            scored.append((score, float(row["updated_at"] or 0), row))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [_row(row, snippet_chars=220) for _, _, row in scored[:size]]


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_memories(
    conn: sqlite3.Connection,
    *,
    scope: str = "",
    scope_id: str = "",
    tag: str = "",
    limit: int = 50,
    include_deleted: bool = False,
    now: float | None = None,
) -> list[dict]:
    now = now if now is not None else time.time()
    clauses = ["(expires_at IS NULL OR expires_at > ?)"]
    params: list[object] = [now]
    if not include_deleted:
        clauses.append("deleted_at IS NULL")
    if scope:
        clauses.append("scope = ?")
        params.append(scope)
        if scope_id:
            clauses.append("scope_id = ?")
            params.append(scope_id)
    if tag:
        clauses.append("tags LIKE ? ESCAPE '\\'")
        params.append(f'%"{_like_escape(tag)}"%')
    size = max(1, min(int(limit), 200))
    rows = conn.execute(
        "SELECT * FROM memories WHERE "
        + " AND ".join(clauses)
        + " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
        (*params, size),
    ).fetchall()
    return [_row(row) for row in rows]


def forget(conn: sqlite3.Connection, memory_id: str, *, actor: str = "") -> bool:
    now = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        changed = conn.execute(
            "UPDATE memories SET deleted_at = ?, deleted_by = ?, updated_at = ?"
            " WHERE id = ? AND deleted_at IS NULL",
            (now, actor.strip()[:120], now, memory_id),
        ).rowcount
        if changed:
            db.record_audit(
                conn,
                actor.strip()[:120] or "memory",
                "memory.delete",
                {"memory_id": memory_id},
            )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return changed == 1


def for_ticket(
    conn: sqlite3.Connection,
    ticket_id: str,
    thread_id: str = "",
    *,
    limit: int = 5,
    now: float | None = None,
) -> list[dict]:
    """Active memories scoped to one ticket, its thread or global, newest first."""
    now = now if now is not None else time.time()
    clauses = [
        "deleted_at IS NULL",
        "(expires_at IS NULL OR expires_at > ?)",
        "((scope = 'global') OR (scope = 'ticket' AND scope_id = ?)"
        + (" OR (scope = 'thread' AND scope_id = ?))" if thread_id else ")"),
    ]
    params: list[object] = [now, ticket_id]
    if thread_id:
        params.append(thread_id)
    rows = conn.execute(
        "SELECT * FROM memories WHERE "
        + " AND ".join(clauses)
        + " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
        (*params, max(1, min(int(limit), 20))),
    ).fetchall()
    return [_row(row, snippet_chars=240) for row in rows]
