import asyncio
import json
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from channel_helpers import (
    FIRST_RESULT,
    FakePR,
    FakeWS,
    dispatched,
    make_ticket,
    register,
    worker_row,
)

from skein import context, db, scheduler, store, triggers, ui_api
from skein.channel import ChannelHub
from skein.node_tokens import NodeTokenStore
from skein.notify import Notifier
from skein.triggers import TriggerIn
from skein.verifier import LocalVerifier, VerificationResult


@pytest.fixture()
def rig(tmp_path):
    conn = db.connect(tmp_path / "c.db")
    db.migrate(conn)
    tokens = NodeTokenStore(conn)
    tokens.declare("n1", "node-token")
    hub = ChannelHub(conn, tokens, {"app": "/srv/app"}, retain_workers=True)
    yield conn, hub
    conn.close()


def completed(conn, hub, ws, external_id="event-1"):
    """A normal first dispatch that succeeded and left the worker retained for review."""
    ticket_id, result = dispatched(conn, hub, ws, external_id)
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, result["worker_id"]),
        )
    )
    return ticket_id, result


def direct_trigger(
    conn,
    worker_id=None,
    external_id="follow-1",
    text="Please also cover the empty case.",
):
    """Ingest a follow-up through the active write binding without delivering it yet."""
    ingested = triggers.ingest(
        conn,
        TriggerIn(
            source="community",
            external_id=external_id,
            thread_key="thread-event-1",
            text=text,
            mentioned=True,
        ),
    )
    assert ingested.state == "delivering"
    if worker_id is not None:
        assert ingested.worker_id == worker_id
    return ingested.trigger_id, text


def followup(conn, hub, worker_id, external_id="follow-1"):
    """Ingest a real trigger through the active write binding and steer the worker."""
    trigger_id, text = direct_trigger(conn, worker_id, external_id)
    assert asyncio.run(hub.steer(worker_id, trigger_id, text)) is True
    return trigger_id


def register_workers(hub, ws, workers, capabilities=("steer",)):
    return asyncio.run(
        hub._register(
            {
                "t": "node.register",
                "node_id": "n1",
                "token": "node-token",
                "repo_targets": ["app"],
                "capabilities": list(capabilities),
                "max_workers": 2,
                "workers": workers,
            },
            ws,
        )
    )


class SlowSteerWS(FakeWS):
    """Holds a steer send open until the test releases it."""

    sending = None
    release = None

    async def send_json(self, message):
        if message.get("t") == "worker.steer":
            self.sent.append(message)
            self.sending.set()
            await self.release.wait()
        else:
            await super().send_json(message)


class FlakySteerWS(FakeWS):
    """Fails the first steer write, as a transport hiccup would."""

    def __init__(self, failures=1):
        super().__init__()
        self.failures = failures

    async def send_json(self, message):
        if message.get("t") == "worker.steer" and self.failures:
            self.failures -= 1
            raise RuntimeError("socket write failed")
        await super().send_json(message)


def steer_result(head_sha="def5678", *, ok=True, verification="passed"):
    return {
        "ok": ok,
        "branch": "fix/sk-1",
        "head_sha": head_sha,
        "pushed": ok and bool(head_sha),
        "verification": {
            "state": verification,
            "command": "python -m pytest -q",
            "exit_code": 0,
            "log_tail": "log",
            "head_sha": head_sha,
        },
    }


def apply_steer(hub, worker_id, trigger_id, result):
    asyncio.run(
        hub._on_steer(
            {
                "t": "steer_applied",
                "worker_id": worker_id,
                "trigger_id": trigger_id,
                "result": result,
            },
            "steer_applied",
        )
    )


def send_status_frame(hub, worker_id, trigger_id, kind):
    msg = {"t": kind, "worker_id": worker_id, "trigger_id": trigger_id}
    if kind == "steer_accepted":
        asyncio.run(hub._on_steer(msg, kind))
    else:
        hub._on_out_of_scope(msg, {"id": worker_id})


def verification_heads(conn, ticket_id):
    return [
        row["head_sha"]
        for row in conn.execute(
            "SELECT head_sha FROM verifications WHERE ticket_id = ? ORDER BY rowid",
            (ticket_id,),
        )
    ]


class FakeVerifier:
    name = "fake"

    def __init__(self, result):
        self.result = result
        self.calls = []
        self.commands = []

    def verify(self, *, repo_target, head_sha, command=""):
        self.calls.append((repo_target, head_sha))
        self.commands.append(command)
        return self.result


def wait_for_control(conn, ticket_id, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = conn.execute(
            "SELECT * FROM control_verifications WHERE ticket_id = ?"
            " ORDER BY rowid DESC LIMIT 1",
            (ticket_id,),
        ).fetchone()
        if row is not None and str(row["state"]) != "pending":
            return row
        time.sleep(0.01)
    raise AssertionError("control verification did not finish")


def hub_with_verifier(rig, verifier):
    conn, base = rig
    return ChannelHub(
        conn,
        base._node_tokens,
        {"app": "/srv/app"},
        retain_workers=True,
        verifier=verifier,
    )


def test_node_passed_but_control_failed_blocks_review(rig):
    conn, _ = rig
    verifier = FakeVerifier(
        VerificationResult(
            state="failed",
            command="python -m pytest -q",
            exit_code=1,
            log_tail="control observed a failure",
            head_sha="abc1234",
        )
    )
    hub = hub_with_verifier(rig, verifier)
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, result["worker_id"]),
        )
    )
    row = wait_for_control(conn, ticket_id)
    assert (row["state"], row["node_state"], row["mismatch"]) == ("failed", "passed", 1)
    assert verifier.calls == [("app", "abc1234")]
    conflict = store.apply_review(
        conn,
        ticket_id,
        "approve",
        require_verification=True,
        require_control_verification=True,
    )
    assert conflict == "control_verification_required"
    assert store.apply_review(conn, ticket_id, "approve", require_verification=True) == ""


def test_control_passed_satisfies_the_independent_gate(rig):
    conn, _ = rig
    verifier = FakeVerifier(
        VerificationResult(
            state="passed",
            command="python -m pytest -q",
            exit_code=0,
            log_tail="control observed a pass",
            head_sha="abc1234",
        )
    )
    hub = hub_with_verifier(rig, verifier)
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, result["worker_id"]),
        )
    )
    row = wait_for_control(conn, ticket_id)
    assert (row["state"], row["mismatch"]) == ("passed", 0)
    assert (
        store.apply_review(
            conn,
            ticket_id,
            "approve",
            require_verification=True,
            require_control_verification=True,
        )
        == ""
    )


def test_recovery_schedules_a_missing_control_verification(rig):
    conn, _ = rig
    verifier = FakeVerifier(VerificationResult(state="passed", head_sha="abc1234"))
    hub = hub_with_verifier(rig, verifier)
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, result["worker_id"]),
        )
    )
    wait_for_control(conn, ticket_id)
    conn.execute("DELETE FROM control_verifications WHERE ticket_id = ?", (ticket_id,))
    assert hub.recover_control_verifications() == 1
    row = wait_for_control(conn, ticket_id)
    assert row["state"] == "passed"


def _steer_then_fail(conn, hub, ws):
    ticket_id, result = dispatched(conn, hub, ws)
    trigger_id = followup(conn, hub, result["worker_id"])
    apply_steer(hub, result["worker_id"], trigger_id, steer_result("mid1234"))
    asyncio.run(
        hub._on_result(
            {
                "t": "result",
                "worker_id": result["worker_id"],
                "result": {"ok": False, "summary": "node lost"},
            },
            worker_row(conn, result["worker_id"]),
        )
    )
    row = dispatch_row(conn, result["dispatch_id"])
    assert (row["state"], row["head_sha"]) == ("failed", "mid1234")
    return ticket_id


def test_a_failed_turn_after_a_steer_still_schedules_the_candidate(rig):
    conn, _ = rig
    verifier = FakeVerifier(VerificationResult(state="passed", head_sha="mid1234"))
    hub = hub_with_verifier(rig, verifier)
    ws = FakeWS()
    register(hub, ws)
    ticket_id = _steer_then_fail(conn, hub, ws)
    row = wait_for_control(conn, ticket_id)
    assert (row["state"], row["head_sha"]) == ("passed", "mid1234")
    assert (
        store.apply_review(
            conn,
            ticket_id,
            "approve",
            require_verification=True,
            require_control_verification=True,
        )
        == ""
    )


def test_startup_recovery_schedules_a_candidate_from_a_failed_dispatch(rig):
    conn, base = rig
    ws = FakeWS()
    register(base, ws)
    ticket_id = _steer_then_fail(conn, base, ws)
    assert (
        conn.execute("SELECT COUNT(*) FROM control_verifications").fetchone()[0] == 0
    )
    verifier = FakeVerifier(VerificationResult(state="passed", head_sha="mid1234"))
    hub = hub_with_verifier(rig, verifier)
    assert hub.recover_control_verifications() >= 1
    row = wait_for_control(conn, ticket_id)
    assert (row["state"], row["head_sha"]) == ("passed", "mid1234")


def test_startup_recovery_retries_an_error_check(rig):
    conn, _ = rig
    failing = FakeVerifier(VerificationResult(state="error", reason="repo_not_configured"))
    hub = hub_with_verifier(rig, failing)
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, result["worker_id"]),
        )
    )
    row = wait_for_control(conn, ticket_id)
    assert (row["state"], row["reason"]) == ("error", "repo_not_configured")

    passing = FakeVerifier(VerificationResult(state="passed", head_sha="abc1234"))
    hub2 = hub_with_verifier(rig, passing)
    assert hub2.recover_control_verifications(retry_errors=True) >= 1
    latest = wait_for_control(conn, ticket_id)
    assert (latest["state"], latest["mismatch"]) == ("passed", 0)
    assert passing.calls == [("app", "abc1234")]


def _candidate_repo(path, content):
    path.mkdir()
    subprocess.run(
        ["git", "-C", str(path), "init"], check=True, capture_output=True
    )
    (path / "ok.txt").write_text(content, encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(path), "add", "ok.txt"], check=True, capture_output=True
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=Skein Test",
            "-c",
            "user.email=skein@example.invalid",
            "commit",
            "-m",
            "candidate",
        ],
        check=True,
        capture_output=True,
    )
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _content_check_command() -> str:
    code = (
        "from pathlib import Path; import sys; "
        "sys.exit(0 if Path('ok.txt').read_text().strip() == 'ok' else 1)"
    )
    return f'"{sys.executable}" -c "{code}"'


def test_control_verification_runs_on_the_real_commit(rig, tmp_path):
    conn, _ = rig
    repo = tmp_path / "candidate"
    head = _candidate_repo(repo, "ok\n")
    hub = hub_with_verifier(
        rig, LocalVerifier({"app": str(repo)}, _content_check_command())
    )
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    node_result = {
        **FIRST_RESULT,
        "head_sha": head,
        "verification": {**FIRST_RESULT["verification"], "head_sha": head},
    }
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": node_result},
            worker_row(conn, result["worker_id"]),
        )
    )
    row = wait_for_control(conn, ticket_id)
    assert (row["state"], row["mismatch"], row["head_sha"]) == ("passed", 0, head)
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": node_result},
            worker_row(conn, result["worker_id"]),
        )
    )
    time.sleep(0.1)
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM control_verifications WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchone()[0]
        == 1
    )


def test_a_real_check_catches_a_node_that_reports_a_false_pass(rig, tmp_path):
    conn, _ = rig
    repo = tmp_path / "candidate"
    head = _candidate_repo(repo, "bad\n")
    hub = hub_with_verifier(
        rig, LocalVerifier({"app": str(repo)}, _content_check_command())
    )
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    node_result = {
        **FIRST_RESULT,
        "head_sha": head,
        "verification": {**FIRST_RESULT["verification"], "head_sha": head},
    }
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": node_result},
            worker_row(conn, result["worker_id"]),
        )
    )
    row = wait_for_control(conn, ticket_id)
    assert (row["state"], row["node_state"], row["mismatch"]) == ("failed", "passed", 1)


def test_register_rejects_a_bad_token(rig):
    _, hub = rig
    ws = FakeWS()
    assert register(hub, ws, node_id="n1") == "n1"
    bad = FakeWS()
    assert asyncio.run(
        hub._register({"t": "node.register", "node_id": "n2", "token": "wrong"}, bad)
    ) is None
    assert bad.sent[-1]["reason"] == "unauthorized"


def test_register_rejects_push_without_independent_verification(rig):
    _, hub = rig
    ws = FakeWS()
    assert asyncio.run(
        hub._register(
            {
                "t": "node.register",
                "node_id": "n1",
                "token": "node-token",
                "repo_targets": ["app"],
                "push_branch": True,
            },
            ws,
        )
    ) is None
    assert ws.sent[-1] == {
        "t": "error",
        "reason": "push_requires_independent_verification",
    }


def test_register_rejects_push_when_the_control_gate_is_off(rig):
    conn, base = rig
    hub = ChannelHub(
        conn,
        base._node_tokens,
        {"app": "/srv/app"},
        verifier=FakeVerifier(None),
        require_control_verification=False,
    )
    ws = FakeWS()
    assert asyncio.run(
        hub._register(
            {
                "t": "node.register",
                "node_id": "n1",
                "token": "node-token",
                "repo_targets": ["app"],
                "push_branch": True,
            },
            ws,
        )
    ) is None
    assert ws.sent[-1]["reason"] == "push_requires_independent_verification"


def test_register_accepts_push_with_independent_verification(rig):
    conn, base = rig
    hub = ChannelHub(
        conn,
        base._node_tokens,
        {"app": "/srv/app"},
        verifier=FakeVerifier(None),
        require_control_verification=True,
    )
    ws = FakeWS()
    assert asyncio.run(
        hub._register(
            {
                "t": "node.register",
                "node_id": "n1",
                "token": "node-token",
                "repo_targets": ["app"],
                "push_branch": True,
            },
            ws,
        )
    ) == "n1"
    assert ws.sent[-1] == {"t": "node.registered", "node_id": "n1"}


def test_pre_register_business_frames_are_rejected(rig):
    _, hub = rig
    ws = FakeWS([{"t": "result", "worker_id": "w-1", "result": {"ok": True}}])
    asyncio.run(hub.serve(ws))
    assert ws.sent == [{"t": "error", "reason": "register_required"}]
    assert ws.closed is True


def test_dispatch_is_persisted_before_send(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id = make_ticket(conn)
    result = asyncio.run(hub.dispatch_ticket(ticket_id, "app"))
    assert result["ok"]
    assert ws.sent[-1]["t"] == "worker.create"
    dispatch = conn.execute("SELECT * FROM dispatches WHERE id = ?", (result["dispatch_id"],)).fetchone()
    assert dispatch["state"] == "pending"
    worker = conn.execute("SELECT * FROM workers WHERE id = ?", (result["worker_id"],)).fetchone()
    assert worker["state"] == "creating"
    ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    assert ticket["status"] == "assigned"


def test_worker_created_creates_a_write_binding_and_sends_dispatch(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    assert ws.sent[-1]["t"] == "dispatch"
    sub = conn.execute(
        "SELECT * FROM thread_bindings WHERE worker_id = ?", (result["worker_id"],)
    ).fetchone()
    assert sub["state"] == "active" and sub["mode"] == "write"
    assert sub["work_id"] == ticket_id
    dispatch = conn.execute("SELECT state FROM dispatches WHERE id = ?", (result["dispatch_id"],)).fetchone()
    assert dispatch["state"] == "dispatched"


def test_the_dispatch_carries_acceptance_criteria_and_reproduction(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id = make_ticket(conn, external_id="acc-1")
    conn.execute(
        "UPDATE tickets SET reproduction = ?, acceptance = ? WHERE id = ?",
        (
            "Open the upload page; it crashes.",
            json.dumps(["the page returns 200", "no traceback"], ensure_ascii=False),
            ticket_id,
        ),
    )
    result = asyncio.run(hub.dispatch_ticket(ticket_id, "app"))
    asyncio.run(
        hub._on_worker_created(
            {
                "t": "worker.created",
                "worker_id": result["worker_id"],
                "dispatch_id": result["dispatch_id"],
                "session_id": "session-1",
            },
            "n1",
            worker_row(conn, result["worker_id"]),
            ws,
        )
    )
    frame = next(item for item in ws.sent if item["t"] == "dispatch")
    assert frame["ticket"]["reproduction"] == "Open the upload page; it crashes."
    assert frame["ticket"]["acceptance"] == ["the page returns 200", "no traceback"]


def test_a_ticket_without_extra_fields_dispatches_empty_context(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    _, result = dispatched(conn, hub, ws)
    frame = next(item for item in ws.sent if item["t"] == "dispatch")
    assert frame["ticket"]["reproduction"] == ""
    assert frame["ticket"]["acceptance"] == []
    assert result["ok"]


def test_the_baseline_carries_from_the_first_candidate_to_a_resume_dispatch(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, first = dispatched(conn, hub, ws, external_id="base-1")
    first_frame = next(item for item in ws.sent if item["t"] == "dispatch")
    assert first_frame["ticket"]["baseline"] == ""
    result = {
        **FIRST_RESULT,
        "base_commit": "abc1234",
        "base_sha": "a" * 40,
        "head_sha": "b" * 40,
        "changed_files": ["app/main.py"],
    }
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": first["worker_id"], "result": result},
            worker_row(conn, first["worker_id"]),
        )
    )
    candidate = store.current_candidate(conn, ticket_id)
    assert candidate["base_sha"] == "a" * 40

    # A replacement worker starting from the candidate head still gets the ticket
    # baseline, so its receipt covers the whole candidate rather than only its own turn.
    resumed = asyncio.run(hub.resume_ticket(ticket_id))
    assert resumed["ok"], resumed
    asyncio.run(
        hub._on_worker_created(
            {
                "t": "worker.created",
                "worker_id": resumed["worker_id"],
                "dispatch_id": resumed["dispatch_id"],
                "session_id": "session-2",
            },
            "n1",
            worker_row(conn, resumed["worker_id"]),
            ws,
        )
    )
    frames = [item for item in ws.sent if item["t"] == "dispatch"]
    assert frames[-1]["ticket"]["baseline"] == "a" * 40


def test_execution_overrides_travel_with_the_dispatch_and_control_verification(rig):
    conn, _ = rig
    calls = []

    class RecordingVerifier:
        name = "fake"

        def verify(self, *, repo_target, head_sha, command=""):
            calls.append((repo_target, head_sha, command))
            return VerificationResult(
                state="passed", head_sha=head_sha, command=command or "configured-check"
            )

    hub = hub_with_verifier(rig, RecordingVerifier())
    ws = FakeWS()
    register(hub, ws)
    ticket_id = make_ticket(conn, external_id="exec-1")
    store.set_ticket_execution(
        conn,
        ticket_id,
        {
            "verify_command": "python -m pytest -q tests/test_ui.py",
            "task_timeout_ms": 480_000,
            "verify_timeout_ms": 120_000,
            "strict_tools": True,
        },
    )
    result = asyncio.run(hub.dispatch_ticket(ticket_id, "app"))
    asyncio.run(
        hub._on_worker_created(
            {
                "t": "worker.created",
                "worker_id": result["worker_id"],
                "dispatch_id": result["dispatch_id"],
                "session_id": "session-1",
            },
            "n1",
            worker_row(conn, result["worker_id"]),
            ws,
        )
    )
    frame = next(item for item in ws.sent if item["t"] == "dispatch")
    assert frame["ticket"]["execution"] == {
        "verify_command": "python -m pytest -q tests/test_ui.py",
        "task_timeout_ms": 480_000,
        "verify_timeout_ms": 120_000,
        "strict_tools": True,
    }
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, result["worker_id"]),
        )
    )
    wait_for_control(conn, ticket_id)
    assert calls == [("app", "abc1234", "python -m pytest -q tests/test_ui.py")]
    row = conn.execute(
        "SELECT command FROM control_verifications WHERE ticket_id = ?"
        " ORDER BY created_at DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    assert row["command"] == "python -m pytest -q tests/test_ui.py"
    assert (
        store.apply_review(
            conn,
            ticket_id,
            "approve",
            require_verification=True,
            require_control_verification=True,
        )
        == ""
    )


def test_a_ticket_without_execution_overrides_sends_an_empty_object(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    dispatched(conn, hub, ws, external_id="exec-2")
    frame = next(item for item in ws.sent if item["t"] == "dispatch")
    assert frame["ticket"]["execution"] == {}


def test_scope_rules_travel_with_the_dispatch_and_gate_approval(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id = make_ticket(conn, external_id="scope-1")
    store.set_ticket_scope(conn, ticket_id, {"deny": ["frontend"]})
    result = asyncio.run(hub.dispatch_ticket(ticket_id, "app"))
    asyncio.run(
        hub._on_worker_created(
            {
                "t": "worker.created",
                "worker_id": result["worker_id"],
                "dispatch_id": result["dispatch_id"],
                "session_id": "session-1",
            },
            "n1",
            worker_row(conn, result["worker_id"]),
            ws,
        )
    )
    frame = next(item for item in ws.sent if item["t"] == "dispatch")
    assert frame["ticket"]["scope"] == {"allow": [], "deny": ["frontend"]}

    out_of_scope = {
        **FIRST_RESULT,
        "changed_files": ["backend/app.py", "frontend/src/App.tsx"],
    }
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": out_of_scope},
            worker_row(conn, result["worker_id"]),
        )
    )
    assert (
        store.apply_review(conn, ticket_id, "approve", require_verification=True)
        == "scope_violation"
    )
    detail = ui_api.ticket_detail(conn, ticket_id)
    assert detail["receipt"]["scope"]["restricted"] is True
    assert detail["receipt"]["scope"]["violations"] == ["frontend/src/App.tsx"]
    assert detail["receipt"]["changed_files"] == ["backend/app.py", "frontend/src/App.tsx"]
    bundle = context.build_ticket_context(conn, ticket_id)
    delivery = next(item for item in bundle["slices"] if item["kind"] == "delivery")
    assert "scope violations: frontend/src/App.tsx" in delivery["text"]

    # Widening the ticket's scope makes the same candidate approvable.
    store.set_ticket_scope(conn, ticket_id, {"allow": ["backend/**", "frontend/**"]})
    assert store.apply_review(conn, ticket_id, "approve", require_verification=True) == ""


def test_a_restricted_ticket_without_reported_files_cannot_be_approved(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws, external_id="scope-2")
    store.set_ticket_scope(conn, ticket_id, {"deny": ["frontend"]})
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, result["worker_id"]),
        )
    )
    assert (
        store.apply_review(conn, ticket_id, "approve", require_verification=True)
        == "scope_unverified"
    )


def test_result_moves_the_ticket_to_review_and_records_a_receipt(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    asyncio.run(
        hub._on_result(
            {
                "t": "result",
                "worker_id": result["worker_id"],
                "result": {
                    "ok": True,
                    "branch": "fix/sk-1",
                    "head_sha": "abc1234",
                    "pushed": True,
                    "verification": {
                        "state": "passed",
                        "command": "python -m pytest -q",
                        "exit_code": 0,
                        "log_tail": "ok",
                        "head_sha": "abc1234",
                    },
                },
            },
            conn.execute(
                "SELECT * FROM workers WHERE id = ?", (result["worker_id"],)
            ).fetchone(),
        )
    )
    ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    assert ticket["status"] == "review"
    verification = conn.execute("SELECT * FROM verifications WHERE ticket_id = ?", (ticket_id,)).fetchone()
    assert verification["state"] == "passed"
    worker = conn.execute("SELECT state FROM workers WHERE id = ?", (result["worker_id"],)).fetchone()
    assert worker["state"] == "idle"


def test_a_late_result_cannot_revive_a_terminal_ticket(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    conn.execute("UPDATE dispatches SET state = 'done' WHERE id = ?", (result["dispatch_id"],))
    conn.execute("UPDATE tickets SET status = 'done' WHERE id = ?", (ticket_id,))
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": {"ok": True}},
            conn.execute("SELECT * FROM workers WHERE id = ?", (result["worker_id"],)).fetchone(),
        )
    )
    ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    assert ticket["status"] == "done"


def test_a_frame_from_another_node_is_rejected(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws, node_id="n1")
    asyncio.run(
        hub._handle(
            {"t": "result", "worker_id": "not-mine", "result": {"ok": True}},
            "n1",
            ws,
        )
    )
    audit = conn.execute("SELECT action FROM audit WHERE action = 'channel.reject'").fetchone()
    assert audit is not None


def test_steer_requires_a_live_worker_and_the_capability(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws, capabilities=("steer",))
    _, result = dispatched(conn, hub, ws)
    trigger_id, _ = direct_trigger(conn, result["worker_id"])
    ok = asyncio.run(hub.steer(result["worker_id"], trigger_id, "Please change the approach."))
    assert ok is True
    assert ws.sent[-1]["t"] == "worker.steer"
    assert ws.sent[-1]["trigger_id"] == trigger_id
    row = conn.execute(
        "SELECT state, reason FROM triggers WHERE id = ?", (trigger_id,)
    ).fetchone()
    assert row["state"] == "delivering"


def test_overlapping_deliveries_on_one_socket_send_one_frame(rig):
    conn, hub = rig
    ws = SlowSteerWS()
    register(hub, ws)
    _, result = completed(conn, hub, ws)
    trigger_id, _ = direct_trigger(conn, result["worker_id"])

    async def deliver_twice():
        ws.sending = asyncio.Event()
        ws.release = asyncio.Event()
        first = asyncio.create_task(hub.deliver(trigger_id))
        await ws.sending.wait()
        cancelled = asyncio.create_task(hub.deliver(trigger_id))
        second = asyncio.create_task(hub.deliver(trigger_id))
        await asyncio.sleep(0)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        ws.release.set()
        return await asyncio.gather(first, second)

    first, second = asyncio.run(deliver_twice())
    steers = [item for item in ws.sent if item.get("t") == "worker.steer"]
    assert len(steers) == 1
    assert first.direct and second.direct
    assert not first.retryable and not second.retryable


def test_a_failed_send_remains_retryable(rig):
    conn, hub = rig
    ws = FlakySteerWS()
    register(hub, ws)
    ticket_id, result = completed(conn, hub, ws)
    trigger_id, text = direct_trigger(conn, result["worker_id"])

    failed = asyncio.run(hub.deliver(trigger_id))
    assert failed.retryable
    assert failed.direct is False
    row = conn.execute(
        "SELECT state, reason FROM triggers WHERE id = ?", (trigger_id,)
    ).fetchone()
    assert row["state"] == "delivering"
    assert row["reason"] != "steer_accepted"
    summary = conn.execute(
        "SELECT summary FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()["summary"]
    assert text not in summary  # not routed away as a ticket follow-up

    retried = asyncio.run(hub.deliver(trigger_id))
    assert retried.direct and not retried.retryable
    steers = [item for item in ws.sent if item.get("t") == "worker.steer"]
    assert len(steers) == 1


@pytest.mark.parametrize("sent_before_disconnect", [False, True])
def test_registration_recovers_delivery_without_a_durable_ack(rig, sent_before_disconnect):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    _, result = completed(conn, hub, ws)
    trigger_id, text = direct_trigger(conn, result["worker_id"])
    if sent_before_disconnect:
        assert asyncio.run(hub.deliver(trigger_id)).direct
    hub._sockets.pop("n1")
    hub._credentials.pop("n1", None)

    reconnected = FakeWS()
    register_workers(
        hub, reconnected, [{"worker_id": result["worker_id"], "busy": False}]
    )
    steers = [item for item in reconnected.sent if item.get("t") == "worker.steer"]
    assert [(item["trigger_id"], item["text"]) for item in steers] == [(trigger_id, text)]
    assert reconnected.sent[0]["t"] == "node.registered"

    hub._mark_steer_accepted(result["worker_id"], trigger_id)
    hub._sockets.pop("n1")
    hub._credentials.pop("n1", None)
    accepted = FakeWS()
    register_workers(hub, accepted, [{"worker_id": result["worker_id"], "busy": False}])
    assert [item for item in accepted.sent if item.get("t") == "worker.steer"] == []
    row = conn.execute(
        "SELECT state, reason FROM triggers WHERE id = ?", (trigger_id,)
    ).fetchone()
    assert (row["state"], row["reason"]) == ("delivering", "steer_accepted")

    conn.execute(
        "UPDATE triggers SET state = 'done', reason = 'applied' WHERE id = ?",
        (trigger_id,),
    )
    hub._sockets.pop("n1")
    hub._credentials.pop("n1", None)
    terminal = FakeWS()
    register_workers(hub, terminal, [{"worker_id": result["worker_id"], "busy": False}])
    assert [item for item in terminal.sent if item.get("t") == "worker.steer"] == []


def test_cancel_returns_the_ticket_to_staged(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    assert asyncio.run(hub.cancel_ticket(ticket_id)) is True
    ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    assert ticket["status"] == "staged"
    dispatch = conn.execute("SELECT state FROM dispatches WHERE id = ?", (result["dispatch_id"],)).fetchone()
    assert dispatch["state"] == "failed"


def test_reconcile_orphans_a_missing_worker(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    hub._reconcile_workers("n1", [])
    ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    dispatch = conn.execute("SELECT state FROM dispatches WHERE id = ?", (result["dispatch_id"],)).fetchone()
    worker = conn.execute("SELECT state FROM workers WHERE id = ?", (result["worker_id"],)).fetchone()
    assert (ticket["status"], dispatch["state"], worker["state"]) == (
        "staged",
        "failed",
        "released",
    )


def test_late_steer_does_not_rewrite_a_final_dispatch(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, result = dispatched(conn, hub, ws)
    now = time.time()
    conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, thread_id, text, state, ticket_id, worker_id,"
        "  created_at, updated_at)"
        " SELECT 'trg-late', 'community', 'late-1', thread_id, 'late', 'delivering', id, ?, ?, ?"
        " FROM tickets WHERE id = ?",
        (result["worker_id"], now, now, ticket_id),
    )
    # A done dispatch with a ticket still assigned is not a reviewable pairing.
    conn.execute("UPDATE dispatches SET state = 'done', head_sha = 'old' WHERE id = ?", (result["dispatch_id"],))
    apply_steer(hub, result["worker_id"], "trg-late", steer_result("new"))
    trigger = conn.execute("SELECT state, reason FROM triggers WHERE id = 'trg-late'").fetchone()
    dispatch = conn.execute("SELECT head_sha FROM dispatches WHERE id = ?", (result["dispatch_id"],)).fetchone()
    assert (trigger["state"], trigger["reason"], dispatch["head_sha"]) == (
        "routed",
        "steer_late",
        "old",
    )
    assert any(item["t"] == "steer.ack" for item in ws.sent)


def test_result_is_acked_to_the_node(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    _ticket_id, result = dispatched(conn, hub, ws)
    worker = conn.execute("SELECT * FROM workers WHERE id = ?", (result["worker_id"],)).fetchone()
    asyncio.run(
        hub._on_result(
            {
                "t": "result",
                "worker_id": result["worker_id"],
                "result": {"ok": False, "summary": "failed"},
            },
            worker,
        )
    )
    assert any(
        item.get("t") == "result.ack" and item.get("dispatch_id") == result["dispatch_id"]
        for item in ws.sent
    )


def test_second_active_connection_and_token_mismatch_are_rejected(rig):
    _conn, hub = rig
    first = FakeWS()
    assert register(hub, first, node_id="n1") == "n1"
    second = FakeWS()
    assert register(hub, second, node_id="n1") is None
    assert second.sent[-1]["reason"] == "node_already_connected"
    other = FakeWS()
    assert register(hub, other, node_id="n2") is None
    assert other.sent[-1]["reason"] == "token_node_mismatch"


def test_reconcile_replays_the_dispatch_to_an_idle_worker(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    _ticket_id, result = dispatched(conn, hub, ws)
    unknown, replay = hub._reconcile_workers(
        "n1",
        [
            {
                "worker_id": result["worker_id"],
                "busy": False,
                "session_id": "session-1",
            }
        ],
    )
    assert unknown == []
    assert replay == [(result["worker_id"], result["dispatch_id"])]
    asyncio.run(hub._send_dispatch(result["worker_id"], result["dispatch_id"], ws))
    assert any(
        item.get("t") == "dispatch" and item.get("dispatch_id") == result["dispatch_id"]
        for item in ws.sent
    )


def test_revoking_a_token_closes_the_live_connection(rig):
    _conn, hub = rig
    ws = FakeWS()
    assert register(hub, ws, node_id="n1") == "n1"
    for token in hub._node_tokens.list():
        hub._node_tokens.revoke(token.id)
    asyncio.run(hub._handle({"t": "node.heartbeat"}, "n1", ws))
    assert ws.sent[-1]["reason"] == "node_token_revoked"
    assert ws.closed is True


def retained_followup(conn, hub, ws):
    """A completed first result plus one real, still-delivering follow-up trigger."""
    ticket_id, first = completed(conn, hub, ws)
    return ticket_id, first, followup(conn, hub, first["worker_id"])


def dispatch_row(conn, dispatch_id):
    return conn.execute(
        "SELECT * FROM dispatches WHERE id = ?", (dispatch_id,)
    ).fetchone()


def test_a_retained_followup_updates_the_authoritative_result(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    pr = FakePR()
    hub._pr = pr
    ticket_id, first, trigger_id = retained_followup(conn, hub, ws)
    assert pr.calls == ["abc1234"]

    apply_steer(hub, first["worker_id"], trigger_id, steer_result())

    trigger = conn.execute("SELECT * FROM triggers WHERE id = ?", (trigger_id,)).fetchone()
    dispatch = dispatch_row(conn, first["dispatch_id"])
    worker = worker_row(conn, first["worker_id"])
    ticket = conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    assert (trigger["state"], trigger["worker_id"]) == ("done", first["worker_id"])
    assert (dispatch["state"], dispatch["head_sha"], dispatch["pushed"]) == (
        "done",
        "def5678",
        1,
    )
    assert json.loads(dispatch["result"])["head_sha"] == "def5678"
    assert (worker["state"], worker["branch"], worker["head_sha"]) == (
        "idle",
        "fix/sk-1",
        "def5678",
    )
    assert ticket["status"] == "review"
    assert verification_heads(conn, ticket_id) == ["abc1234", "def5678"]
    # The recorded PR is updated by the push; the follow-up makes no new external call.
    assert pr.calls == ["abc1234"]
    assert any(item.get("t") == "steer.ack" for item in ws.sent)


def test_a_followup_that_changed_nothing_keeps_the_delivery_marked_pushed(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    hub._pr = FakePR()
    _, first, trigger_id = retained_followup(conn, hub, ws)

    apply_steer(
        hub, first["worker_id"], trigger_id, {**steer_result("abc1234"), "pushed": False}
    )

    dispatch = dispatch_row(conn, first["dispatch_id"])
    assert dispatch["pushed"] == 1
    assert json.loads(dispatch["result"])["pushed"] is False


def test_a_baseline_report_is_stored_and_bad_reports_are_ignored(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    asyncio.run(
        hub._handle(
            {
                "t": "baseline",
                "repo_target": "app",
                "base_commit": "a" * 40,
                "verify": {
                    "state": "passed",
                    "command": "pytest -q tests/test_ui.py",
                    "exit_code": 0,
                    "log_tail": "ok",
                    "duration_ms": 1234,
                },
                "full": {
                    "state": "timeout",
                    "command": "pytest -q",
                    "exit_code": None,
                    "log_tail": "hung",
                    "duration_ms": 300_000,
                },
            },
            "n1",
            ws,
        )
    )
    row = conn.execute(
        "SELECT * FROM repo_baselines WHERE repo_target = 'app'"
    ).fetchone()
    assert (row["node_id"], row["verify_state"], row["full_state"]) == (
        "n1",
        "passed",
        "timeout",
    )
    assert row["base_commit"] == "a" * 40
    assert row["full_duration_ms"] == 300_000
    # A target the node does not serve is rejected.
    asyncio.run(
        hub._handle(
            {"t": "baseline", "repo_target": "other", "verify": {}, "full": {}},
            "n1",
            ws,
        )
    )
    assert conn.execute("SELECT COUNT(*) FROM repo_baselines").fetchone()[0] == 1
    # A bad commit or state is sanitized instead of stored as-is.
    asyncio.run(
        hub._handle(
            {
                "t": "baseline",
                "repo_target": "app",
                "base_commit": "--help",
                "verify": {"state": "weird"},
                "full": "not-an-object",
            },
            "n1",
            ws,
        )
    )
    row = conn.execute(
        "SELECT * FROM repo_baselines WHERE repo_target = 'app'"
    ).fetchone()
    assert (row["base_commit"], row["verify_state"], row["full_state"]) == (
        "",
        "error",
        "skipped",
    )


def test_a_node_with_the_baseline_capability_can_be_asked_to_probe(rig):
    _, hub = rig
    ws = FakeWS()
    register(hub, ws, capabilities=("steer", "baseline"))
    result = asyncio.run(hub.request_baseline_probe("app"))
    assert result == {"ok": True, "node_id": "n1", "repo_target": "app"}
    assert ws.sent[-1] == {"t": "baseline.probe", "repo_target": "app"}
    assert asyncio.run(hub.request_baseline_probe("missing"))["reason"] == "no_node"


def test_a_steer_records_whether_it_changed_the_candidate(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    hub._pr = FakePR()
    _, first, trigger_id = retained_followup(conn, hub, ws)
    apply_steer(
        hub,
        first["worker_id"],
        trigger_id,
        {**steer_result("mid1234"), "summary": "Added the shared component."},
    )
    row = conn.execute(
        "SELECT state, outcome, outcome_note FROM triggers WHERE id = ?", (trigger_id,)
    ).fetchone()
    assert (row["state"], row["outcome"], row["outcome_note"]) == (
        "done",
        "changed",
        "Added the shared component.",
    )

    second = followup(conn, hub, first["worker_id"], external_id="follow-2")
    apply_steer(
        hub,
        first["worker_id"],
        second,
        {**steer_result("mid1234"), "summary": "No change needed; already covered."},
    )
    row = conn.execute(
        "SELECT state, outcome, outcome_note FROM triggers WHERE id = ?", (second,)
    ).fetchone()
    assert (row["state"], row["outcome"]) == ("done", "unchanged")
    assert row["outcome_note"] == "No change needed; already covered."


def test_a_replayed_followup_changes_nothing_and_calls_no_pr(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    pr = FakePR()
    hub._pr = pr
    ticket_id, first, trigger_id = retained_followup(conn, hub, ws)
    apply_steer(hub, first["worker_id"], trigger_id, steer_result())
    before = conn.execute(
        "SELECT head_sha, result, pushed, push_error FROM dispatches WHERE id = ?",
        (first["dispatch_id"],),
    ).fetchone()

    apply_steer(hub, first["worker_id"], trigger_id, steer_result("deadbeef"))

    after = conn.execute(
        "SELECT head_sha, result, pushed, push_error FROM dispatches WHERE id = ?",
        (first["dispatch_id"],),
    ).fetchone()
    assert tuple(after) == tuple(before)
    assert verification_heads(conn, ticket_id) == ["abc1234", "def5678"]
    assert pr.calls == ["abc1234"]
    assert sum(item.get("t") == "steer.ack" for item in ws.sent) == 2


def _close_ticket(conn, hub, ticket_id, worker_id, trigger_id):
    conn.execute("UPDATE tickets SET status = 'done' WHERE id = ?", (ticket_id,))


def _return_ticket(conn, hub, ticket_id, worker_id, trigger_id):
    conn.execute("UPDATE tickets SET status = 'staged' WHERE id = ?", (ticket_id,))


def _release_worker(conn, hub, ticket_id, worker_id, trigger_id):
    asyncio.run(hub.release_worker(worker_id, "human"))


@pytest.mark.parametrize(
    "reject",
    [_close_ticket, _return_ticket, _release_worker],
    ids=["closed-ticket", "returned-ticket", "released-worker"],
)
def test_ineligible_followups_are_routed_late(rig, reject):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, first, trigger_id = retained_followup(conn, hub, ws)
    reject(conn, hub, ticket_id, first["worker_id"], trigger_id)

    apply_steer(hub, first["worker_id"], trigger_id, steer_result("bad9999"))

    trigger = conn.execute(
        "SELECT state, reason FROM triggers WHERE id = ?", (trigger_id,)
    ).fetchone()
    assert (trigger["state"], trigger["reason"]) == ("routed", "steer_late")
    assert dispatch_row(conn, first["dispatch_id"])["head_sha"] == "abc1234"
    assert worker_row(conn, first["worker_id"])["head_sha"] == "abc1234"
    assert verification_heads(conn, ticket_id) == ["abc1234"]


def test_a_foreign_delivery_is_left_unchanged(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, first, trigger_id = retained_followup(conn, hub, ws)
    conn.execute("UPDATE triggers SET worker_id = 'w-other' WHERE id = ?", (trigger_id,))
    before = conn.execute(
        "SELECT state, reason FROM triggers WHERE id = ?", (trigger_id,)
    ).fetchone()

    apply_steer(hub, first["worker_id"], trigger_id, steer_result("bad9999"))

    after = conn.execute(
        "SELECT state, reason, worker_id FROM triggers WHERE id = ?", (trigger_id,)
    ).fetchone()
    assert (after["state"], after["reason"]) == (before["state"], before["reason"])
    assert after["worker_id"] == "w-other"
    assert dispatch_row(conn, first["dispatch_id"])["head_sha"] == "abc1234"
    assert verification_heads(conn, ticket_id) == ["abc1234"]


@pytest.mark.parametrize(
    "result",
    [
        pytest.param({"ok": False, "summary": "agent failed"}, id="ok-false"),
        pytest.param({"ok": True, "branch": "fix/sk-1"}, id="no-head"),
        pytest.param({}, id="empty"),
    ],
)
def test_a_failed_followup_keeps_the_result_and_replays_cleanly(rig, result):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    pr = FakePR()
    hub._pr = pr
    ticket_id, first, trigger_id = retained_followup(conn, hub, ws)
    before = conn.execute(
        "SELECT head_sha, result, pushed, push_error FROM dispatches WHERE id = ?",
        (first["dispatch_id"],),
    ).fetchone()

    apply_steer(hub, first["worker_id"], trigger_id, result)
    apply_steer(hub, first["worker_id"], trigger_id, result)

    trigger = conn.execute(
        "SELECT state, reason FROM triggers WHERE id = ?", (trigger_id,)
    ).fetchone()
    after = conn.execute(
        "SELECT head_sha, result, pushed, push_error FROM dispatches WHERE id = ?",
        (first["dispatch_id"],),
    ).fetchone()
    assert (trigger["state"], trigger["reason"]) == ("routed", "steer_failed")
    assert conn.execute(
        "SELECT 1 FROM audit WHERE action = 'trigger.steer_failed'"
    ).fetchone()
    assert tuple(after) == tuple(before)
    assert worker_row(conn, first["worker_id"])["head_sha"] == "abc1234"
    assert verification_heads(conn, ticket_id) == ["abc1234"]
    assert pr.calls == ["abc1234"]
    assert sum(item.get("t") == "steer.ack" for item in ws.sent) == 2


def test_a_failed_verification_on_a_successful_followup_is_recorded(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    pr = FakePR()
    hub._pr = pr
    ticket_id, first, trigger_id = retained_followup(conn, hub, ws)

    apply_steer(
        hub, first["worker_id"], trigger_id, steer_result(verification="failed")
    )

    trigger = conn.execute("SELECT state FROM triggers WHERE id = ?", (trigger_id,)).fetchone()
    states = [
        row["state"]
        for row in conn.execute(
            "SELECT state FROM verifications WHERE ticket_id = ? ORDER BY rowid",
            (ticket_id,),
        )
    ]
    assert trigger["state"] == "done"
    assert dispatch_row(conn, first["dispatch_id"])["head_sha"] == "def5678"
    assert states == ["passed", "failed"]
    assert pr.calls == ["abc1234"]


def test_an_inflight_followup_updates_the_running_dispatch_and_opens_one_pr(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    pr = FakePR()
    hub._pr = pr
    ticket_id, result = dispatched(conn, hub, ws)
    trigger_id = followup(conn, hub, result["worker_id"])

    apply_steer(hub, result["worker_id"], trigger_id, steer_result("mid1234"))
    apply_steer(hub, result["worker_id"], trigger_id, steer_result("mid1234"))

    dispatch = dispatch_row(conn, result["dispatch_id"])
    trigger = conn.execute("SELECT state FROM triggers WHERE id = ?", (trigger_id,)).fetchone()
    assert (dispatch["state"], dispatch["head_sha"]) == ("dispatched", "mid1234")
    assert dispatch["pr_url"]
    assert trigger["state"] == "done"
    assert verification_heads(conn, ticket_id) == ["mid1234"]
    assert pr.calls == ["mid1234"]


@pytest.mark.parametrize(
    "kind, expected_state, expected_reason",
    [
        ("steer_accepted", "delivering", "steer_accepted"),
        ("worker.out_of_scope", "routed", "worker_out_of_scope"),
    ],
)
def test_steer_status_frames_touch_only_owned_deliveries(
    rig, kind, expected_state, expected_reason
):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    _ticket_id, first = dispatched(conn, hub, ws)
    trigger_id = followup(conn, hub, first["worker_id"])

    send_status_frame(hub, first["worker_id"], trigger_id, kind)

    after = conn.execute(
        "SELECT state, reason FROM triggers WHERE id = ?", (trigger_id,)
    ).fetchone()
    assert (after["state"], after["reason"]) == (expected_state, expected_reason)


@pytest.mark.parametrize("kind", ["steer_accepted", "worker.out_of_scope"])
@pytest.mark.parametrize("state", ["done", "routed"])
def test_steer_status_frames_never_revive_terminal_triggers(rig, kind, state):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    _ticket_id, first = dispatched(conn, hub, ws)
    trigger_id = followup(conn, hub, first["worker_id"])
    conn.execute(
        "UPDATE triggers SET state = ?, reason = 'kept' WHERE id = ?", (state, trigger_id)
    )

    send_status_frame(hub, first["worker_id"], trigger_id, kind)

    after = conn.execute(
        "SELECT state, reason FROM triggers WHERE id = ?", (trigger_id,)
    ).fetchone()
    assert (after["state"], after["reason"]) == (state, "kept")


@pytest.mark.parametrize("kind", ["steer_accepted", "worker.out_of_scope"])
def test_steer_status_frames_ignore_another_workers_delivery(rig, kind):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    _ticket_id, first = dispatched(conn, hub, ws)
    trigger_id = followup(conn, hub, first["worker_id"])
    before = conn.execute(
        "SELECT state, reason FROM triggers WHERE id = ?", (trigger_id,)
    ).fetchone()

    send_status_frame(hub, "w-other", trigger_id, kind)

    after = conn.execute(
        "SELECT state, reason, worker_id FROM triggers WHERE id = ?", (trigger_id,)
    ).fetchone()
    assert (after["state"], after["reason"]) == (before["state"], before["reason"])
    assert after["worker_id"] == first["worker_id"]


def test_reconcile_does_not_resurrect_a_released_worker(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    _ticket_id, result = dispatched(conn, hub, ws)
    asyncio.run(hub.release_worker(result["worker_id"], "human"))

    unknown, replay = hub._reconcile_workers(
        "n1",
        [{"worker_id": result["worker_id"], "busy": False, "session_id": "session-1"}],
    )

    assert unknown == [result["worker_id"]]
    assert replay == []
    worker = conn.execute(
        "SELECT state FROM workers WHERE id = ?", (result["worker_id"],)
    ).fetchone()
    assert worker["state"] == "released"


@pytest.mark.parametrize("kind", ["worker.create_failed", "nack"])
def test_a_stale_failure_cannot_restage_a_replacement_dispatch(rig, kind):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id = make_ticket(conn)
    stale = asyncio.run(hub.dispatch_ticket(ticket_id, "app"))
    assert stale["ok"], stale
    # X is cancelled before its worker is created; the ticket is dispatched again.
    assert asyncio.run(hub.cancel_ticket(ticket_id)) is True
    replacement = asyncio.run(hub.dispatch_ticket(ticket_id, "app"))
    assert replacement["ok"], replacement
    asyncio.run(
        hub._on_worker_created(
            {
                "t": "worker.created",
                "worker_id": replacement["worker_id"],
                "dispatch_id": replacement["dispatch_id"],
                "session_id": "session-2",
            },
            "n1",
            worker_row(conn, replacement["worker_id"]),
            ws,
        )
    )
    hub._on_ack(
        {"t": "ack", "worker_id": replacement["worker_id"]},
        worker_row(conn, replacement["worker_id"]),
    )

    asyncio.run(
        hub._handle(
            {
                "t": kind,
                "worker_id": stale["worker_id"],
                "dispatch_id": stale["dispatch_id"],
                "reason": "late failure",
            },
            "n1",
            ws,
        )
    )

    assert dispatch_row(conn, replacement["dispatch_id"])["state"] == "dispatched"
    assert dispatch_row(conn, stale["dispatch_id"])["state"] == "failed"
    assert worker_row(conn, stale["worker_id"])["state"] == "released"
    assert conn.execute(
        "SELECT status FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()["status"] == "running"

    # The replacement still lands in review and the ticket cannot be dispatched again.
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": replacement["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, replacement["worker_id"]),
        )
    )
    assert conn.execute(
        "SELECT status FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()["status"] == "review"
    assert asyncio.run(hub.dispatch_ticket(ticket_id, "app")) == {
        "ok": False,
        "reason": "not_staged",
        "status": "review",
    }


def test_a_late_steer_for_an_older_dispatch_cannot_revise_the_newest(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, older = completed(conn, hub, ws)

    # Old saved state: the ticket went back to work and a newer attempt finished while
    # the older retained worker kept its active write binding.
    conn.execute("UPDATE tickets SET status = 'staged' WHERE id = ?", (ticket_id,))
    newer = asyncio.run(hub.dispatch_ticket(ticket_id, "app"))
    assert newer["ok"], newer
    asyncio.run(
        hub._on_worker_created(
            {
                "t": "worker.created",
                "worker_id": newer["worker_id"],
                "dispatch_id": newer["dispatch_id"],
                "session_id": "session-2",
            },
            "n1",
            worker_row(conn, newer["worker_id"]),
            ws,
        )
    )
    newer_result = {
        **FIRST_RESULT,
        "head_sha": "bbb2222",
        "verification": {**FIRST_RESULT["verification"], "head_sha": "bbb2222"},
    }
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": newer["worker_id"], "result": newer_result},
            worker_row(conn, newer["worker_id"]),
        )
    )
    # The older attempt was touched last, but creation order is what owns the ticket.
    conn.execute(
        "UPDATE dispatches SET updated_at = ? WHERE id = ?",
        (time.time() + 60, older["dispatch_id"]),
    )
    now = time.time()
    conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, thread_id, text, state, ticket_id, worker_id,"
        "  created_at, updated_at)"
        " SELECT 'trg-old', 'community', 'old-1', thread_id, 'late', 'delivering', id, ?, ?, ?"
        " FROM tickets WHERE id = ?",
        (older["worker_id"], now - 120, now, ticket_id),
    )

    apply_steer(hub, older["worker_id"], "trg-old", steer_result("bad9999"))

    trigger = conn.execute(
        "SELECT state, reason FROM triggers WHERE id = 'trg-old'"
    ).fetchone()
    assert (trigger["state"], trigger["reason"]) == ("routed", "steer_late")
    assert dispatch_row(conn, older["dispatch_id"])["head_sha"] == "abc1234"
    assert dispatch_row(conn, newer["dispatch_id"])["head_sha"] == "bbb2222"
    assert (
        json.loads(dispatch_row(conn, newer["dispatch_id"])["result"])["head_sha"]
        == "bbb2222"
    )
    assert verification_heads(conn, ticket_id) == ["abc1234", "bbb2222"]
    assert conn.execute(
        "SELECT status FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()["status"] == "review"


def test_a_result_committed_before_a_crash_still_opens_the_pr(rig):
    """The receipt transaction succeeded; the process died before the forge call.

    Startup recovery must finish the external step exactly once.
    """
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    pr = FakePR()
    hub._pr = pr
    _, result = dispatched(conn, hub, ws)

    dispatch, moved = hub._commit_result(
        worker_row(conn, result["worker_id"]), FIRST_RESULT, result["dispatch_id"]
    )

    assert moved and dispatch is not None
    row = dispatch_row(conn, result["dispatch_id"])
    assert (row["state"], row["pushed"], row["pr_url"]) == ("done", 1, "")
    assert pr.calls == []

    assert asyncio.run(hub.recover_pending_prs()) == 1
    row = dispatch_row(conn, result["dispatch_id"])
    assert row["pr_url"] == "https://example.com/pull/1"
    assert pr.calls == ["abc1234"]

    assert asyncio.run(hub.recover_pending_prs()) == 0
    assert pr.calls == ["abc1234"]


def test_a_replayed_result_finishes_the_pr_step(rig):
    """The node replays its outbox after a restart; the already-done dispatch still
    needs the missing draft PR, and the replay must not create a second one."""
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    pr = FakePR()
    hub._pr = pr
    _, result = dispatched(conn, hub, ws)
    hub._commit_result(
        worker_row(conn, result["worker_id"]), FIRST_RESULT, result["dispatch_id"]
    )
    assert dispatch_row(conn, result["dispatch_id"])["pr_url"] == ""

    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, result["worker_id"]),
        )
    )

    assert dispatch_row(conn, result["dispatch_id"])["pr_url"] == "https://example.com/pull/1"
    assert pr.calls == ["abc1234"]
    assert any(item.get("t") == "result.ack" for item in ws.sent)


class FlakyPR:
    """A forge that fails the first N calls, so durable retry state can be observed."""

    def __init__(self, failures: int = 1):
        self.failures = failures
        self.calls = 0

    def open_for(self, ticket, result):
        self.calls += 1
        if self.calls <= self.failures:
            raise RuntimeError("forge unavailable")
        return SimpleNamespace(
            url=f"https://example.com/pull/{self.calls}", base="main"
        )


def test_a_failed_pr_call_is_recorded_and_backed_off_durably(rig):
    """PR retry state lives on the dispatch row: queryable, and survives a restart."""
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    pr = FlakyPR(failures=1)
    hub._pr = pr
    ticket_id, result = dispatched(conn, hub, ws)

    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, result["worker_id"]),
        )
    )

    row = dispatch_row(conn, result["dispatch_id"])
    assert (row["state"], row["pushed"], row["pr_url"]) == ("done", 1, "")
    assert "forge unavailable" in row["pr_error"]
    assert row["pr_retry_count"] == 1
    assert row["pr_next_attempt_at"] > time.time()
    assert pr.calls == 1

    # The failure is visible to an operator through the review receipt.
    detail = ui_api.ticket_detail(conn, ticket_id)
    assert "forge unavailable" in detail["receipt"]["pr_error"]
    errors = [
        json.loads(item["detail"])
        for item in conn.execute(
            "SELECT detail FROM audit WHERE action = 'pr_error' ORDER BY id"
        )
    ]
    assert errors[-1]["attempts"] == 1

    # Backoff is durable: this process does not retry early…
    assert asyncio.run(hub.recover_pending_prs()) == 0
    # …and neither does a restarted hub reading the same rows.
    restarted = ChannelHub(
        conn,
        NodeTokenStore(conn),
        {"app": "/srv/app"},
        retain_workers=True,
        pr_service=pr,
    )
    assert asyncio.run(restarted.recover_pending_prs()) == 0
    assert pr.calls == 1

    # Once the backoff window has passed, the retry converges and clears the state.
    conn.execute(
        "UPDATE dispatches SET pr_next_attempt_at = 0 WHERE id = ?",
        (result["dispatch_id"],),
    )
    assert asyncio.run(restarted.recover_pending_prs()) == 1
    row = dispatch_row(conn, result["dispatch_id"])
    assert row["pr_url"] == "https://example.com/pull/2"
    assert row["pr_error"] == ""
    assert row["pr_retry_count"] == 0
    assert row["pr_next_attempt_at"] == 0
    assert pr.calls == 2


def test_repeated_pr_failures_back_off_progressively(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    pr = FlakyPR(failures=3)
    hub._pr = pr
    _, result = dispatched(conn, hub, ws)

    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, result["worker_id"]),
        )
    )
    delays = []
    for _ in range(2):
        delays.append(dispatch_row(conn, result["dispatch_id"])["pr_next_attempt_at"])
        conn.execute(
            "UPDATE dispatches SET pr_next_attempt_at = 0 WHERE id = ?",
            (result["dispatch_id"],),
        )
        assert asyncio.run(hub.recover_pending_prs()) == 1

    row = dispatch_row(conn, result["dispatch_id"])
    assert row["pr_retry_count"] == 3
    assert pr.calls == 3
    # Each failure pushes the next attempt further out.
    assert delays[1] > delays[0]


class UnmappedPR:
    """A real PullRequestService with no mapping: open_for answers None, not an error."""

    def __init__(self):
        self.calls = 0

    def open_for(self, ticket, result):
        self.calls += 1
        # Implicitly None: no forge mapping matches the delivery's repo target.


def test_an_unmapped_repo_target_is_a_visible_backed_off_failure(rig):
    """open_for -> None used to leave the receipt saying "PR 正在创建" forever.

    The delivery is pushed but can never open a PR until SKEIN_GITHUB_REPOS covers
    its repo target; that state must be diagnosed on the row and on the receipt,
    audited, and held off so it cannot spin the recovery loop.
    """
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    pr = UnmappedPR()
    hub._pr = pr
    ticket_id, result = dispatched(conn, hub, ws)

    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, result["worker_id"]),
        )
    )

    row = dispatch_row(conn, result["dispatch_id"])
    assert (row["state"], row["pushed"], row["pr_url"]) == ("done", 1, "")
    assert "no forge mapping" in row["pr_error"]
    assert row["pr_retry_count"] == 1
    assert row["pr_next_attempt_at"] > time.time()
    assert pr.calls == 1

    detail = ui_api.ticket_detail(conn, ticket_id)
    assert "no forge mapping" in detail["receipt"]["pr_error"]

    # Backed off: the row is outside the recovery window, so it cannot starve the
    # LIMIT 50 scan while an operator fixes the configuration.
    assert asyncio.run(hub.recover_pending_prs()) == 0
    assert pr.calls == 1

    # Once due it is retried and the diagnosis is kept until the mapping appears.
    conn.execute(
        "UPDATE dispatches SET pr_next_attempt_at = 0 WHERE id = ?",
        (result["dispatch_id"],),
    )
    assert asyncio.run(hub.recover_pending_prs()) == 1
    row = dispatch_row(conn, result["dispatch_id"])
    assert row["pr_retry_count"] == 2
    assert "no forge mapping" in row["pr_error"]


def test_a_worker_is_released_to_the_node_when_retention_is_off(tmp_path):
    """Retention off must reach the node, not just the rows.

    A worker left in the node's state keeps its worktree, and that worktree keeps the
    ticket's fix branch checked out — a later resume on the same ticket (which reuses
    the branch name) then fails to create it.
    """
    conn = db.connect(tmp_path / "retain-off.db")
    db.migrate(conn)
    tokens = NodeTokenStore(conn)
    tokens.declare("n1", "node-token")
    hub = ChannelHub(conn, tokens, {"app": "/srv/app"}, retain_workers=False)
    ws = FakeWS()
    register(hub, ws)
    hub._pr = FakePR()
    ticket_id, result = dispatched(conn, hub, ws)
    try:
        asyncio.run(
            hub._on_result(
                {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
                worker_row(conn, result["worker_id"]),
            )
        )
        releases = [
            frame
            for frame in ws.sent
            if frame.get("t") == "worker.release" and frame.get("worker_id") == result["worker_id"]
        ]
        assert len(releases) == 1, ws.sent
        row = worker_row(conn, result["worker_id"])
        assert row["state"] == "released"
        # The result was still committed and the ticket is in review for a person.
        assert conn.execute(
            "SELECT status FROM tickets WHERE id = ?", (ticket_id,)
        ).fetchone()["status"] == "review"
        # A replayed result must not fail while releasing an already released worker.
        asyncio.run(
            hub._on_result(
                {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
                worker_row(conn, result["worker_id"]),
            )
        )
        assert [
            frame
            for frame in ws.sent
            if frame.get("t") == "worker.release" and frame.get("worker_id") == result["worker_id"]
        ]
    finally:
        conn.close()


def test_resume_releases_the_previous_writer_before_activating_the_next(rig):
    """v6 indexes allow one active writer per Thread/Ticket: a resume must swap it."""
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    hub._pr = FakePR()
    ticket_id, first = completed(conn, hub, ws)
    holder = conn.execute(
        "SELECT worker_id FROM thread_bindings WHERE work_id = ?"
        " AND state = 'active' AND mode = 'write' AND worker_id <> ''",
        (ticket_id,),
    ).fetchone()
    assert holder["worker_id"] == first["worker_id"]

    resumed = asyncio.run(hub.resume_ticket(ticket_id))
    assert resumed["ok"], resumed
    previous = conn.execute(
        "SELECT worker_id FROM thread_bindings WHERE work_id = ?"
        " AND state = 'active' AND mode = 'write'",
        (ticket_id,),
    ).fetchone()
    assert previous["worker_id"] == ""
    assert worker_row(conn, first["worker_id"])["state"] == "released"
    # The old node must be told to drop the retained worktree before the replacement
    # starts: same branch name, so a leftover checkout would block it.
    frames = [
        (index, message)
        for index, message in enumerate(ws.sent)
        if message.get("worker_id") == first["worker_id"]
        and message.get("t") == "worker.release"
    ]
    assert frames and frames[-1][1]["reason"] == "resume"
    create_at = next(
        index
        for index, message in enumerate(ws.sent)
        if message.get("t") == "worker.create"
        and message.get("worker_id") == resumed["worker_id"]
    )
    assert frames[-1][0] < create_at

    # The replacement's activation would raise sqlite3.IntegrityError without the swap.
    asyncio.run(
        hub._on_worker_created(
            {
                "t": "worker.created",
                "worker_id": resumed["worker_id"],
                "dispatch_id": resumed["dispatch_id"],
                "session_id": "session-2",
            },
            "n1",
            worker_row(conn, resumed["worker_id"]),
            ws,
        )
    )
    active = conn.execute(
        "SELECT worker_id FROM thread_bindings WHERE work_id = ?"
        " AND state = 'active' AND mode = 'write' AND worker_id <> ''",
        (ticket_id,),
    ).fetchall()
    assert [row["worker_id"] for row in active] == [resumed["worker_id"]]


def test_a_nacked_worker_releases_its_write_binding_for_the_replacement(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    hub._pr = FakePR()
    ticket_id, first = dispatched(conn, hub, ws)
    assert conn.execute(
        "SELECT worker_id FROM thread_bindings WHERE worker_id = ?"
        " AND state = 'active' AND mode = 'write'",
        (first["worker_id"],),
    ).fetchone() is not None

    hub._on_nack({"t": "nack", "reason": "capacity"}, worker_row(conn, first["worker_id"]))
    assert conn.execute(
        "SELECT worker_id FROM thread_bindings WHERE worker_id = ?"
        " AND state = 'active' AND mode = 'write'",
        (first["worker_id"],),
    ).fetchone() is None
    assert worker_row(conn, first["worker_id"])["state"] == "idle"

    replacement = asyncio.run(hub.dispatch_ticket(ticket_id, "app"))
    assert replacement["ok"], replacement
    asyncio.run(
        hub._on_worker_created(
            {
                "t": "worker.created",
                "worker_id": replacement["worker_id"],
                "dispatch_id": replacement["dispatch_id"],
                "session_id": "session-2",
            },
            "n1",
            worker_row(conn, replacement["worker_id"]),
            ws,
        )
    )
    active = conn.execute(
        "SELECT worker_id FROM thread_bindings WHERE work_id = ?"
        " AND state = 'active' AND mode = 'write' AND worker_id <> ''",
        (ticket_id,),
    ).fetchall()
    assert [row["worker_id"] for row in active] == [replacement["worker_id"]]


def test_a_worker_scoped_frame_without_a_worker_id_is_rejected(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)

    asyncio.run(hub._handle({"t": "result", "result": FIRST_RESULT}, "n1", ws))

    row = conn.execute(
        "SELECT detail FROM audit WHERE action = 'channel.reject' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert row is not None
    assert json.loads(row["detail"])["reason"] == "missing_worker_id"
    assert ws.closed is False


def test_opening_a_pr_binds_its_thread_and_queues_the_reply(rig):
    """The PR joins the discussion atomically: thread, link, binding and reply."""
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    pr = FakePR()
    hub._pr = pr
    notifier = Notifier(conn, lambda connector_id: None, github_reply=True)
    hub._notifier = notifier
    ticket_id, result = dispatched(conn, hub, ws)

    # The origin thread gets a GitHub identity link so pr.opened has somewhere to go.
    origin = conn.execute(
        "SELECT thread_id FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()["thread_id"]
    now = time.time()
    conn.execute(
        "INSERT INTO thread_links (id, thread_id, source, repo, kind, number, url,"
        " audience, created_at, updated_at)"
        " VALUES ('l-origin', ?, 'github', 'example-org/app', 'issue', 7,"
        " 'https://example.com/issues/7', 'public', ?, ?)",
        (origin, now, now),
    )
    conn.commit()

    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, result["worker_id"]),
        )
    )

    # The PR's own thread exists and is bound to the ticket as its active writer.
    pr_thread = conn.execute(
        "SELECT id FROM threads WHERE source = 'github' AND thread_key = ?",
        ("example-org/app#101",),
    ).fetchone()
    assert pr_thread is not None
    binding = store.active_binding(conn, str(pr_thread["id"]))
    assert str(binding["work_kind"]) == "ticket"
    assert str(binding["work_id"]) == ticket_id

    link = conn.execute(
        "SELECT * FROM thread_links WHERE thread_id = ?", (str(pr_thread["id"]),)
    ).fetchone()
    assert link["kind"] == "pull_request"
    assert link["repo"] == "example-org/app"
    assert link["number"] == 101
    assert link["url"] == "https://example.com/pull/1"

    replies = [
        json.loads(row["payload"])
        for row in conn.execute(
            "SELECT payload FROM outbox WHERE kind = 'thread.reply'"
        )
    ]
    events = sorted(payload["event"] for payload in replies)
    assert events == ["candidate.ready", "pr.opened"]
    payload = next(item for item in replies if item["event"] == "pr.opened")
    assert payload["target"]["number"] == 7  # replies go to the origin discussion
    assert "https://example.com/pull/1" in payload["text"]


def test_pr_binding_never_preempts_another_tickets_thread(rig):
    """A PR thread already owned by other work records the conflict and keeps it."""
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    pr = FakePR()
    hub._pr = pr
    _, result = dispatched(conn, hub, ws)

    # Another ticket already holds the write slot on the PR's thread.
    other_thread = store.ensure_thread(conn, "github", "example-org/app#101")
    origin_thread = store.ensure_thread(conn, "community", "other-thread")
    other_ticket = store.create_ticket(
        conn, title="Other", thread_id=origin_thread, source="community", external_id="e2"
    )
    store.bind_thread(conn, other_thread, "ticket", other_ticket)

    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": result["worker_id"], "result": FIRST_RESULT},
            worker_row(conn, result["worker_id"]),
        )
    )

    kept = store.active_binding(conn, other_thread)
    assert str(kept["work_id"]) == other_ticket
    conflict = conn.execute(
        "SELECT detail FROM audit WHERE action = 'binding.conflict' ORDER BY id DESC"
    ).fetchone()
    assert conflict is not None
    assert json.loads(conflict["detail"])["kept_work_id"] == other_ticket


def test_dispatch_payload_includes_observed_thread_events(rig):
    from skein import observations

    conn, hub = rig
    ws = FakeWS()
    register(hub, ws, capabilities=("steer", "verify"))
    observer_id = make_ticket(conn, external_id="obs-1")
    store.ensure_thread(conn, "community", "thread-src-1")
    observations.subscribe(conn, observer_id, thread_key="thread-src-1", actor="u1")
    triggers.ingest(
        conn,
        TriggerIn(
            source="community",
            external_id="src-event-1",
            thread_key="thread-src-1",
            text="observed update from another thread",
            mentioned=True,
        ),
    )
    result = asyncio.run(hub.dispatch_ticket(observer_id, "app"))
    assert result["ok"], result
    asyncio.run(
        hub._on_worker_created(
            {
                "t": "worker.created",
                "worker_id": result["worker_id"],
                "dispatch_id": result["dispatch_id"],
                "session_id": "session-obs",
            },
            "n1",
            conn.execute(
                "SELECT * FROM workers WHERE id = ?", (result["worker_id"],)
            ).fetchone(),
            ws,
        )
    )
    dispatch_frame = [frame for frame in ws.sent if frame.get("t") == "dispatch"][-1]
    observed = dispatch_frame["ticket"]["observations"]
    assert len(observed) == 1
    assert "observed update from another thread" in observed[0]["text"]
    assert observed[0]["thread_key"] == "thread-src-1"


def test_dispatch_payload_carries_company_memory_and_feedback(rig):
    from skein import memory

    conn, hub = rig
    ws = FakeWS()
    register(hub, ws, capabilities=("steer", "verify"))
    ticket_id = make_ticket(conn, external_id="company-1")
    memory.remember(conn, "Keep company changes small and verified.", tags=["preference"])
    result = asyncio.run(hub.dispatch_ticket(ticket_id, "app"))
    assert result["ok"], result
    asyncio.run(
        hub._on_worker_created(
            {
                "t": "worker.created",
                "worker_id": result["worker_id"],
                "dispatch_id": result["dispatch_id"],
                "session_id": "session-company",
            },
            "n1",
            conn.execute(
                "SELECT * FROM workers WHERE id = ?", (result["worker_id"],)
            ).fetchone(),
            ws,
        )
    )
    dispatch_frame = [frame for frame in ws.sent if frame.get("t") == "dispatch"][-1]
    company_context = dispatch_frame["ticket"]["company_context"]
    assert "[memory]" in company_context
    assert "Keep company changes small and verified." in company_context


def test_dispatch_requires_ticket_capabilities(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws, capabilities=("steer", "verify"))
    ticket_id = make_ticket(conn, external_id="cap-1")
    store.set_ticket_execution(
        conn, ticket_id, {"required_capabilities": ["sandbox"]}
    )
    refused = asyncio.run(hub.dispatch_ticket(ticket_id, "app"))
    assert refused["ok"] is False
    assert refused["reason"] == "no_capable_node"
    assert refused["required_capabilities"] == ["sandbox"]
    scheduler.upsert_node(
        conn, "n1", repo_targets=["app"], capabilities=["steer", "verify", "sandbox"]
    )
    accepted = asyncio.run(hub.dispatch_ticket(ticket_id, "app"))
    assert accepted["ok"] is True


def test_worker_report_is_recorded_and_visible_in_ticket_context(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, dispatched_info = dispatched(conn, hub, ws)
    worker = worker_row(conn, dispatched_info["worker_id"])
    hub._on_report(
        {
            "t": "worker.report",
            "ticket_id": ticket_id,
            "worker_id": worker["id"],
            "dispatch_id": dispatched_info["dispatch_id"],
            "report": {
                "kind": "proposal",
                "severity": "warning",
                "summary": "Frontend work is outside the ticket scope",
                "proposal": {"summary": "keep backend change and ask the client"},
                "needs_decision": True,
            },
        },
        worker,
    )
    rows = conn.execute(
        "SELECT action, state, ticket_id, dispatch_id, args FROM routing_decisions"
        " WHERE action = 'worker_report'"
    ).fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert row["state"] == "pending_human"
    assert row["ticket_id"] == ticket_id
    assert row["dispatch_id"] == dispatched_info["dispatch_id"]
    args = json.loads(row["args"])
    assert args["kind"] == "proposal" and args["needs_decision"] is True
    # Replaying the same report frame is idempotent.
    hub._on_report(
        {
            "t": "worker.report",
            "ticket_id": ticket_id,
            "worker_id": worker["id"],
            "dispatch_id": dispatched_info["dispatch_id"],
            "report": {
                "kind": "proposal",
                "severity": "warning",
                "summary": "Frontend work is outside the ticket scope",
                "proposal": {"summary": "keep backend change and ask the client"},
                "needs_decision": True,
            },
        },
        worker,
    )
    assert conn.execute(
        "SELECT COUNT(*) FROM routing_decisions WHERE action = 'worker_report'"
    ).fetchone()[0] == 1
    bundle = context.build_ticket_context(conn, ticket_id)
    reports = [item for item in bundle["slices"] if item["kind"] == "report"]
    assert len(reports) == 1
    assert "worker_report proposal/warning" in reports[0]["text"]
    assert "ask the client" in reports[0]["text"]


def test_worker_report_promotes_nested_needs_decision(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, dispatched_info = dispatched(conn, hub, ws)
    worker = worker_row(conn, dispatched_info["worker_id"])
    hub._on_report(
        {
            "t": "worker.report",
            "ticket_id": ticket_id,
            "worker_id": worker["id"],
            "dispatch_id": dispatched_info["dispatch_id"],
            "report": {
                "kind": "proposal",
                "severity": "warning",
                "summary": "Need a scope extension",
                "proposal": {"summary": "allow backend/app/ai/orchestrator.py", "needs_decision": True},
            },
        },
        worker,
    )
    row = conn.execute(
        "SELECT state, args FROM routing_decisions WHERE action = 'worker_report'"
    ).fetchone()
    assert row["state"] == "pending_human"
    args = json.loads(row["args"])
    assert args["needs_decision"] is True
    assert "needs_decision" not in args["proposal"]


def test_failed_node_verification_creates_upward_report(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    _ticket_id, info = dispatched(conn, hub, ws, external_id="event-verify-fail")
    failed = {
        **FIRST_RESULT,
        "verification": {
            "state": "failed",
            "command": "python -m pytest -q",
            "exit_code": 1,
            "log_tail": "AssertionError: boom",
            "head_sha": "abc1234",
        },
    }
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": info["worker_id"], "result": failed},
            worker_row(conn, info["worker_id"]),
        )
    )
    rows = conn.execute(
        "SELECT state, args FROM routing_decisions WHERE action = 'worker_report'"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["state"] == "pending_human"
    args = json.loads(rows[0]["args"])
    assert args["kind"] == "blocker"
    assert args["needs_decision"] is True
    assert "Node verification failed" in args["summary"]
    assert "AssertionError: boom" in args["summary"]


def test_out_of_scope_candidate_creates_upward_report(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, info = dispatched(conn, hub, ws, external_id="event-scope-bad")
    store.set_ticket_scope(conn, ticket_id, {"allow": ["backend/**"], "deny": ["frontend/**"]})
    result = {**FIRST_RESULT, "changed_files": ["frontend/App.vue"]}
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": info["worker_id"], "result": result},
            worker_row(conn, info["worker_id"]),
        )
    )
    rows = conn.execute(
        "SELECT state, args FROM routing_decisions WHERE action = 'worker_report'"
    ).fetchall()
    assert len(rows) == 1
    args = json.loads(rows[0]["args"])
    assert rows[0]["state"] == "pending_human"
    assert "exceed the ticket scope" in args["summary"]
    assert "frontend/App.vue" in args["summary"]


def test_candidate_file_overlap_creates_integration_concern_report(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    first_id, first_info = dispatched(conn, hub, ws, external_id="overlap-1")
    _second_id, second_info = dispatched(conn, hub, ws, external_id="overlap-2")
    shared_result = {**FIRST_RESULT, "changed_files": ["backend/app/shared.py", "backend/a.py"]}
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": first_info["worker_id"], "result": shared_result},
            worker_row(conn, first_info["worker_id"]),
        )
    )
    second_result = {**FIRST_RESULT, "changed_files": ["backend/app/shared.py", "backend/b.py"]}
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": second_info["worker_id"], "result": second_result},
            worker_row(conn, second_info["worker_id"]),
        )
    )
    rows = conn.execute(
        "SELECT state, args FROM routing_decisions WHERE action = 'worker_report'"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["state"] == "recorded"
    args = json.loads(rows[0]["args"])
    assert "overlap" in args["summary"]
    assert "backend/app/shared.py" in args["summary"]
    overlaps = args["proposal"]["overlaps"]
    assert overlaps[0]["ticket_id"] == first_id
    assert overlaps[0]["files"] == ["backend/app/shared.py"]


def test_worker_report_accepts_json_proposal_and_acceptance_gaps(rig):
    conn, hub = rig
    ws = FakeWS()
    register(hub, ws)
    ticket_id, dispatched_info = dispatched(conn, hub, ws, external_id="gap-report")
    worker = worker_row(conn, dispatched_info["worker_id"])
    hub._on_report(
        {
            "t": "worker.report",
            "ticket_id": ticket_id,
            "worker_id": worker["id"],
            "dispatch_id": dispatched_info["dispatch_id"],
            "report": {
                "kind": "handoff",
                "severity": "info",
                "summary": "Frontend criterion could not be completed",
                "proposal": json.dumps(
                    {"summary": "Do backend only", "scope": {"allow": ["backend/**"]}}
                ),
                "acceptance_gaps": ["frontend button — blocked by scope"],
            },
        },
        worker,
    )
    row = conn.execute(
        "SELECT id, state, args FROM routing_decisions WHERE action = 'worker_report'"
    ).fetchone()
    assert row["state"] == "pending_human"
    args = json.loads(row["args"])
    assert args["severity"] == "warning"
    assert args["proposal"]["scope"] == {"allow": ["backend/**"]}
    assert args["acceptance_gaps"] == ["frontend button — blocked by scope"]
    bundle = context.build_ticket_context(conn, ticket_id)
    report = next(item for item in bundle["slices"] if item["kind"] == "report")
    assert "acceptance gaps" in report["text"]
    assert "frontend button" in report["text"]
