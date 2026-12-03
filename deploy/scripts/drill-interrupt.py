#!/usr/bin/env python3
"""Run real crash/interruption drills against the docker compose demo.

The control plane and node are real containers. A small fake GitHub API runs on the
host; its mode can be flipped between normal, 500 and "accept then hang" so the two
Forge crash windows are deterministic.

Drills:
  A1  receipt committed, forge down -> control killed -> restart -> startup PR recovery
  A2  forge accepted the PR and hangs -> control killed -> restart -> replayed result
  B   node killed after the agent committed but before its result was persisted

Usage: python deploy/scripts/drill-interrupt.py [a1|a2|b|all]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PROJECT = "skein-drill"
CONTROL = "http://127.0.0.1:7800"
MASTER = "demo-master-token"
FORGE_PORT = 18765
VERIFY_QUICK = "python3 -c 'import calculator; assert calculator.add(2, 3) == 5'"
VERIFY_SLOW = "sleep 45"


class ForgeState:
    def __init__(self) -> None:
        self.mode = "down"  # down | up | hang
        self.created: list[dict] = []
        self.attempts = 0
        self.lock = threading.Lock()

    def reset(self, mode: str) -> None:
        with self.lock:
            self.mode = mode
            self.created = []
            self.attempts = 0

    def create(self, head: str, base: str) -> dict | None:
        with self.lock:
            self.attempts += 1
            if self.mode == "down":
                return None
            existing = next((pr for pr in self.created if pr["head"] == head), None)
            if existing is not None:
                return existing
            number = len(self.created) + 1
            pr = {
                "number": number,
                "html_url": f"https://forge.example.com/owner/repo/pull/{number}",
                "state": "open",
                "head": head,
                "base": base,
            }
            self.created.append(pr)
            return pr

    def find(self, head: str) -> dict | None:
        with self.lock:
            return next((pr for pr in self.created if pr["head"] == head), None)


FORGE = ForgeState()


class ForgeHandler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # keep the drill output clean
        return

    def _json(self, status: int, body: object) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/health":
            self._json(200, {"ok": True})
            return
        if parsed.path == "/repos/owner/repo":
            self._json(200, {"default_branch": "main"})
            return
        if parsed.path.startswith("/repos/owner/repo/branches/"):
            self._json(404, {"message": "branch not found"})
            return
        if parsed.path == "/repos/owner/repo/pulls":
            query = urllib.parse.parse_qs(parsed.query)
            head = (query.get("head") or [""])[0]
            if ":" in head:
                head = head.split(":", 1)[1]
            found = FORGE.find(head)
            self._json(200, [found] if found else [])
            return
        self._json(404, {"message": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/repos/owner/repo/pulls":
            self._json(404, {"message": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            body = {}
        head = str(body.get("head") or "")
        base = str(body.get("base") or "main")
        mode = FORGE.mode
        pr = FORGE.create(head, base)
        if pr is None:
            self._json(500, {"message": "forge is down"})
            return
        if mode == "hang":
            # The PR exists now; the control plane is killed before this response lands.
            time.sleep(120)
        self._json(201, pr)


def http(method: str, path: str, body: dict | None = None, timeout: float = 30.0) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        CONTROL + path,
        data=data,
        method=method,
        headers={"X-Skein-Token": MASTER, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read() or b"{}")


def wait_for(describe: str, check, timeout: float, interval: float = 0.5):
    deadline = time.time() + timeout
    last: Exception | None = None
    while time.time() < deadline:
        try:
            value = check()
            if value:
                return value
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(interval)
    detail = f": {last}" if last else ""
    raise RuntimeError(f"timed out waiting for {describe}{detail}")


def compose(override: Path, *args: str, check: bool = True, timeout: float = 900.0):
    command = [
        "docker",
        "compose",
        "-p",
        PROJECT,
        "-f",
        str(REPO / "docker-compose.yml"),
        "-f",
        str(override),
        "--project-directory",
        str(REPO),
        *args,
    ]
    result = subprocess.run(
        command, cwd=REPO, capture_output=True, text=True, timeout=timeout
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"docker compose {' '.join(args)} failed\n{result.stdout}\n{result.stderr}"
        )
    return result


def write_override(directory: Path, verify: str) -> Path:
    path = directory / "override.yml"
    path.write_text(
        "services:\n"
        "  control:\n"
        "    environment:\n"
        "      SKEIN_GITHUB_TOKEN: \"drill-token\"\n"
        "      SKEIN_GITHUB_API: \"http://host.docker.internal:18765\"\n"
        "      SKEIN_GITHUB_REPOS: '{\"demo\":\"owner/repo\"}'\n"
        "      SKEIN_GITHUB_BASE: \"main\"\n"
        "  node:\n"
        "    environment:\n"
        f"      VERIFY_COMMAND: {json.dumps(verify)}\n",
        encoding="utf-8",
    )
    return path


def wait_control() -> None:
    wait_for(
        "control /health/ready",
        lambda: http("GET", "/health/ready").get("status") == "ready",
        120,
    )


def wait_node(after: float = 0.0) -> None:
    """Wait for a node that is online and has reported since ``after``.

    The nodes table keeps ``status=online`` across a control-plane restart, so a bare
    status check can win the race against the actual WebSocket reconnect.
    """

    def online() -> bool:
        nodes = http("GET", "/internal/nodes")["nodes"]
        return any(
            node["status"] == "online" and float(node.get("last_seen") or 0) >= after
            for node in nodes
        )

    wait_for("node online", online, 120)


def create_and_dispatch(tag: str) -> str:
    created = http(
        "POST",
        "/internal/triggers",
        {
            "source": "community",
            "external_id": tag,
            "thread_key": tag,
            "title": f"Drill {tag}",
            "text": "The demo calculator is broken.",
            "mentioned": True,
        },
    )
    ticket_id = created["ticket_id"]
    result = http(
        "POST",
        f"/internal/tickets/{ticket_id}/dispatch?repo_target=demo",
        timeout=60,
    )
    if not result.get("ok"):
        raise RuntimeError(f"dispatch failed: {result}")
    return ticket_id


def ticket(ticket_id: str) -> dict:
    return http("GET", f"/internal/tickets/{ticket_id}")


def wait_review(ticket_id: str, timeout: float = 150) -> dict:
    def reviewed() -> dict | None:
        detail = ticket(ticket_id)
        return detail if detail["ticket"]["status"] == "review" else None

    return wait_for(f"ticket {ticket_id} review", reviewed, timeout)


def wait_pr(ticket_id: str, timeout: float = 90) -> dict:
    def has_pr() -> dict | None:
        detail = ticket(ticket_id)
        return detail if (detail.get("receipt") or {}).get("pr_url") else None

    return wait_for(f"ticket {ticket_id} PR", has_pr, timeout)


def drill_a1(override: Path) -> None:
    print("[A1] receipt committed with the forge down; restart must backfill one PR")
    FORGE.reset("down")
    ticket_id = create_and_dispatch("drill-a1")
    detail = wait_review(ticket_id)
    assert (detail.get("receipt") or {}).get("pr_url") in (None, ""), detail
    assert FORGE.created == [], FORGE.created

    FORGE.reset("up")
    restart_at = time.time()
    compose(override, "kill", "control")
    compose(override, "start", "control")
    wait_control()
    wait_node(restart_at)
    detail = wait_pr(ticket_id)
    assert FORGE.created and len(FORGE.created) == 1, FORGE.created
    receipt = detail["receipt"]
    assert receipt["pr_url"] == FORGE.created[0]["html_url"], receipt
    print("[A1] PASS one PR backfilled:", receipt["pr_url"])


def drill_a2(override: Path) -> None:
    print("[A2] forge accepted the PR then hung; restart must converge on it")
    # A1 restarted the control plane; wait for the node's reconnect before dispatching.
    wait_node()
    FORGE.reset("hang")
    ticket_id = create_and_dispatch("drill-a2")
    wait_review(ticket_id)
    wait_for("the forge to accept the PR", lambda: len(FORGE.created) == 1, 30)
    assert (ticket(ticket_id).get("receipt") or {}).get("pr_url") in (None, "")

    restart_at = time.time()
    compose(override, "kill", "control")
    FORGE.reset("up")
    compose(override, "start", "control")
    wait_control()
    wait_node(restart_at)
    detail = wait_pr(ticket_id)
    assert len(FORGE.created) == 1, FORGE.created
    assert (detail.get("receipt") or {}).get("pr_url") == FORGE.created[0]["html_url"]
    print("[A2] PASS replay converged on the existing PR")


def drill_b(override_quick: Path, directory: Path) -> None:
    print("[B] node killed after the commit, before its result was persisted")
    FORGE.reset("up")
    slow = write_override(directory, VERIFY_SLOW)
    started = time.time()
    compose(slow, "up", "-d", "--force-recreate", "node")
    wait_node(started)

    ticket_id = create_and_dispatch("drill-b")
    wait_for(
        "ticket running",
        lambda: ticket(ticket_id)["ticket"]["status"] in ("assigned", "running"),
        60,
    )
    # The mock agent commits immediately; verification is the 45 s sleep.
    time.sleep(6)
    assert ticket(ticket_id)["ticket"]["status"] != "review"
    compose(slow, "kill", "node")
    time.sleep(2)
    assert ticket(ticket_id)["ticket"]["status"] != "review"
    started = time.time()
    compose(slow, "start", "node")
    wait_node(started)

    detail = wait_review(ticket_id, timeout=180)
    receipt = detail["receipt"]
    assert receipt.get("recovered") is True, receipt
    commits = [line for line in str(receipt.get("commits") or "").splitlines() if line.strip()]
    assert len(commits) == 1, commits
    # The ticket moves to review before the control plane's forge call completes.
    wait_for("the recovered result to open a PR", lambda: len(FORGE.created) == 1, 30)
    assert FORGE.created, "expected the recovered result to open a PR"
    print("[B] PASS recovered one commit without re-running the agent")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("drill", choices=["a1", "a2", "b", "all"], default="all", nargs="?")
    args = parser.parse_args()

    server = ThreadingHTTPServer(("0.0.0.0", FORGE_PORT), ForgeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    directory = Path(tempfile.mkdtemp(prefix="skein-drill-"))
    quick = write_override(directory, VERIFY_QUICK)

    try:
        compose(quick, "up", "-d", "--build", "control", "node")
        wait_control()
        wait_node()

        if args.drill in ("a1", "all"):
            drill_a1(quick)
        if args.drill in ("a2", "all"):
            drill_a2(quick)
        if args.drill in ("b", "all"):
            drill_b(quick, directory)
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"DRILL FAILED: {exc}", file=sys.stderr)
        for service in ("control", "node"):
            logs = compose(quick, "logs", "--tail=60", service, check=False).stdout
            print(f"--- {service} logs ---\n{logs[-6000:]}", file=sys.stderr)
        return 1
    finally:
        server.shutdown()
        compose(quick, "down", "--volumes", check=False)


if __name__ == "__main__":
    raise SystemExit(main())
