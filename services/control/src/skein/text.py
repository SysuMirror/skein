"""Shared text helpers: secret redaction, SQL LIKE escaping and trigger titles.

Redaction lives here rather than in ``context.py`` so memory, observations, watchdog and
context bundles share one secret-pattern list without circular imports.
"""

from __future__ import annotations

import re
import sqlite3

from skein import db

_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bskein_ct_[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bsnt_[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bwhsec_[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{16,}"),
)


def redact(text: object) -> str:
    """Replace secret-shaped substrings with ``[redacted]``."""
    value = str(text or "")
    for pattern in _SECRET_PATTERNS:
        value = pattern.sub("[redacted]", value)
    return value


def escape_like(value: str) -> str:
    """Escape ``%``, ``_`` and backslash for ``LIKE ... ESCAPE '\\'``."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def trigger_title(row: sqlite3.Row) -> str:
    """Best available title for a stored trigger (queued rows lack a title column)."""
    try:
        payload = db.json_object(row["payload"])
    except (IndexError, KeyError):
        payload = {}
    meta = payload.get("_skein") if isinstance(payload.get("_skein"), dict) else {}
    stored = meta.get("title") if isinstance(meta.get("title"), str) else ""
    if stored.strip():
        return stored.strip()[:200]
    text = " ".join(str(row["text"] or "").split())
    if text:
        return text[:120]
    try:
        fallback = str(row["external_id"] or "")
    except (IndexError, KeyError):
        try:
            fallback = str(row["trigger_id"] or "")
        except (IndexError, KeyError):
            fallback = ""
    return f"Trigger {fallback}"[:200]
