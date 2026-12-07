"""Forum connector process: poll new posts, accept ``thread.reply`` callbacks.

Run from ``services/connectors``::

    python -m forum.connector

Standard library only. The signature check matches ``skein.notify.sign`` /
``skein.notify.verify`` (including ``TIMESTAMP_TOLERANCE_S``) and is copied
here so this process does not import the control plane.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .forum_client import ExampleForumClient, ForumClient
from .transform import (
    already_delivered,
    callback_to_reply,
    delivery_key,
    post_to_trigger,
    status_note,
)

log = logging.getLogger("forum.connector")

# Same window as services/control/src/skein/notify.py.
TIMESTAMP_TOLERANCE_S = 300

# 200/201 delivered, 409 trigger_conflict, 503 steer_pending.
# All four mean "this external_id is finished"; do not mint another id.
_SETTLED = frozenset({200, 201, 409, 503})
_MAX_BODY = 1_000_000


def sign(timestamp: int, body: bytes, secret: str) -> str:
    """``v1=`` plus hex HMAC-SHA256 of ``b"{timestamp}." + raw_body``."""
    message = f"{timestamp}.".encode() + body
    return "v1=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def verify(
    timestamp: int,
    body: bytes,
    secret: str,
    signature: str,
    now: float | None = None,
) -> bool:
    """Constant-time check. Rejects timestamps outside ``TIMESTAMP_TOLERANCE_S``."""
    current = time.time() if now is None else now
    if abs(current - timestamp) > TIMESTAMP_TOLERANCE_S:
        return False
    if not secret or not signature.startswith("v1="):
        return False
    return hmac.compare_digest(sign(timestamp, body, secret), signature)


class Poller:
    """One poll: new posts become triggers. ``seen`` holds finished external ids."""

    def __init__(
        self,
        forum: ForumClient,
        submit: Callable[[dict[str, Any]], int],
        *,
        seen: set[str],
    ) -> None:
        self._forum = forum
        self._submit = submit
        self.seen = seen
        self.since: str | None = None

    def tick(self) -> None:
        posts = self._forum.new_posts(self.since)
        for post in posts:
            if not isinstance(post, dict):
                log.warning("ignoring a non-object forum post")
                continue
            external_id = str(post.get("id") or "").strip()
            if not external_id:
                log.warning("ignoring a forum post with no id")
                continue
            if external_id in self.seen:
                self.since = external_id
                continue
            try:
                trigger = post_to_trigger(post)
            except ValueError:
                log.error("post %s cannot be normalized; skipping it", external_id)
                self.seen.add(external_id)
                self.since = external_id
                continue
            try:
                status = int(self._submit(trigger))
            except Exception:
                log.exception("submitting %s failed", external_id)
                return
            if _settled(status):
                self.seen.add(external_id)
                self.since = external_id
                if status in (409, 503):
                    log.info("trigger %s settled with HTTP %s", external_id, status)
                continue
            log.warning("trigger %s returned HTTP %s; will retry", external_id, status)
            return


class CallbackHandler:
    """Handle one callback request. Callable so tests skip the HTTP server.

    ``secret`` empty: skip the signature check and log a warning.
    Signature failure is 401. A body that is not a ``thread.reply`` is 400.
    ``reply_poster`` raising is 500 and the delivery is not recorded, so the
    control plane can retry. A repeated ``delivery_id`` (or ``dedup_key`` when
    the id is empty) returns 200 without posting again.
    """

    def __init__(
        self,
        secret: str,
        reply_poster: Callable[[str, str], None],
        *,
        seen: set[str],
    ) -> None:
        self._secret = secret
        self._reply_poster = reply_poster
        self.seen = seen
        self._lock = threading.Lock()
        if not secret:
            log.warning(
                "FORUM_CALLBACK_SECRET is empty; callback signature checks are skipped"
            )

    def __call__(
        self,
        body: bytes,
        headers: Mapping[str, str],
        now: float | None = None,
    ) -> tuple[int, dict[str, Any]]:
        raw = bytes(body)
        if self._secret and not self._signature_ok(raw, headers, now):
            return 401, {"error": "bad_signature"}
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return 400, {"error": "bad_json"}
        try:
            reply = callback_to_reply(parsed)
        except (TypeError, ValueError):
            log.info("rejected callback: missing or invalid fields")
            return 400, {"error": "bad_callback"}
        with self._lock:
            if already_delivered(self.seen, reply):
                return 200, {"ok": True, "duplicate": True}
            text = _text_with_marker(reply)
            try:
                self._reply_poster(reply["thread_id"], text)
            except Exception:
                log.exception(
                    "forum reply failed for %s",
                    delivery_key(reply) or "<unknown>",
                )
                return 500, {"error": "reply_failed"}
            key = delivery_key(reply)
            if key:
                self.seen.add(key)
        log.info(
            "posted %s on thread %s: %s",
            key or "<unknown>",
            reply["thread_id"],
            status_note(reply["event"]),
        )
        return 200, {"ok": True}

    def _signature_ok(self, body: bytes, headers: Mapping[str, str], now: float | None) -> bool:
        timestamp_raw = _header(headers, "X-Skein-Webhook-Timestamp")
        signature = _header(headers, "X-Skein-Webhook-Signature")
        if not timestamp_raw or not signature:
            return False
        try:
            timestamp = int(timestamp_raw)
        except ValueError:
            return False
        return verify(timestamp, body, self._secret, signature, now)


def submit_trigger(
    base: str,
    key: str,
    payload: dict[str, Any],
    *,
    urlopen: Callable[..., Any] | None = None,
    timeout: float = 10.0,
) -> int:
    """POST one trigger. Returns the HTTP status, including 4xx and 5xx."""
    url = base.rstrip("/") + "/api/v1/triggers"
    raw = json.dumps(payload, ensure_ascii=False).encode()
    request = urllib.request.Request(
        url,
        data=raw,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "skein-forum-connector",
        },
        method="POST",
    )
    opener = urlopen if urlopen is not None else _direct_open()
    try:
        with opener(request, timeout=timeout) as response:
            response.read()
            return int(getattr(response, "status", None) or getattr(response, "code", 200))
    except urllib.error.HTTPError as exc:
        exc.read()
        return int(exc.code)


def serve_callbacks(handler: CallbackHandler, port: int) -> ThreadingHTTPServer:
    """HTTP server for ``POST /callback``. Does not start serving."""

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            if _request_path(self.path) != "/callback":
                self._send(404, {"error": "not_found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                self._send(400, {"error": "bad_body"})
                return
            if length < 0 or length > _MAX_BODY:
                self._send(413, {"error": "body_too_large"})
                return
            raw = self.rfile.read(length) if length else b""
            try:
                status, payload = handler(raw, self.headers)
            except Exception:
                log.exception("callback handler crashed")
                status, payload = 500, {"error": "reply_failed"}
            self._send(status, payload)

        def do_GET(self) -> None:
            if _request_path(self.path) not in {"/", "/callback"}:
                self._send(404, {"error": "not_found"})
                return
            self._send(200, {"ok": True})

        def log_message(self, format: str, *args: object) -> None:
            return

        def _send(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            log.info("%s %s -> %s", self.command, _request_path(self.path), status)

    class _Server(ThreadingHTTPServer):
        allow_reuse_address = True

    return _Server(("127.0.0.1", port), _Handler)


@dataclass(frozen=True)
class _Settings:
    skein_base: str
    key: str
    secret: str
    port: int
    forum_base: str
    poll_seconds: float


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    settings = _settings_from_env()
    forum = ExampleForumClient(settings.forum_base)
    seen_posts: set[str] = set()
    seen_replies: set[str] = set()

    def submit(payload: dict[str, Any]) -> int:
        return submit_trigger(settings.skein_base, settings.key, payload)

    def reply_poster(thread_id: str, text: str) -> None:
        forum.post_reply(thread_id, text)

    poller = Poller(forum, submit, seen=seen_posts)
    callbacks = CallbackHandler(settings.secret, reply_poster, seen=seen_replies)
    server = serve_callbacks(callbacks, settings.port)
    thread = threading.Thread(target=server.serve_forever, name="forum-callback", daemon=True)
    thread.start()
    log.info("forum callback listening on http://127.0.0.1:%s/callback", settings.port)
    try:
        while True:
            try:
                poller.tick()
            except Exception:
                log.exception("poll tick failed")
            time.sleep(settings.poll_seconds)
    except KeyboardInterrupt:
        log.info("forum connector stopping")
    finally:
        server.shutdown()
        server.server_close()


def _settings_from_env() -> _Settings:
    skein_base = _http_base("SKEIN_BASE", os.environ.get("SKEIN_BASE", ""))
    forum_base = _http_base("FORUM_API_BASE", os.environ.get("FORUM_API_BASE", ""))
    key = os.environ.get("FORUM_CONNECTOR_KEY", "").strip()
    if not key:
        raise SystemExit("FORUM_CONNECTOR_KEY is required")
    secret = os.environ.get("FORUM_CALLBACK_SECRET", "")
    try:
        port = int(os.environ.get("FORUM_CALLBACK_PORT", "7810"))
    except ValueError as exc:
        raise SystemExit("FORUM_CALLBACK_PORT must be an integer") from exc
    if not 1 <= port <= 65535:
        raise SystemExit("FORUM_CALLBACK_PORT must be a TCP port")
    try:
        poll_seconds = float(os.environ.get("FORUM_POLL_SECONDS", "30"))
    except ValueError as exc:
        raise SystemExit("FORUM_POLL_SECONDS must be a number") from exc
    if poll_seconds <= 0:
        raise SystemExit("FORUM_POLL_SECONDS must be greater than 0")
    return _Settings(skein_base, key, secret, port, forum_base, poll_seconds)


def _http_base(name: str, value: str) -> str:
    cleaned = value.strip().rstrip("/")
    if not cleaned.startswith(("http://", "https://")):
        raise SystemExit(f"{name} must be an http(s) URL")
    return cleaned


def _settled(status: int) -> bool:
    if status in _SETTLED:
        return True
    # A 4xx other than 409 and 429 will not succeed if repeated. Keep the same
    # external_id and stop hammering. 429 and other 5xx stay unseen for retry.
    return 400 <= status < 500 and status != 429


def _text_with_marker(reply: dict[str, str]) -> str:
    text = reply["text"]
    if "<!-- skein-delivery:" in text:
        return text
    marker = reply["marker"]
    if not marker and reply["delivery_id"]:
        marker = f"<!-- skein-delivery:{reply['delivery_id']} -->"
    if not marker:
        return text
    stripped = text.rstrip()
    if not stripped:
        return marker
    return f"{stripped}\n\n{marker}"


def _header(headers: Mapping[str, str], name: str) -> str:
    direct = headers.get(name)
    if direct:
        return str(direct).strip()
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted and value:
            return str(value).strip()
    return ""


def _request_path(raw: str) -> str:
    path = urllib.parse.urlsplit(raw).path.rstrip("/")
    return path or "/"


_default_open: Callable[..., Any] | None = None


def _direct_open() -> Callable[..., Any]:
    global _default_open
    if _default_open is None:
        _default_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
    return _default_open


if __name__ == "__main__":
    main()
