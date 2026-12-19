"""Outbound status callbacks for connectors, made durable by the outbox table.

A connector registers a callback URL. When a ticket's public status changes, the control
plane updates the ticket and writes one outbox row in the same transaction, so the
notification survives a restart. A background drain posts the signed JSON body and
retries failures with exponential backoff until the row is delivered or exhausts its
attempts. The ticket read API is still the source of truth; a callback is a hint.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import sqlite3
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from skein import db

log = logging.getLogger("skein.notify")

TIMESTAMP_TOLERANCE_S = 300
PUBLIC_STATUS = {"working": "working", "done": "fixed", "rejected": "need_info"}
OUTBOX_KIND = "ticket.status"
OUTBOX_KIND_CANDIDATE = "ticket.candidate"
REPLY_KIND = "thread.reply"
FLUSH_LIMIT = 50
MAX_ATTEMPTS = 10
RETRY_BASE_S = 5
RETRY_CAP_S = 300
MAX_ERROR_CHARS = 300


class ReplyChannel(Protocol):
    """The native channel replies are posted through (GitHub comments today)."""

    def has_marker(self, repo: str, number: int, marker: str) -> bool: ...

    def post_comment(self, repo: str, number: int, body: str) -> None: ...


class ForgeReplyChannel:
    """Adapter: post replies as issue comments through a GitHub forge client."""

    def __init__(self, github: Any) -> None:
        self._github = github

    def has_marker(self, repo: str, number: int, marker: str) -> bool:
        comments = self._github.list_comments(repo, number)
        return any(marker in str(item.get("body") or "") for item in comments)

    def post_comment(self, repo: str, number: int, body: str) -> None:
        self._github.create_comment(repo, number, body)


@dataclass(frozen=True)
class Target:
    url: str
    secret: str = ""


class Channel(Protocol):
    name: str

    def send(self, url: str, payload: dict, secret: str) -> None: ...


def sign(timestamp: int, body: bytes, secret: str) -> str:
    message = f"{timestamp}.".encode() + body
    return "v1=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def verify(timestamp: int, body: bytes, secret: str, signature: str, now: float | None = None) -> bool:
    current = time.time() if now is None else now
    if abs(current - timestamp) > TIMESTAMP_TOLERANCE_S:
        return False
    if not secret or not signature.startswith("v1="):
        return False
    return hmac.compare_digest(sign(timestamp, body, secret), signature)


class WebhookChannel:
    name = "webhook"

    def __init__(self, timeout: float = 3.0, urlopen: Any = None) -> None:
        self._timeout = timeout
        self._urlopen = urlopen

    def send(self, url: str, payload: dict, secret: str = "") -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        headers = {
            "Content-Type": "application/json",
            "X-Skein-Event": str(payload.get("event") or ""),
            "User-Agent": "skein-control",
        }
        if secret:
            timestamp = int(time.time())
            headers["X-Skein-Webhook-Timestamp"] = str(timestamp)
            headers["X-Skein-Webhook-Signature"] = sign(timestamp, body, secret)
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        open_url = self._urlopen if self._urlopen is not None else _open_without_proxy()
        with open_url(request, timeout=self._timeout) as response:
            response.read()


_default_open: Any = None


def _open_without_proxy() -> Any:
    global _default_open
    if _default_open is None:
        _default_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
    return _default_open


class Notifier:
    """Queue connector callbacks in the outbox and drain them with retries.

    ``poster`` replaces the actual HTTP send, mostly in tests: when one is injected,
    ``flush_due`` calls it synchronously; otherwise the drain calls the channel directly,
    so every attempt has an observable outcome and retries follow real results.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        resolve: Callable[[str], Target | None],
        channel: Channel | None = None,
        poster: Callable[[str, dict, str], None] | None = None,
        public_url: str = "",
        reply_channel: ReplyChannel | None = None,
        github_reply: bool = False,
    ) -> None:
        self._conn = conn
        self._resolve = resolve
        self._channel = channel if channel is not None else WebhookChannel()
        self._poster = poster
        self._public_url = public_url.rstrip("/")
        self._reply_channel = reply_channel
        self._github_reply = github_reply
        self._flush_lock = threading.Lock()

    def ticket_status(self, ticket_id: str, status: str) -> str | None:
        """Advance the public status and queue its callback as one write transaction.

        Without a callback target the public status still moves; only the outbox row is
        skipped. An unchanged public status does nothing.
        """
        public = PUBLIC_STATUS.get(status)
        if not public:
            return None
        row = self._conn.execute(
            "SELECT code, title, source, external_id, requester, public_status, connector_id"
            " FROM tickets WHERE id = ?",
            (ticket_id,),
        ).fetchone()
        if row is None or row["public_status"] == public:
            return row["public_status"] if row is not None else None
        connector_id = str(row["connector_id"] or "")
        target = self._resolve(connector_id) if connector_id else None
        now = time.time()
        with db.write_transaction(self._conn) as writer:
            current = writer.execute(
                "SELECT public_status FROM tickets WHERE id = ?", (ticket_id,)
            ).fetchone()
            if current is None or current["public_status"] == public:
                return str(current["public_status"]) if current is not None else None
            writer.execute(
                "UPDATE tickets SET public_status = ?, updated_at = ? WHERE id = ?",
                (public, now, ticket_id),
            )
            if target is not None and target.url:
                payload = {
                    "event": "ticket.status",
                    "connector_id": connector_id,
                    "ticket": {
                        "id": ticket_id,
                        "code": row["code"],
                        "status": status,
                        "public_status": public,
                        "title": row["title"],
                        "source": row["source"],
                        "external_id": row["external_id"],
                        "requester": row["requester"],
                    },
                }
                writer.execute(
                    "INSERT INTO outbox"
                    " (id, kind, dedup_key, payload, state, attempts, next_attempt_at,"
                    "  last_error, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, 'pending', 0, ?, '', ?, ?)",
                    (
                        db.new_id(),
                        OUTBOX_KIND,
                        f"{ticket_id}:{public}",
                        json.dumps(payload, ensure_ascii=False),
                        now,
                        now,
                        now,
                    ),
                )
        return public

    def ticket_candidate(
        self,
        ticket_id: str,
        candidate_id: str,
        head_sha: str,
        previous_head_sha: str,
    ) -> str | None:
        """Queue a candidate-change callback without moving the public status.

        A follow-up can replace the reviewed head while the ticket remains in review. The
        status callback deliberately does not repeat for that change; this is the separate
        event that lets the original channel know which delivery it should look at.
        """
        if not candidate_id:
            return None
        row = self._conn.execute(
            "SELECT code, title, status, source, external_id, requester, public_status,"
            " connector_id FROM tickets WHERE id = ?",
            (ticket_id,),
        ).fetchone()
        if row is None:
            return None
        connector_id = str(row["connector_id"] or "")
        target = self._resolve(connector_id) if connector_id else None
        if target is None or not target.url:
            return None
        now = time.time()
        payload = {
            "event": "ticket.candidate",
            "connector_id": connector_id,
            "ticket": {
                "id": ticket_id,
                "code": row["code"],
                "title": row["title"],
                "status": row["status"],
                "public_status": row["public_status"],
                "source": row["source"],
                "external_id": row["external_id"],
                "requester": row["requester"],
            },
            "candidate": {
                "id": candidate_id,
                "head_sha": head_sha,
                "previous_head_sha": previous_head_sha,
            },
        }
        with db.write_transaction(self._conn) as writer:
            writer.execute(
                "INSERT OR IGNORE INTO outbox"
                " (id, kind, dedup_key, payload, state, attempts, next_attempt_at,"
                "  last_error, created_at)"
                " VALUES (?, ?, ?, ?, 'pending', 0, ?, '', ?)",
                (
                    db.new_id(),
                    OUTBOX_KIND_CANDIDATE,
                    f"{ticket_id}:{candidate_id}",
                    json.dumps(payload, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        return candidate_id

    def flush_due(self, now: float | None = None, limit: int = FLUSH_LIMIT) -> dict:
        """Deliver every pending callback whose next attempt is due.

        Returns per-row counts: ``sent`` delivered and closed, ``retried`` failed and
        rescheduled with backoff, ``done`` closed without sending because the callback
        target is gone, ``skipped`` abandoned after the attempt cap. The lock keeps the
        background loop and a manual call from picking up the same row twice.
        """
        current = time.time() if now is None else now
        counts = {"sent": 0, "retried": 0, "done": 0, "skipped": 0}
        with self._flush_lock:
            rows = self._conn.execute(
                "SELECT id, kind, attempts, next_attempt_at, payload FROM outbox"
                " WHERE state = 'pending' AND next_attempt_at <= ?"
                " ORDER BY next_attempt_at LIMIT ?",
                (current, limit),
            ).fetchall()
            for row in rows:
                self._deliver(row, current, counts)
        return counts

    def ticket_url(self, ticket_id: str) -> str:
        return f"{self._public_url}/console/#/tickets/{ticket_id}" if self._public_url else ""

    def queue_ticket_reply(
        self,
        ticket_id: str,
        event: str,
        *,
        status: str = "",
        pr_url: str = "",
        short_sha: str = "",
        verification: str = "",
        suffix: str = "",
    ) -> str | None:
        """Compose one public reply for the ticket's discussion and queue it.

        The target is the thread's reply target: a connector-owned ticket goes back
        through that connector's signed callback; a GitHub thread posts a native
        comment, but only while ``github_reply`` is enabled (``SKEIN_GITHUB_REPLY``).
        With no usable target nothing is queued. The outbox row's id is the stable
        delivery id; the delivery marker is derived from it when the row is sent.
        """
        from skein import replies as reply_texts
        from skein import store

        row = self._conn.execute(
            "SELECT t.code, t.connector_id, th.id AS thread_id, th.source"
            " FROM tickets AS t JOIN threads AS th ON th.id = t.thread_id"
            " WHERE t.id = ?",
            (ticket_id,),
        ).fetchone()
        if row is None:
            return None
        link = store.reply_target(self._conn, str(row["thread_id"]))
        if link is None:
            return None
        connector_id = str(row["connector_id"] or "")
        if not connector_id and (
            str(link["source"]) != "github" or not self._github_reply
        ):
            return None
        text = reply_texts.compose(
            event,
            code=str(row["code"]),
            status=status,
            pr_url=pr_url,
            short_sha=short_sha,
            verification=verification,
        )
        key = reply_texts.dedup_key(
            str(row["source"]), str(row["thread_id"]), event, suffix
        )
        delivery_id = db.new_id()
        payload = {
            "event": event,
            "text": text,
            "audience": str(link["audience"] or "private"),
            "delivery_id": delivery_id,
            "dedup_key": key,
            "target": {
                "provider": "" if connector_id else "github",
                "repo": str(link["repo"] or ""),
                "number": int(link["number"] or 0),
                "thread_id": str(row["thread_id"]),
                "connector_id": connector_id,
            },
        }
        now = time.time()
        with db.write_transaction(self._conn) as writer:
            writer.execute(
                "INSERT OR IGNORE INTO outbox"
                " (id, kind, dedup_key, payload, state, attempts, next_attempt_at,"
                "  last_error, created_at)"
                " VALUES (?, ?, ?, ?, 'pending', 0, ?, '', ?)",
                (
                    delivery_id,
                    REPLY_KIND,
                    key,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        return delivery_id

    def queue_external_pr_comment(
        self,
        external_pr_id: str,
        event: str,
        *,
        verdict: str = "",
        allow_comment: bool = False,
    ) -> str | None:
        """Queue one public comment on an external pull request.

        Returns None when the row is missing, when ``SKEIN_GITHUB_REPLY`` is off, or
        when ``allow_comment`` is false: the verdict stays visible and nothing is sent.
        The outbox row is ``thread.reply``, so the existing drain, marker and retry apply.
        ``dedup_key`` is one comment per PR per event.
        """
        from skein import replies as reply_texts

        row = self._conn.execute(
            "SELECT repo_slug, number FROM external_prs WHERE id = ?",
            (external_pr_id,),
        ).fetchone()
        if row is None:
            return None
        if not self._github_reply or not allow_comment:
            return None
        number = int(row["number"])
        repo_slug = str(row["repo_slug"])
        text = reply_texts.compose(
            event,
            code=f"PR #{number}({repo_slug})",
            verification=verdict,
        )
        key = f"external-pr:{external_pr_id}:{event}"
        delivery_id = db.new_id()
        payload = {
            "event": event,
            "text": text,
            "audience": "public",
            "delivery_id": delivery_id,
            "dedup_key": key,
            "target": {
                "provider": "github",
                "repo": repo_slug,
                "number": number,
                "thread_id": f"pr:{repo_slug}:{number}",
                "connector_id": "",
            },
        }
        now = time.time()
        with db.write_transaction(self._conn) as writer:
            writer.execute(
                "INSERT OR IGNORE INTO outbox"
                " (id, kind, dedup_key, payload, state, attempts, next_attempt_at,"
                "  last_error, created_at)"
                " VALUES (?, ?, ?, ?, 'pending', 0, ?, '', ?)",
                (
                    delivery_id,
                    REPLY_KIND,
                    key,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        return delivery_id

    def _deliver_reply(self, row: sqlite3.Row, payload: dict, current: float, counts: dict) -> None:
        """Send one thread.reply row: native comment or connector callback."""
        from skein import replies as reply_texts

        row_id = str(row["id"])
        attempts = int(row["attempts"])
        target = dict(payload.get("target") or {})
        marker = reply_texts.delivery_marker(row_id)
        body = f"{payload.get('text') or ''}\n\n{marker}"
        connector_id = str(target.get("connector_id") or "")
        if connector_id:
            callback = self._resolve(connector_id)
            if callback is None or not callback.url:
                # A connector that wanted replies but has no callback is a visible
                # failure, never a silent done.
                self._settle(
                    row_id,
                    state="failed",
                    attempts=attempts,
                    next_attempt_at=float(row["next_attempt_at"]),
                    last_error="no_callback_target",
                )
                counts["skipped"] += 1
                return
            outgoing = {
                "event": "thread.reply",
                "connector_id": connector_id,
                "reply": {
                    "text": payload.get("text") or "",
                    "audience": payload.get("audience") or "",
                    "delivery_id": row_id,
                    "dedup_key": payload.get("dedup_key") or "",
                    "event": payload.get("event") or "",
                    "target": target,
                },
            }
            try:
                if self._poster is not None:
                    self._poster(callback.url, outgoing, callback.secret)
                else:
                    self._channel.send(callback.url, outgoing, callback.secret)
            except Exception as exc:  # noqa: BLE001
                self._retry_or_fail(row, row_id, attempts, current, exc, counts)
            else:
                self._settle(
                    row_id,
                    state="done",
                    attempts=attempts,
                    next_attempt_at=float(row["next_attempt_at"]),
                    last_error="",
                )
                counts["sent"] += 1
            return
        channel = self._reply_channel
        repo = str(target.get("repo") or "")
        number = int(target.get("number") or 0)
        if channel is None or not repo or number <= 0:
            self._settle(
                row_id,
                state="failed",
                attempts=attempts,
                next_attempt_at=float(row["next_attempt_at"]),
                last_error="reply_channel_unavailable",
            )
            counts["skipped"] += 1
            return
        try:
            if channel.has_marker(repo, number, marker):
                self._settle(
                    row_id,
                    state="done",
                    attempts=attempts,
                    next_attempt_at=float(row["next_attempt_at"]),
                    last_error="already_delivered",
                )
                counts["done"] += 1
                return
            channel.post_comment(repo, number, body)
        except Exception as exc:  # noqa: BLE001
            # The send result is unknown: a marker found afterwards means delivered.
            try:
                if channel.has_marker(repo, number, marker):
                    self._settle(
                        row_id,
                        state="done",
                        attempts=attempts,
                        next_attempt_at=float(row["next_attempt_at"]),
                        last_error="",
                    )
                    counts["sent"] += 1
                    return
            except Exception:  # noqa: BLE001, S110
                pass
            self._retry_or_fail(row, row_id, attempts, current, exc, counts)
        else:
            self._settle(
                row_id,
                state="done",
                attempts=attempts,
                next_attempt_at=float(row["next_attempt_at"]),
                last_error="",
            )
            counts["sent"] += 1

    def _retry_or_fail(
        self,
        row: sqlite3.Row,
        row_id: str,
        attempts: int,
        current: float,
        exc: Exception,
        counts: dict,
    ) -> None:
        error = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS]
        attempts += 1
        if attempts >= MAX_ATTEMPTS:
            self._settle(
                row_id,
                state="failed",
                attempts=attempts,
                next_attempt_at=float(row["next_attempt_at"]),
                last_error=error,
            )
            counts["skipped"] += 1
            log.warning("reply row %s failed %s times: %s", row_id, attempts, error)
        else:
            self._settle(
                row_id,
                state="pending",
                attempts=attempts,
                next_attempt_at=current + min(RETRY_CAP_S, RETRY_BASE_S * 2**attempts),
                last_error=error,
            )
            counts["retried"] += 1

    def _deliver(self, row: sqlite3.Row, current: float, counts: dict) -> None:
        row_id = str(row["id"])
        attempts = int(row["attempts"])
        target = None
        try:
            payload = json.loads(str(row["payload"]))
        except ValueError:
            payload = None
            log.warning("outbox row %s carries an unreadable payload", row_id)
        if not isinstance(payload, dict):
            self._settle(
                row_id,
                state="failed",
                attempts=attempts,
                next_attempt_at=float(row["next_attempt_at"]),
                last_error="unreadable_payload",
            )
            counts["skipped"] += 1
            return
        if str(row["kind"]) == REPLY_KIND:
            self._deliver_reply(row, payload, current, counts)
            return
        if isinstance(payload, dict):
            connector_id = str(payload.get("connector_id") or "")
            target = self._resolve(connector_id) if connector_id else None
        if not isinstance(payload, dict) or target is None or not target.url:
            self._settle(
                row_id,
                state="done",
                attempts=attempts,
                next_attempt_at=float(row["next_attempt_at"]),
                last_error="no_callback_target",
            )
            counts["done"] += 1
            return
        ticket = dict(payload.get("ticket") or {})
        ticket["url"] = self.ticket_url(str(ticket.get("id") or ""))
        body = {"event": str(payload.get("event") or ""), "ticket": ticket}
        try:
            if self._poster is not None:
                self._poster(target.url, body, target.secret)
            else:
                self._channel.send(target.url, body, target.secret)
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS]
            attempts += 1
            if attempts >= MAX_ATTEMPTS:
                self._settle(
                    row_id,
                    state="failed",
                    attempts=attempts,
                    next_attempt_at=float(row["next_attempt_at"]),
                    last_error=error,
                )
                counts["skipped"] += 1
                log.warning("callback row %s failed %s times: %s", row_id, attempts, error)
            else:
                self._settle(
                    row_id,
                    state="pending",
                    attempts=attempts,
                    next_attempt_at=current + min(RETRY_CAP_S, RETRY_BASE_S * 2**attempts),
                    last_error=error,
                )
                counts["retried"] += 1
        else:
            self._settle(
                row_id,
                state="done",
                attempts=attempts,
                next_attempt_at=float(row["next_attempt_at"]),
                last_error="",
            )
            counts["sent"] += 1

    def _settle(
        self,
        row_id: str,
        *,
        state: str,
        attempts: int,
        next_attempt_at: float,
        last_error: str,
    ) -> None:
        """Persist one delivery outcome on its own short write transaction."""
        with db.write_transaction(self._conn) as writer:
            writer.execute(
                "UPDATE outbox SET state = ?, attempts = ?, next_attempt_at = ?,"
                " last_error = ?, updated_at = ? WHERE id = ?",
                (state, attempts, next_attempt_at, last_error, db.now(), row_id),
            )


def retry_failed_outbox(conn: sqlite3.Connection, row_id: str) -> str:
    """Put one failed outbox row back to pending; returns retried/missing/not_failed."""
    with db.write_transaction(conn) as writer:
        cursor = writer.execute(
            "UPDATE outbox SET state = 'pending', next_attempt_at = 0, updated_at = ?"
            " WHERE id = ? AND state = 'failed'",
            (time.time(), row_id),
        )
        if cursor.rowcount == 1:
            return "retried"
        exists = (
            writer.execute("SELECT 1 FROM outbox WHERE id = ?", (row_id,)).fetchone()
            is not None
        )
    return "not_failed" if exists else "missing"
