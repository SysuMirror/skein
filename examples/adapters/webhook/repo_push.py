#!/usr/bin/env python3
"""Example repo-push webhook adapter: provider push payload -> Skein Hub webhook.

The control plane never embeds a vendor's webhook format and only accepts a neutral,
signed push notification at ``POST /webhooks/repo``. This small adapter outside the core
verifies the provider's signature, normalises a branch push to the neutral contract and
re-signs it with the Hub webhook secret. Standard library only.

Run (behind TLS, never exposed without signature verification enabled):

    WEBHOOK_SECRET=... SKEIN_WEBHOOK_SECRET=... \\
    SKEIN_CONTROL_URL=http://127.0.0.1:7800 \\
        python examples/adapters/webhook/repo_push.py --port 7911
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any


def sign(secret: str, body: bytes) -> str:
    """Return ``sha256=<hex>`` HMAC-SHA256 over the raw body."""
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify_signature(secret: str, body: bytes, signature: str) -> bool:
    if not secret or not signature:
        return False
    return hmac.compare_digest(sign(secret, body), signature.strip())


def normalise(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Map a provider push webhook to the Hub contract; ``None`` for non-branch events."""
    ref = str(payload.get("ref") or "")
    if not ref.startswith("refs/heads/"):
        return None
    repository = str((payload.get("repository") or {}).get("full_name") or "").strip()
    branch = ref[len("refs/heads/"):]
    if not repository or not branch:
        raise ValueError("push payload lacks repository or branch")
    return {
        "repository": repository,
        "branch": branch,
        "sha": str(payload.get("after") or "").strip(),
    }


def forward_push(push: dict[str, Any]) -> tuple[int, str]:
    base = os.environ.get("SKEIN_CONTROL_URL", "http://127.0.0.1:7800").rstrip("/")
    secret = os.environ.get("SKEIN_WEBHOOK_SECRET", "")
    body = json.dumps(push, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"{base}/webhooks/repo",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "X-Skein-Signature-256": sign(secret, body)},
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310 - configured control URL
            return int(response.status), response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read().decode("utf-8", errors="replace")


class PushHandler(BaseHTTPRequestHandler):
    server_version = "skein-repo-push-example/1.0"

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
            push = normalise(payload)
        except (ValueError, UnicodeDecodeError) as exc:
            self._reply(422, {"ok": False, "error": str(exc)})
            return
        if push is None:
            self._reply(202, {"ok": True, "ignored": "not a branch push"})
            return
        try:
            status, text = forward_push(push)
        except OSError as exc:
            self._reply(502, {"ok": False, "error": f"control_unreachable: {exc}"})
            return
        self._reply(202 if status in (200, 202) else status,
                    {"ok": status in (200, 202), "control": text[:500]})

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
    parser.add_argument("--port", type=int, default=7911)
    args = parser.parse_args()
    if not os.environ.get("WEBHOOK_SECRET") or not os.environ.get("SKEIN_WEBHOOK_SECRET"):
        raise SystemExit("set WEBHOOK_SECRET and SKEIN_WEBHOOK_SECRET before starting the adapter")
    server = HTTPServer((args.host, args.port), PushHandler)
    print(f"repo push adapter listening on http://{args.host}:{args.port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
