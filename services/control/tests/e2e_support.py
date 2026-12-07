"""Shared harness for the pilot-delivery e2e: a bare origin, a fake forge, a stack.

Extends the real-node harness of test_e2e_real_node.py with the pieces the P0 pilot
needs: the node pushes fix branches to a bare origin, the control plane opens draft
PRs through a fake forge (a real HTTP server), and a pre-receive hook can slow pushes
down. Still fully local; still gated behind SKEIN_E2E=1.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTROL_DIR = REPO_ROOT / "services" / "control"
NODE_DIR = REPO_ROOT / "services" / "node-agent"
AGENT = NODE_DIR / "test" / "e2e-agent.mjs"

SLUG = "acme/fixture"
OWNER = "acme"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if check and done.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {done.stderr}")
    return done


class Repos:
    """A bare origin plus a working clone the node serves."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.origin = root / "fixture-origin.git"
        self.clone = root / "fixture"
        self.origin.mkdir()
        git(self.origin, "init", "--bare", "-b", "main")
        self.clone.mkdir()
        git(self.clone, "init", "-b", "main")
        git(self.clone, "config", "user.name", "Skein E2E")
        git(self.clone, "config", "user.email", "e2e@example.invalid")
        (self.clone / "calculator.py").write_text(
            "def add(a, b):\n    return a - b\n", encoding="utf-8"
        )
        (self.clone / "test_calculator.py").write_text(
            "from calculator import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n",
            encoding="utf-8",
        )
        git(self.clone, "add", ".")
        git(self.clone, "commit", "-m", "fixture: known-failing add")
        git(self.clone, "remote", "add", "origin", str(self.origin))
        git(self.clone, "push", "-u", "origin", "main")

    def trusted_check(self) -> Path:
        # Outside the repository on purpose: an agent that weakens the repository's
        # tests must not be able to change the control plane's check.
        path = self.root / "trusted_check.py"
        path.write_text(
            "import os\nimport sys\n\n"
            "sys.path.insert(0, os.getcwd())\n"
            "import calculator\n\n"
            "assert calculator.add(2, 3) == 5\n",
            encoding="utf-8",
        )
        return path

    def slow_hook(self, seconds: float) -> None:
        """A pre-receive hook that stalls every push and records its start/end times."""
        self.hook_log = self.root / "hook-events.log"
        log = str(self.hook_log).replace("\\", "/")
        hook = self.origin / "hooks" / "pre-receive"
        hook.write_text(
            "#!/bin/sh\n"
            f'printf "start %s\\n" "$(date +%s)" >> "{log}"\n'
            f"sleep {seconds}\n"
            f'printf "end %s\\n" "$(date +%s)" >> "{log}"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        hook.chmod(0o755)

    def hook_events(self) -> list[tuple[str, float]]:
        """(phase, epoch seconds) pairs recorded by slow_hook; empty without the hook."""
        path = getattr(self, "hook_log", None)
        if path is None or not path.exists():
            return []
        events: list[tuple[str, float]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            kind, _, stamp = line.partition(" ")
            try:
                events.append((kind, float(stamp)))
            except ValueError:
                continue
        return events

    def break_origin(self) -> None:
        git(self.clone, "remote", "set-url", "origin", str(self.root / "origin-gone.git"))

    def restore_origin(self) -> None:
        git(self.clone, "remote", "set-url", "origin", str(self.origin))

    def remote_head(self, ref: str) -> str:
        shown = git(self.origin, "rev-parse", ref)
        return shown.stdout.strip()


class FakeForge:
    """A GitHub-shaped forge: find_open (GET) and create (POST), with failure control."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.pulls: list[dict] = []
        self.fail_remaining = 0
        self.create_calls = 0
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def fail_next_creates(self, count: int) -> None:
        with self.lock:
            self.fail_remaining = count

    def stop(self) -> None:
        self._server.shutdown()
        self._thread.join(timeout=5)

    def _handler(self):
        forge = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parsed = self.path.split("?", 1)
                path = parsed[0]
                if path == f"/repos/{SLUG}/pulls":
                    from urllib.parse import parse_qs, unquote

                    query = parse_qs(parsed[1] if len(parsed) > 1 else "")
                    head = unquote(query.get("head", [""])[0])
                    with forge.lock:
                        found = [
                            item
                            for item in forge.pulls
                            if item["head"] == head.split(":", 1)[-1]
                        ]
                    self._json(200, found)
                    return
                self._json(404, {"message": "not found"})

            def do_POST(self) -> None:
                if self.path != f"/repos/{SLUG}/pulls":
                    self._json(404, {"message": "not found"})
                    return
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                with forge.lock:
                    forge.create_calls += 1
                    if forge.fail_remaining > 0:
                        forge.fail_remaining -= 1
                        self._json(500, {"message": "forge exploded (planned)"})
                        return
                    number = len(forge.pulls) + 1
                    record = {
                        "number": number,
                        "html_url": f"http://forge.test/pull/{number}",
                        "state": "open",
                        "head": str(body.get("head") or ""),
                        "base": {"ref": str(body.get("base") or "")},
                        # Record what the control plane asked for; the e2e asserts it.
                        "draft": bool(body.get("draft", False)),
                    }
                    forge.pulls.append(record)
                self._json(201, record)

            def _json(self, status: int, payload: object) -> None:
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: object) -> None:
                pass

        return Handler


class PilotStack:
    """Control plane + node with pushing and a forge, over the Repos fixture."""

    def __init__(self, tmp_path: Path, repos: Repos, forge: FakeForge) -> None:
        self.tmp = tmp_path
        self.repos = repos
        self.forge = forge
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.master = f"e2e-master-{self.port}"
        self.node_token = f"snt_e2e_{self.port}"
        self.node_id = "n-pilot"
        self.proxy_secret = f"e2e-proxy-{self.port}"
        self.control: subprocess.Popen[str] | None = None
        self.node: subprocess.Popen[str] | None = None
        self.logs: dict[str, Path] = {}
        self.client: httpx.Client | None = None

    def start(self, *, slow_git_s: float = 0.0) -> None:
        if not AGENT.exists():
            pytest.skip(f"missing e2e agent at {AGENT}")
        if shutil.which("git") is None or shutil.which("node") is None:
            pytest.skip("git and node are required for the e2e test")
        if not (NODE_DIR / "node_modules" / "ws" / "package.json").exists():
            pytest.skip("run npm install in services/node-agent first")
        check = self.repos.trusted_check()
        if slow_git_s > 0:
            self.repos.slow_hook(slow_git_s)
        self.control = self._spawn_control(check)
        self._wait_ready()
        self.node = self._spawn_node()
        self.client = httpx.Client(base_url=self.base, timeout=10.0)
        self._wait_node()

    def stop(self, keep: bool = False) -> None:
        for process in (self.node, self.control):
            if process is None or process.poll() is not None:
                continue
            process.terminate()
        for process in (self.node, self.control):
            if process is None:
                continue
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        if not keep:
            shutil.rmtree(self.tmp, ignore_errors=True)

    def restart_control(self) -> None:
        assert self.control is not None
        self.control.terminate()
        self.control.wait(timeout=10)
        check = self.repos.trusted_check()
        self.control = self._spawn_control(check)
        self._wait_ready()

    def force_pr_retry(self, ticket_id: str) -> None:
        """Make a pending draft PR due now (the durable backoff is unit-tested)."""
        import sqlite3

        conn = sqlite3.connect(self.tmp / "skein.db")
        try:
            conn.execute(
                "UPDATE dispatches SET pr_next_attempt_at = 0"
                " WHERE ticket_id = ? AND pr_url = ''",
                (ticket_id,),
            )
            conn.commit()
        finally:
            conn.close()

    def _spawn(self, argv: list[str], cwd: Path, env: dict[str, str], name: str) -> subprocess.Popen[str]:
        log_path = self.tmp / f"{name}.log"
        self.logs[name] = log_path
        log = log_path.open("w", encoding="utf-8")
        process = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            text=True,
        )
        log.close()
        return process

    def _spawn_control(self, check: Path) -> subprocess.Popen[str]:
        env = {
            **os.environ,
            "PYTHONPATH": str(CONTROL_DIR / "src"),
            "SKEIN_DB": str(self.tmp / "skein.db"),
            "SKEIN_BLOB_ROOT": str(self.tmp / "blobs"),
            "SKEIN_HOST": "127.0.0.1",
            "SKEIN_PORT": str(self.port),
            "SKEIN_TOKEN": self.master,
            "SKEIN_NODE_TOKENS": json.dumps({self.node_id: self.node_token}),
            "SKEIN_VERIFIER": "local",
            "SKEIN_VERIFIER_REPOS": json.dumps({"fixture": str(self.repos.origin)}),
            "SKEIN_VERIFIER_COMMAND": f'"{sys.executable}" "{check}"',
            "SKEIN_VERIFIER_TIMEOUT": "120",
            "SKEIN_VERIFIER_FETCH": "1",
            "SKEIN_REVIEW_REQUIRE_VERIFICATION": "1",
            "SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION": "1",
            "SKEIN_FORGE": "github",
            "SKEIN_GITHUB_TOKEN": "e2e-forge-token",
            "SKEIN_GITHUB_API": self.forge.base_url(),
            "SKEIN_GITHUB_REPOS": json.dumps({"fixture": {"slug": SLUG, "base": "main"}}),
            "SKEIN_WORKER_RETAIN": "0",
            "SKEIN_REQUIRE_AUTH": "1",
            "SKEIN_AUTH_PROVIDER": "headers",
            "SKEIN_AUTH_PROXY_SECRET": self.proxy_secret,
            "SKEIN_AUTH_OWNER_GROUPS": "owners",
            "SKEIN_AUTH_DEFAULT_ROLE": "member",
            "SKEIN_PUBLIC_URL": self.base,
            "SKEIN_ROUTER": "off",
            "SKEIN_LOG_FORMAT": "text",
        }
        return self._spawn([sys.executable, "-m", "skein"], CONTROL_DIR, env, "control")

    def _spawn_node(self) -> subprocess.Popen[str]:
        env = {
            **os.environ,
            "SKEIN_CONTROL_URL": self.base,
            "NODE_TOKEN": self.node_token,
            "NODE_ID": self.node_id,
            "NODE_NAME": "pilot node",
            "REPO_TARGETS": "fixture",
            "REPO_MAP": json.dumps({"fixture": str(self.repos.clone)}),
            "MAX_WORKERS": "1",
            "CLAUDE_BIN": str(AGENT),
            "PUSH_BRANCH": "1",
            "VERIFY_COMMAND": f'"{sys.executable}" -m pytest -q',
            "NODE_STATE_DIR": str(self.tmp / "node-state"),
            "IS_SANDBOX": "0",
            "HEARTBEAT_INTERVAL_MS": "1000",
        }
        return self._spawn([shutil.which("node") or "node", str(NODE_DIR / "node-agent.mjs")], NODE_DIR, env, "node")

    def log_tail(self, name: str, limit: int = 4000) -> str:
        path = self.logs.get(name)
        if path is None or not path.exists():
            return ""
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]

    def _wait_ready(self) -> None:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if httpx.get(self.base + "/health/ready", timeout=1.0).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if self.control is not None and self.control.poll() is not None:
                raise AssertionError("control exited:\n" + self.log_tail("control"))
            time.sleep(0.1)
        raise AssertionError("control did not become ready:\n" + self.log_tail("control"))

    def _wait_node(self) -> None:
        assert self.client is not None
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            response = self.client.get("/internal/nodes", headers=self.machine())
            if response.status_code == 200 and self.node_id in {
                row["id"] for row in response.json()["nodes"]
            }:
                return
            if self.node is not None and self.node.poll() is not None:
                raise AssertionError("node exited:\n" + self.log_tail("node"))
            time.sleep(0.1)
        raise AssertionError("node did not register:\n" + self.log_tail("node"))

    def node_row(self) -> dict:
        assert self.client is not None
        response = self.client.get("/internal/nodes", headers=self.machine())
        assert response.status_code == 200, response.text
        for row in response.json()["nodes"]:
            if row["id"] == self.node_id:
                return row
        raise AssertionError(f"node {self.node_id} is not registered")

    def node_online(self) -> bool:
        return str(self.node_row().get("status")) == "online"

    def machine(self) -> dict[str, str]:
        return {"X-Skein-Token": self.master}

    def review_headers(self) -> dict[str, str]:
        return {
            "X-Skein-Auth-Secret": self.proxy_secret,
            "X-Forwarded-User": "e2e-reviewer",
            "X-Forwarded-Groups": "owners",
        }

    def deliver(self, title: str, timeout: float = 90.0) -> tuple[str, dict]:
        assert self.client is not None
        external_id = f"pilot-{title[:12]}-{time.time_ns()}"
        created = self.client.post(
            "/internal/triggers",
            headers=self.machine(),
            json={
                "source": "pilot",
                "external_id": external_id,
                "thread_key": external_id,
                "title": title,
                "text": f"E2E_MODE=fix\n{title}",
                "mentioned": True,
            },
        )
        assert created.status_code == 200, created.text
        ticket_id = created.json()["ticket_id"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            dispatched = self.client.post(
                f"/internal/tickets/{ticket_id}/dispatch",
                params={"repo_target": "fixture"},
                headers=self.machine(),
            )
            if dispatched.status_code == 200 and dispatched.json().get("ok"):
                break
            time.sleep(0.2)
        else:
            raise AssertionError(
                "dispatch did not reach the node:\n" + self.log_tail("node")
            )

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            response = self.client.get(
                f"/internal/tickets/{ticket_id}", headers=self.machine()
            )
            assert response.status_code == 200, response.text
            detail = response.json()
            status = detail["ticket"]["status"]
            if status == "review":
                return ticket_id, self._wait_control(ticket_id, detail)
            if status in ("rejected", "done"):
                raise AssertionError(f"unexpected final status {status}: {detail}")
            time.sleep(0.2)
        raise AssertionError(
            "ticket did not reach review:\n" + self.log_tail("node") + "\n" + self.log_tail("control")
        )

    def _wait_control(self, ticket_id: str, detail: dict, timeout: float = 60.0) -> dict:
        """Review needs the control plane's own check of the *current* head to settle."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            head = str((detail.get("receipt") or {}).get("head_sha") or "")
            settled = any(
                row.get("head_sha") == head and row.get("state") not in (None, "pending")
                for row in (detail.get("control_verifications") or [])
            )
            if head and settled:
                return detail
            time.sleep(0.5)
            detail = self.detail(ticket_id)
        raise AssertionError(
            "control verification did not settle:\n"
            + self.log_tail("node")
            + "\n"
            + self.log_tail("control")
        )

    def detail(self, ticket_id: str) -> dict:
        assert self.client is not None
        response = self.client.get(
            f"/internal/tickets/{ticket_id}", headers=self.machine()
        )
        assert response.status_code == 200, response.text
        return response.json()

    def followup(self, ticket_id: str, title: str, timeout: float = 120.0) -> dict:
        """A second trigger on the ticket's own thread; wait for its fresh candidate.

        With retention off the released worker is resumed from the candidate head, so the
        same ticket comes back to review with a *new* candidate and the old one is stale.
        """
        assert self.client is not None
        before = self.detail(ticket_id)
        thread = before.get("thread") or {}
        candidate = (before.get("review") or {}).get("candidate") or {}
        previous = str(candidate.get("candidate_id") or "")
        assert previous, f"ticket is not in review with a candidate: {before}"
        created = self.client.post(
            "/internal/triggers",
            headers=self.machine(),
            json={
                "source": str(thread.get("source") or "pilot"),
                "external_id": f"pilot-followup-{time.time_ns()}",
                "thread_key": str(thread.get("thread_key") or ""),
                "title": title,
                "text": f"E2E_MODE=fix\n{title}",
                "mentioned": True,
            },
        )
        assert created.status_code == 200, created.text
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            latest = self.detail(ticket_id)
            status = latest["ticket"]["status"]
            candidate = (latest.get("review") or {}).get("candidate") or {}
            if status == "review" and candidate.get("candidate_id") not in (None, "", previous):
                return self._wait_control(ticket_id, latest)
            if status in ("done", "rejected"):
                raise AssertionError(f"ticket left review without a new candidate: {latest}")
            time.sleep(0.3)
        raise AssertionError(
            "follow-up did not produce a new candidate:\n"
            + self.log_tail("node")
            + "\n"
            + self.log_tail("control")
        )

    def review(
        self, ticket_id: str, decision: str, candidate: dict | None = None
    ) -> httpx.Response:
        assert self.client is not None
        body: dict = {"decision": decision}
        if candidate is not None:
            # Both fields are sent, empty included: the review asserts the exact
            # candidate the reviewer saw.
            body.update(
                {
                    "candidate_id": str(candidate.get("candidate_id") or ""),
                    "dispatch_id": str(candidate.get("dispatch_id") or ""),
                    "head_sha": str(candidate.get("head_sha") or ""),
                }
            )
        return self.client.post(
            f"/internal/tickets/{ticket_id}/review",
            json=body,
            headers=self.review_headers(),
        )
