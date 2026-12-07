"""Recovery executor: modes, idempotency, attempts, observation, and the command adapter."""

from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

import pytest

from skein import db
from skein.config import Config
from skein.recovery import (
    CommandAdapter,
    advance,
    build_adapter,
    create_action,
    escalate,
    observation_tick,
    reconcile,
    restart_sweep,
    sweep_attempts,
)
from skein.runbooks import create_runbook, enable_version, save_version

EXECUTE = {"name": "restart-api", "kind": "execute", "command": "systemctl restart api"}
OBSERVE = {"name": "probe", "kind": "observe", "command": "curl /health"}
ROLLBACK = {"name": "restore", "kind": "rollback", "command": "systemctl start api"}
TARGETS = {"web": "web-1"}


class FakeAdapter:
    def __init__(self, results=None, observations=None):
        self.results = list(results or [])
        self.observations = list(observations or [])
        self.calls = []

    def run(self, target, action):
        self.calls.append(("run", target, action))
        if not self.results:
            return "succeeded", "ok"
        item = self.results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def observe(self, target, check):
        self.calls.append(("observe", target, check))
        if not self.observations:
            return "succeeded", "ok"
        return self.observations.pop(0)


def plugin_factory(cfg):
    return FakeAdapter()


@pytest.fixture()
def conn(tmp_path):
    connection = db.connect(tmp_path / "recovery.db")
    db.migrate(connection)
    yield connection
    connection.close()


def _service(conn, service_id="svc", name="api"):
    now = time.time()
    conn.execute(
        "INSERT INTO services"
        " (id, name, owner, environment, deploy_ref, repo_target, health_check,"
        "  dependencies, created_at, updated_at)"
        " VALUES (?, ?, '', '', '', '', '', '[]', ?, ?)",
        (service_id, name, now, now),
    )


def _incident(conn, incident_id="inc", service_id="svc", environment="prod"):
    now = time.time()
    conn.execute(
        "INSERT INTO incidents"
        " (id, service_id, environment, fingerprint, state, title, ticket_id,"
        "  opened_at, updated_at)"
        " VALUES (?, ?, ?, '', 'open', 'down', '', ?, ?)",
        (incident_id, service_id, environment, now, now),
    )


def _runbook(conn, *, actions=None, rollback=None, window=300, attempts=3, environment="prod"):
    _service(conn)
    _incident(conn, environment=environment)
    runbook_id = create_runbook(conn, service_id="svc", environment=environment, title="restart")
    version = save_version(
        conn,
        runbook_id,
        preconditions=["described"],
        actions=actions if actions is not None else [EXECUTE, OBSERVE],
        rollback=rollback if rollback is not None else [ROLLBACK],
        observe_window_s=window,
        max_attempts=attempts,
    )
    assert enable_version(conn, runbook_id, version) == ""
    return runbook_id, version


def _authorize(conn, runbook_id, version, *, key="k1", kind="execute", name="restart-api", mode="execute", target="web"):
    return create_action(
        conn,
        incident_id="inc",
        runbook_id=runbook_id,
        version=version,
        action_kind=kind,
        action_name=name,
        target=target,
        idempotency_key=key,
        actor="张三",
        mode=mode,
        targets=TARGETS,
    )


def _incident_state(conn, incident_id="inc"):
    return conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()


def _events(conn, incident_id="inc"):
    return [
        row["kind"]
        for row in conn.execute(
            "SELECT kind FROM incident_events WHERE incident_id = ? ORDER BY created_at, kind",
            (incident_id,),
        )
    ]


def _decisions(conn, action_id):
    return [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM authorization_decisions WHERE work_kind = 'recovery' AND work_id = ?"
            " ORDER BY version",
            (action_id,),
        )
    ]


def test_off_refuses_and_observe_never_executes(conn):
    runbook_id, version = _runbook(conn)
    refused = _authorize(conn, runbook_id, version, mode="off")
    assert refused == {"ok": False, "reason": "recovery_disabled"}
    assert conn.execute("SELECT COUNT(*) AS n FROM recovery_actions").fetchone()["n"] == 0

    created = _authorize(conn, runbook_id, version, mode="observe")
    assert created["ok"] is True
    assert created["created"] is True
    assert created["action"]["state"] == "authorized"
    action_id = created["action"]["id"]
    adapter = FakeAdapter(results=[("succeeded", "ran")])
    assert advance(conn, action_id, adapter, now=10)["reason"] == "mode_not_execute"
    swept = sweep_attempts(conn, adapter, now=10)
    assert swept == {"advanced": 0, "escalated": 0}
    assert adapter.calls == []
    assert conn.execute(
        "SELECT state FROM recovery_actions WHERE id = ?", (action_id,)
    ).fetchone()["state"] == "authorized"


def test_invalid_inputs_are_named_reasons(conn):
    runbook_id, version = _runbook(conn)
    assert _authorize(conn, runbook_id, version, mode="sometimes")["reason"] == "mode_invalid"
    assert _authorize(conn, runbook_id, version, kind="reboot")["reason"] == "action_kind_invalid"
    missing = create_action(
        conn,
        incident_id="nope",
        runbook_id=runbook_id,
        version=version,
        action_kind="execute",
        action_name="restart-api",
        target="web",
        idempotency_key="missing",
        actor="张三",
        mode="execute",
        targets=TARGETS,
    )
    assert missing["reason"] == "incident_not_found"
    assert _authorize(conn, runbook_id, version, key="draft", name="not-a-step")["reason"] == (
        "action_not_in_runbook"
    )
    assert _authorize(conn, runbook_id, version, key="other-target", target="db")["reason"] == (
        "target_not_configured"
    )
    save_version(
        conn,
        runbook_id,
        preconditions=[],
        actions=[EXECUTE],
        rollback=[ROLLBACK],
    )
    assert _authorize(conn, runbook_id, 2, key="draft-version")["reason"] == (
        "runbook_version_not_enabled"
    )


def test_idempotency_key_replays_and_one_unsettled_action_per_target(conn):
    runbook_id, version = _runbook(conn)
    first = _authorize(conn, runbook_id, version, key="same")
    replay = _authorize(conn, runbook_id, version, key="same")
    assert replay["created"] is False
    assert replay["action"]["id"] == first["action"]["id"]
    assert len(_decisions(conn, first["action"]["id"])) == 1

    busy = _authorize(conn, runbook_id, version, key="other")
    assert busy["reason"] == "target_busy"

    adapter = FakeAdapter(results=[("succeeded", "ok")])
    done = advance(conn, first["action"]["id"], adapter, now=50)
    assert done["action"]["state"] == "succeeded"
    again = _authorize(conn, runbook_id, version, key="after-settle")
    assert again["ok"] is True
    assert again["action"]["target"] == "web"


def test_failed_attempts_escalate_at_the_cap(conn):
    runbook_id, version = _runbook(conn, attempts=2)
    created = _authorize(conn, runbook_id, version)
    adapter = FakeAdapter(results=[("failed", "no"), ("failed", "still")])
    first = advance(conn, created["action"]["id"], adapter, now=10)
    assert first["action"]["state"] == "authorized"
    assert first["action"]["attempts"] == 1
    second = advance(conn, created["action"]["id"], adapter, now=20)
    assert second["action"]["state"] == "escalated"
    assert _incident_state(conn)["state"] == "escalated"
    assert "recovery.escalated" in _events(conn)
    assert [call[0] for call in adapter.calls] == ["run", "run"]


def test_unknown_must_be_reconciled_before_another_attempt(conn):
    runbook_id, version = _runbook(conn, attempts=2)
    created = _authorize(conn, runbook_id, version)
    action_id = created["action"]["id"]
    adapter = FakeAdapter(results=[("timeout", "hung"), ("succeeded", "ok")])
    unknown = advance(conn, action_id, adapter, now=10)
    assert unknown["action"]["state"] == "unknown"
    attempt = conn.execute(
        "SELECT state FROM recovery_attempts WHERE action_id = ?", (action_id,)
    ).fetchone()
    assert attempt["state"] == "timeout"
    blocked = advance(conn, action_id, adapter, now=11)
    assert blocked["reason"] == "must_reconcile"
    assert _authorize(conn, runbook_id, version, key="busy")["reason"] == "target_busy"

    settled = reconcile(conn, action_id, adapter, actor="张三", now=12)
    assert settled["ok"] is True
    assert settled["action"]["state"] == "authorized"
    attempt = conn.execute(
        "SELECT state, output FROM recovery_attempts WHERE action_id = ?", (action_id,)
    ).fetchone()
    assert attempt["state"] == "failed"
    assert attempt["output"].startswith("[timeout]")
    again = reconcile(conn, action_id, adapter, actor="张三", now=13)
    assert again["reason"] == "not_unknown"

    recovered = advance(conn, action_id, adapter, now=14)
    assert recovered["action"]["state"] == "succeeded"
    assert recovered["action"]["observation_state"] == "observing"


def test_reconcile_at_the_cap_escalates(conn):
    runbook_id, version = _runbook(conn, attempts=1)
    created = _authorize(conn, runbook_id, version)
    adapter = FakeAdapter(results=[("unknown", "boom")])
    advance(conn, created["action"]["id"], adapter, now=5)
    settled = reconcile(conn, created["action"]["id"], adapter, actor="张三", now=6)
    assert settled["action"]["state"] == "escalated"
    decision = _decisions(conn, created["action"]["id"])
    assert [row["kind"] for row in decision] == ["authorize", "reconcile", "escalate"]
    assert any(row["decision"] == "failed" and row["kind"] == "reconcile" for row in decision)


def test_rollback_success_reopens_the_incident(conn):
    runbook_id, version = _runbook(conn)
    conn.execute("UPDATE incidents SET state = 'recovering' WHERE id = 'inc'")
    created = _authorize(
        conn, runbook_id, version, key="roll", kind="rollback", name="restore"
    )
    done = advance(conn, created["action"]["id"], FakeAdapter(), now=30)
    assert done["action"]["state"] == "succeeded"
    assert done["action"]["observation_state"] == ""
    assert _incident_state(conn)["state"] == "open"
    assert _events(conn) == ["recovery.rolled_back"]


def test_observation_window_recovers_after_continuous_passes(conn):
    runbook_id, version = _runbook(conn, window=300)
    created = _authorize(conn, runbook_id, version)
    action_id = created["action"]["id"]
    advance(conn, action_id, FakeAdapter(), now=1000)
    passing = FakeAdapter(observations=[("succeeded", "up"), ("succeeded", "up")])
    mid = observation_tick(conn, passing, now=1100)
    assert mid == {"checked": 1, "recovered": 0, "reset": 0, "escalated": 0}
    done = observation_tick(conn, passing, now=1300)
    assert done == {"checked": 1, "recovered": 1, "reset": 0, "escalated": 0}
    row = conn.execute("SELECT * FROM recovery_actions WHERE id = ?", (action_id,)).fetchone()
    assert row["observation_state"] == "recovered"
    incident = _incident_state(conn)
    assert incident["state"] == "recovered"
    assert incident["recovered_at"] == 1300
    assert _events(conn) == ["recovery.execute", "recovery.recovered"]
    assert passing.calls[0] == ("observe", "web", "probe")


def test_observation_failure_inside_the_window_resets_the_clock(conn):
    runbook_id, version = _runbook(conn, window=300)
    created = _authorize(conn, runbook_id, version)
    advance(conn, created["action"]["id"], FakeAdapter(), now=1000)
    reset = observation_tick(conn, FakeAdapter(observations=[("failed", "down")]), now=1100)
    assert reset == {"checked": 1, "recovered": 0, "reset": 1, "escalated": 0}
    row = conn.execute(
        "SELECT observe_started_at, state, observation_state FROM recovery_actions WHERE id = ?",
        (created["action"]["id"],),
    ).fetchone()
    assert row["observe_started_at"] == 1100
    assert row["state"] == "succeeded"
    assert row["observation_state"] == "observing"
    assert _incident_state(conn)["state"] == "recovering"


def test_observation_failure_after_the_window_escalates(conn):
    runbook_id, version = _runbook(conn, window=300)
    created = _authorize(conn, runbook_id, version)
    advance(conn, created["action"]["id"], FakeAdapter(), now=2000)
    escalated = observation_tick(
        conn, FakeAdapter(observations=[("failed", "still")]), now=2300
    )
    assert escalated == {"checked": 1, "recovered": 0, "reset": 0, "escalated": 1}
    row = conn.execute(
        "SELECT state, observation_state FROM recovery_actions WHERE id = ?",
        (created["action"]["id"],),
    ).fetchone()
    assert row["state"] == "escalated"
    assert row["observation_state"] == "escalated"
    assert _incident_state(conn)["state"] == "escalated"
    assert "recovery.escalated" in _events(conn)


def test_observation_without_an_observe_action_counts_as_a_pass(conn):
    runbook_id, version = _runbook(conn, actions=[EXECUTE], window=100)
    created = _authorize(conn, runbook_id, version)
    advance(conn, created["action"]["id"], FakeAdapter(), now=500)
    adapter = FakeAdapter()
    result = observation_tick(conn, adapter, now=600)
    assert result["recovered"] == 1
    assert adapter.calls == []


def test_authorization_decisions_are_idempotent(conn):
    runbook_id, version = _runbook(conn, attempts=3)
    created = _authorize(conn, runbook_id, version)
    action_id = created["action"]["id"]
    _authorize(conn, runbook_id, version, key="k1")
    adapter = FakeAdapter(results=[("timeout", "")])
    advance(conn, action_id, adapter, now=1)
    reconcile(conn, action_id, adapter, actor="张三", now=2)
    escalate(conn, action_id, actor="张三", reason="paused", now=3)
    escalate(conn, action_id, actor="张三", reason="paused again", now=4)
    rows = _decisions(conn, action_id)
    assert [(row["kind"], row["decision"], row["id"]) for row in rows] == [
        ("authorize", "execute", f"{action_id}:authorize"),
        ("reconcile", "failed", f"{action_id}:reconcile"),
        ("escalate", "escalated", f"{action_id}:escalate"),
    ]
    assert all(row["scope"] == "recovery.operate" for row in rows)
    assert all(row["work_kind"] == "recovery" for row in rows)
    assert escalate(conn, "missing", actor="张三", reason="x", now=5)["reason"] == (
        "action_not_found"
    )
    assert reconcile(conn, "missing", adapter, actor="张三", now=5)["reason"] == "action_not_found"


def test_restart_sweep_marks_executing_unknown(conn):
    runbook_id, version = _runbook(conn)
    created = _authorize(conn, runbook_id, version)
    conn.execute(
        "UPDATE recovery_actions SET state = 'executing' WHERE id = ?",
        (created["action"]["id"],),
    )
    assert restart_sweep(conn, now=9) == 1
    state = conn.execute(
        "SELECT state FROM recovery_actions WHERE id = ?", (created["action"]["id"],)
    ).fetchone()["state"]
    assert state == "unknown"
    assert restart_sweep(conn, now=10) == 0


def test_sweep_attempts_runs_execute_mode_only(conn):
    runbook_id, version = _runbook(conn)
    _authorize(conn, runbook_id, version, key="exec")
    adapter = FakeAdapter(results=[("succeeded", "ok")])
    assert sweep_attempts(conn, adapter, now=40) == {"advanced": 1, "escalated": 0}
    assert adapter.calls == [("run", "web", "restart-api")]
    assert _incident_state(conn)["state"] == "recovering"
    assert _events(conn) == ["recovery.execute"]


def test_execute_success_enters_observation(conn):
    runbook_id, version = _runbook(conn)
    created = _authorize(conn, runbook_id, version)
    done = advance(conn, created["action"]["id"], FakeAdapter(), now=70)
    assert done["action"]["state"] == "succeeded"
    assert done["action"]["observation_state"] == "observing"
    assert done["action"]["observe_started_at"] == 70


def test_config_defaults_and_validation():
    cfg = Config.from_env({})
    assert cfg.recovery == "off"
    assert cfg.recovery_adapter == "command"
    assert cfg.recovery_command == ""
    assert cfg.recovery_targets == {}
    assert cfg.recovery_timeout == 300.0
    tuned = Config.from_env(
        {
            "SKEIN_RECOVERY": "observe",
            "SKEIN_RECOVERY_ADAPTER": "command",
            "SKEIN_RECOVERY_COMMAND": "echo {action}",
            "SKEIN_RECOVERY_TARGETS": '{"web": "web-1"}',
            "SKEIN_RECOVERY_TIMEOUT": "30",
        }
    )
    assert tuned.recovery == "observe"
    assert tuned.recovery_targets == {"web": "web-1"}
    assert tuned.recovery_timeout == 30.0
    with pytest.raises(ValueError, match="SKEIN_RECOVERY"):
        Config.from_env({"SKEIN_RECOVERY": "sometimes"})
    with pytest.raises(ValueError, match="SKEIN_RECOVERY_ADAPTER"):
        Config.from_env({"SKEIN_RECOVERY_ADAPTER": "  "})
    with pytest.raises(ValueError, match="SKEIN_RECOVERY_TIMEOUT"):
        Config.from_env({"SKEIN_RECOVERY_TIMEOUT": "0"})
    with pytest.raises(ValueError, match="SKEIN_RECOVERY_TIMEOUT"):
        Config.from_env({"SKEIN_RECOVERY_TIMEOUT": "3601"})
    with pytest.raises(ValueError, match="SKEIN_RECOVERY_TARGETS"):
        Config.from_env({"SKEIN_RECOVERY_TARGETS": '{"web": 1}'})


def test_build_adapter_command_and_module():
    with pytest.raises(ValueError, match="recovery adapter command is required"):
        build_adapter(
            SimpleNamespace(recovery_adapter="command", recovery_command="", recovery_timeout=5)
        )
    adapter = build_adapter(
        SimpleNamespace(
            recovery_adapter=f"module:{__name__}:plugin_factory",
            recovery_command="",
            recovery_timeout=5,
        )
    )
    assert adapter.run("web", "restart-api") == ("succeeded", "ok")
    with pytest.raises(ValueError, match="SKEIN_RECOVERY_ADAPTER"):
        build_adapter(SimpleNamespace(recovery_adapter="nope", recovery_command="x", recovery_timeout=5))


def _python(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


def test_command_adapter_scrubs_credentials_and_times_out(monkeypatch):
    monkeypatch.setenv("SKEIN_TOKEN", "secret-token")
    monkeypatch.setenv("SKEIN_LLM_KEY", "llm-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-secret")
    adapter = CommandAdapter(
        _python("import os; print('SKEIN_TOKEN' in os.environ)"),
        timeout=30,
    )
    state, output = adapter.run("web", "restart-api")
    assert state == "succeeded"
    assert output.strip() == "False"

    failed = CommandAdapter(_python("import sys; sys.exit(2)"), timeout=30)
    assert failed.run("web", "restart-api")[0] == "failed"

    echoed = CommandAdapter(_python("print('{action}|{target}')"), timeout=30)
    state, output = echoed.run("web", "restart-api")
    assert state == "succeeded"
    assert "restart-api|web" in output

    slow = CommandAdapter(_python("import time; time.sleep(30)"), timeout=0.8)
    assert slow.run("web", "restart-api")[0] == "timeout"
    assert "SKEIN_TOKEN" not in os.environ or os.environ["SKEIN_TOKEN"] == "secret-token"
