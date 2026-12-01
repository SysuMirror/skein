"""Command line: ``python -m skein [serve | node … | connector … | version]``.

Management commands are HTTP clients for the control plane; the master token authenticates
them. Human sign-in is owned by the deployment's external authenticator, so there are no
user or password commands here.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from skein.connectors import new_key

DEFAULT_URL = "http://127.0.0.1:7800"
_TIMEOUT_S = 15.0


class ClientError(Exception):
    """A failure the CLI can explain: missing config, refused request, network error."""


class Control:
    """Minimal standard-library client for the control plane's management API."""

    def __init__(self, base: str, token: str) -> None:
        self._base = base.rstrip("/")
        self._token = token
        # Do not use the system proxy: the control plane is usually local or internal.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    def call(self, method: str, path: str, body: dict | None = None) -> Any:
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        request = urllib.request.Request(
            self._base + path,
            data=data,
            method=method,
            headers={
                "Content-Type": "application/json",
                "X-Skein-Token": self._token,
                "User-Agent": "skein-cli",
            },
        )
        try:
            with self._opener(request, timeout=_TIMEOUT_S) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise ClientError(_detail(exc.code, exc.read())) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ClientError(f"cannot reach the control plane at {self._base}: {reason}") from exc
        return json.loads(raw.decode() or "{}") if raw else {}


def _detail(status: int, raw: bytes) -> str:
    try:
        detail = json.loads(raw.decode()).get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, dict):
        return f"HTTP {status}: {detail.get('message') or detail.get('code') or detail}"
    return f"HTTP {status}: {detail}" if detail else f"HTTP {status}"


def _client() -> Control:
    token = os.environ.get("SKEIN_TOKEN", "")
    if not token:
        raise ClientError("SKEIN_TOKEN is not set (it authenticates you to the control plane)")
    return Control(os.environ.get("SKEIN_CONTROL_URL") or DEFAULT_URL, token)


def _emit(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _resolve(client: Control, ref: str) -> str:
    if ref.startswith("con_"):
        return ref
    wanted = ref.strip().lower()
    for row in client.call("GET", "/internal/connectors")["connectors"]:
        known = (str(row.get("id") or ""), str(row.get("name") or ""))
        if wanted in {value.lower() for value in known}:
            return str(row["id"])
    raise ClientError(f"no such connector: {ref}")


def node_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="skein node",
        description="Manage per-node tokens. The token is printed exactly once.",
    )
    sub = parser.add_subparsers(dest="verb", required=True)
    sub.add_parser("list", help="List node tokens (never shows the secret)")
    issue = sub.add_parser("issue", help="Issue a token bound to one node id")
    issue.add_argument("--node-id", required=True)
    rotate = sub.add_parser("rotate", help="Revoke a node's active tokens and issue a new one")
    rotate.add_argument("--node-id", required=True)
    revoke = sub.add_parser("revoke", help="Revoke one token by its id")
    revoke.add_argument("token_id")
    return parser


def _node(client: Control, args: argparse.Namespace) -> Any:
    if args.verb == "list":
        return client.call("GET", "/internal/node-tokens")["tokens"]
    if args.verb == "issue":
        return client.call("POST", "/internal/node-tokens", {"node_id": args.node_id})
    if args.verb == "rotate":
        return client.call("POST", f"/internal/node-tokens/{args.node_id}/rotate")
    if args.verb == "revoke":
        return client.call("DELETE", f"/internal/node-tokens/{args.token_id}")
    raise ClientError(f"unknown command: {args.verb}")  # pragma: no cover


def connector_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="skein connector",
        description="Manage connector credentials for the public API (/api/v1).",
    )
    sub = parser.add_subparsers(dest="verb", required=True)
    sub.add_parser("list", help="List connector credentials (never shows keys)")
    sub.add_parser("key", help="Print a fresh key offline, for declaring one in SKEIN_CONNECTORS")

    issue = sub.add_parser("issue", help="Issue a credential; the key is printed exactly once")
    issue.add_argument("--name", required=True, help="Lowercase letters, digits and hyphens")
    issue.add_argument("--purpose", default="", help="What this connector is for")
    issue.add_argument(
        "--callback-url", default="", help="Where ticket status callbacks are POSTed (optional)"
    )

    for verb, help_text in (
        ("rotate", "Replace the key; the old one stops working immediately"),
        ("revoke", "Revoke a credential (kept for the audit trail)"),
    ):
        command = sub.add_parser(verb, help=help_text)
        command.add_argument("connector", help="Name or id (con_…)")

    callback = sub.add_parser(
        "callback",
        help="Set or clear the callback URL; prints a new signing secret when one is generated",
    )
    callback.add_argument("connector", help="Name or id (con_…)")
    callback.add_argument("--url", default="", help="https://… to set; omit to clear")
    callback.add_argument("--new-secret", action="store_true", help="Rotate the signing secret")
    return parser


def _connector(client: Control, args: argparse.Namespace) -> Any:
    verb = args.verb
    if verb == "list":
        return client.call("GET", "/internal/connectors")["connectors"]
    if verb == "issue":
        return client.call(
            "POST",
            "/internal/connectors",
            {"name": args.name, "purpose": args.purpose, "callback_url": args.callback_url},
        )
    path = f"/internal/connectors/{_resolve(client, args.connector)}"
    if verb == "rotate":
        return client.call("POST", f"{path}/rotate")
    if verb == "revoke":
        return client.call("DELETE", path)
    if verb == "callback":
        return client.call(
            "PATCH",
            path,
            {"callback_url": args.url, "new_callback_secret": args.new_secret},
        )
    raise ClientError(f"unknown command: {verb}")  # pragma: no cover


def run(
    argv: list[str],
    *,
    out: Callable[[Any], None] = _emit,
    err: Callable[[str], None] | None = None,
) -> int:
    """Execute one management command. Return the process exit code."""
    fail = err or (lambda message: print(f"error: {message}", file=sys.stderr))
    try:
        if argv[:1] not in (["connector"], ["node"]):
            raise ClientError("expected 'connector …' or 'node …' (run: python -m skein --help)")
        if argv[:2] == ["connector", "key"]:
            out(new_key())
            return 0
        parser, action = (
            (connector_parser(), _connector)
            if argv[0] == "connector"
            else (node_parser(), _node)
        )
        out(action(_client(), parser.parse_args(argv[1:])))
    except ClientError as exc:
        fail(str(exc))
        return 1
    except KeyError as exc:
        fail(f"unexpected reply from the control plane (missing {exc})")
        return 1
    return 0
