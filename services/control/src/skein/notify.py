"""Outbound status callbacks for connectors.

A connector registers a callback URL. When a ticket changes status, the control plane posts
a signed JSON body. Delivery is best-effort in this release; the ticket read API is the
source of truth. A retrying outbox is the next step.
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

log = logging.getLogger("skein.notify")

TIMESTAMP_TOLERANCE_S = 300
PUBLIC_STATUS = {"working": "working", "done": "fixed", "rejected": "need_info"}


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
    def __init__(
        self,
        conn: sqlite3.Connection,
        resolve: Callable[[str], Target | None],
        channel: Channel | None = None,
        poster: Callable[[str, dict, str], None] | None = None,
        public_url: str = "",
    ) -> None:
        self._conn = conn
        self._resolve = resolve
        self._channel = channel if channel is not None else WebhookChannel()
        self._poster = poster or self._in_background
        self._public_url = public_url.rstrip("/")

    def ticket_status(self, ticket_id: str, status: str) -> str | None:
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
        self._conn.execute(
            "UPDATE tickets SET public_status = ?, updated_at = ? WHERE id = ?",
            (public, time.time(), ticket_id),
        )
        connector_id = str(row["connector_id"] or "")
        target = self._resolve(connector_id) if connector_id else None
        if target is not None and target.url:
            self._poster(
                target.url,
                {
                    "event": "ticket.status",
                    "ticket": {
                        "id": ticket_id,
                        "code": row["code"],
                        "status": status,
                        "public_status": public,
                        "title": row["title"],
                        "source": row["source"],
                        "external_id": row["external_id"],
                        "requester": row["requester"],
                        "url": self.ticket_url(ticket_id),
                    },
                },
                target.secret,
            )
        return public

    def ticket_url(self, ticket_id: str) -> str:
        return f"{self._public_url}/console/#/tickets/{ticket_id}" if self._public_url else ""

    def _in_background(self, url: str, payload: dict, secret: str) -> None:
        def run() -> None:
            try:
                self._channel.send(url, payload, secret)
            except (OSError, ValueError) as exc:
                log.warning("webhook %s %s failed: %s", payload.get("event"), url, exc)

        threading.Thread(target=run, daemon=True).start()
