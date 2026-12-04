"""Real node + real git repository + a committing agent.

This is the system-level test the unit suite cannot replace. The agent is deliberately not
the docker demo mock: it edits the fixture and creates real commits, so the control-plane
verifier and the review gate read the same objects a person would inspect.

Two deliveries are exercised:

* ``E2E_MODE=fix``: the agent repairs the implementation. The node's repository test and
  the control plane's independent, fixed assertion both pass, and an owner can approve.
* ``E2E_MODE=fake``: the agent leaves the bug and weakens the repository test so the
  node-reported check passes. The control plane runs its own assertion on the same head,
  records ``mismatch=1``, and approval is refused with ``control_verification_required``.

Run with ``SKEIN_E2E=1 python -m pytest tests/test_e2e_real_node.py -q`` after
``npm install`` in ``services/node-agent``. CI runs the same command in its e2e job.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.e2e

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTROL_DIR = REPO_ROOT / "services" / "control"
NODE_DIR = REPO_ROOT / "services" / "node-agent"
AGENT = NODE_DIR / "test" / "e2e-agent.mjs"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _init_fixture(path: Path) -> None:
    path.mkdir()
    (path / "calculator.py").write_text(
        "def add(a, b):\n    return a - b\n", encoding="utf-8"
    )
    (path / "test_calculator.py").write_text(
        "from calculator import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["git", "init", "-b", "main"],
        cwd=str(path),
        capture_output=True,
        text=True,
        check=True,
    )
    _git(path, "config", "user.name", "Skein E2E")
    _git(path, "config", "user.email", "e2e@example.invalid")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "fixture: known-failing add")


def _trusted_check(path: Path) -> Path:
    # Outside the repository on purpose: an agent that edits the repository's tests must
    # not be able to change the control plane's check.
    path.write_text(
        "import os\nimport sys\n\n"
        "sys.path.insert(0, os.getcwd())\n"
        "import calculator\n\n"
        "assert calculator.add(2, 3) == 5\n",
        encoding="utf-8",
    )
    return path


class Stack:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.master = f"e2e-master-{self.port}"
        self.node_token = f"snt_e2e_{self.port}"
        self.node_id = "n-e2e"
        self.proxy_secret = f"e2e-proxy-{self.port}"
        self.repo = tmp_path / "fixture"
        self.control: subprocess.Popen[str] | None = None
        self.node: subprocess.Popen[str] | None = None
        self.logs: dict[str, Path] = {}

    def start(self) -> None:
        if not AGENT.exists():
            pytest.skip(f"missing e2e agent at {AGENT}")
        if shutil.which("git") is None or shutil.which("node") is None:
            pytest.skip("git and node are required for the e2e test")
        if not (NODE_DIR / "node_modules" / "ws" / "package.json").exists():
            pytest.skip("run npm install in services/node-agent first")
        _init_fixture(self.repo)
        check = _trusted_check(self.tmp / "trusted_check.py")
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
            "SKEIN_VERIFIER_REPOS": json.dumps({"fixture": str(self.repo)}),
            "SKEIN_VERIFIER_COMMAND": f'"{sys.executable}" "{check}"',
            "SKEIN_VERIFIER_TIMEOUT": "60",
            "SKEIN_REVIEW_REQUIRE_VERIFICATION": "1",
            "SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION": "1",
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
            "NODE_NAME": "e2e node",
            "REPO_TARGETS": "fixture",
            "REPO_MAP": json.dumps({"fixture": str(self.repo)}),
            "MAX_WORKERS": "1",
            "CLAUDE_BIN": str(AGENT),
            "PUSH_BRANCH": "0",
            "VERIFY_COMMAND": f'"{sys.executable}" -m pytest -q',
            "NODE_STATE_DIR": str(self.tmp / "node-state"),
            "IS_SANDBOX": "0",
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

    def machine(self) -> dict[str, str]:
        return {"X-Skein-Token": self.master}

    def review_headers(self) -> dict[str, str]:
        return {
            "X-Skein-Auth-Secret": self.proxy_secret,
            "X-Forwarded-User": "e2e-reviewer",
            "X-Forwarded-Groups": "owners",
        }

    def run_ticket(self, mode: str) -> tuple[str, dict]:
        external_id = f"e2e-{mode}-{time.time_ns()}"
        created = self.client.post(
            "/internal/triggers",
            headers=self.machine(),
            json={
                "source": "community",
                "external_id": external_id,
                "thread_key": external_id,
                "title": f"E2E {mode} calculator",
                "text": f"E2E_MODE={mode}\nFix the calculator add function.",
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
                "dispatch did not reach the node:\n"
                + self.log_tail("node")
                + "\n"
                + self.log_tail("control")
            )

        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            response = self.client.get(
                f"/internal/tickets/{ticket_id}", headers=self.machine()
            )
            assert response.status_code == 200, response.text
            detail = response.json()
            status = detail["ticket"]["status"]
            if status == "review":
                return ticket_id, self._wait_control(ticket_id)
            if status in ("rejected", "done"):
                raise AssertionError(f"unexpected final status {status}: {detail}")
            time.sleep(0.2)
        raise AssertionError(
            "ticket did not reach review:\n"
            + self.log_tail("node")
            + "\n"
            + self.log_tail("control")
        )

    def _wait_control(self, ticket_id: str) -> dict:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            response = self.client.get(
                f"/internal/tickets/{ticket_id}", headers=self.machine()
            )
            assert response.status_code == 200, response.text
            detail = response.json()
            latest = (detail.get("control_verifications") or [{}])[0]
            if latest.get("state") not in (None, "pending"):
                return detail
            time.sleep(0.2)
        raise AssertionError(
            "control verification did not settle:\n"
            + self.log_tail("node")
            + "\n"
            + self.log_tail("control")
        )

    def review(self, ticket_id: str, decision: str) -> httpx.Response:
        return self.client.post(
            f"/internal/tickets/{ticket_id}/review",
            json={"decision": decision},
            headers=self.review_headers(),
        )


def _show(repo: Path, head_sha: str) -> str:
    shown = _git(repo, "show", "--name-only", "--format=", head_sha)
    assert shown.returncode == 0, shown.stderr
    return shown.stdout


@pytest.mark.skipif(
    os.environ.get("SKEIN_E2E") != "1",
    reason="set SKEIN_E2E=1 to run the real node + repository e2e",
)
def test_real_node_fixes_a_fixture_and_catches_false_green(tmp_path: Path) -> None:
    stack = Stack(tmp_path)
    passed = False
    try:
        stack.start()

        honest_id, honest = stack.run_ticket("fix")
        assert honest["review"]["verification_state"] == "passed", honest
        assert honest["review"]["control_verification_state"] == "passed", honest
        control = honest["control_verifications"][0]
        assert (control["state"], control["node_state"], control["mismatch"]) == (
            "passed",
            "passed",
            0,
        )
        head = honest["receipt"]["head_sha"]
        assert "calculator.py" in set(_show(stack.repo, head).splitlines())
        approved = stack.review(honest_id, "approve")
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "done"

        fake_id, fake = stack.run_ticket("fake")
        assert fake["review"]["verification_state"] == "passed", fake
        assert fake["review"]["control_verification_state"] == "failed", fake
        control = fake["control_verifications"][0]
        assert (control["state"], control["node_state"], control["mismatch"]) == (
            "failed",
            "passed",
            1,
        )
        fake_head = fake["receipt"]["head_sha"]
        changed = set(_show(stack.repo, fake_head).splitlines())
        assert "test_calculator.py" in changed
        assert "calculator.py" not in changed
        blocked = stack.review(fake_id, "approve")
        assert (blocked.status_code, blocked.json().get("detail")) == (
            409,
            "control_verification_required",
        )
        rejected = stack.review(fake_id, "reject")
        assert rejected.status_code == 200, rejected.text
        assert rejected.json()["status"] == "rejected"
        passed = True
    finally:
        stack.stop(keep=not passed)
