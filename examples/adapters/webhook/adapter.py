#!/usr/bin/env python3
"""Example channel adapter: signed webhook -> Skein event intake.

The control plane never embeds a vendor's webhook format. A small adapter outside the core
verifies the signature, normalises the payload, and posts one idempotent event to
``POST /internal/agent/events`` with the machine token. Standard library only.

Run (behind TLS, never exposed without signature verification enabled):

    WEBHOOK_SECRET=... SKEIN_CONTROL_URL=http://127.0.0.1:7800 SKEIN_TOKEN=... \\
        python examples/adapters/webhook/adapter.py --port 7910
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any


def verify_signature(secret: str, body: bytes, signature: str) -> bool:
    """Verify ``sha256=<hex>`` computed over the raw request body."""
    if not secret:
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


def normalise(payload: dict[str, Any]) -> dict[str, Any]:
    """Map an example webhook payload to the core event envelope."""
    source = str(payload.get("source") or "webhook").strip()[:64] or "webhook"
    external_id = str(payload.get("id") or payload.get("delivery") or "").strip()[:200]
    text = str(payload.get("text") or payload.get("body") or "").strip()[:16000]
    if not text:
        raise ValueError("webhook payload has no text")
    thread_key = str(payload.get("topic") or payload.get("thread_key") or "webhook").strip()[:200]
    return {
        "source": source,
        "external_id": external_id,
        "thread_key": thread_key or "webhook",
        "thread_title": str(payload.get("title") or "")[:200],
        "kind": "trigger",
        "text": text,
        "payload": {
            "webhook": {
                key: payload.get(key)
                for key in ("url", "author", "event", "repo", "created_at")
                if payload.get(key) is not None
            }
        },
    }


def forward_event(envelope: dict[str, Any]) -> tuple[int, str]:
    base = os.environ.get("SKEIN_CONTROL_URL", "http://127.0.0.1:7800").rstrip("/")
    token = os.environ.get("SKEIN_TOKEN", "")
    request = urllib.request.Request(
        f"{base}/internal/agent/events",
        data=json.dumps(envelope, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "X-Skein-Token": token},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - configured control URL
            return int(response.status), response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read().decode("utf-8", errors="replace")


class WebhookHandler(BaseHTTPRequestHandler):
    server_version = "skein-webhook-example/1.0"

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        secret = os.environ.get("WEBHOOK_SECRET", "")
        length = int(self.headers.get("Content-Length") or "0")
        body = self.rfile.read(min(length, 1_000_000))
        if not verify_signature(secret, body, self.headers.get("X-Hub-Signature-256", "")):
            self._reply(401, {"ok": False, "error": "bad_signature"})
            return
        try:
            payload = json.loads(body.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("payload must be an object")
            envelope = normalise(payload)
        except (ValueError, UnicodeDecodeError) as exc:
            self._reply(422, {"ok": False, "error": str(exc)})
            return
        try:
            status, text = forward_event(envelope)
        except OSError as exc:
            self._reply(502, {"ok": False, "error": f"control_unreachable: {exc}"})
            return
        self._reply(202 if status in (200, 202) else status, {"ok": status in (200, 202), "control": text[:500]})

    def _reply(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt: str, *args: Any) -> None:
        return


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7910)
    args = parser.parse_args()
    if not os.environ.get("WEBHOOK_SECRET"):
        raise SystemExit("set WEBHOOK_SECRET before starting the example adapter")
    server = HTTPServer((args.host, args.port), WebhookHandler)
    print(f"webhook adapter listening on http://{args.host}:{args.port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
