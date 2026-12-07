"""Recovery HTTP surface: off is 404, operate is signed-in, errors map to status codes."""

from __future__ import annotations

import time

from helpers import machine, make_app, signed_in

from skein.runbooks import create_runbook, enable_version, save_version

EXECUTE = {"name": "restart-api", "kind": "execute", "command": "systemctl restart api"}
ROLLBACK = {"name": "restore", "kind": "rollback", "command": "systemctl start api"}
ADMIN = signed_in("u1", "admin")
MEMBER = signed_in("u2", "member")


def _recovery_app(tmp_path, mode="observe", **extra):
    return make_app(
        tmp_path,
        recovery_mode=mode,
        recovery_adapter_command='python -c "print(1)"',
        recovery_adapter_kind="command",
        recovery_targets={"web": "web-1"},
        recovery_timeout=30.0,
        **extra,
    )


def _seed(conn, *, enable=True):
    now = time.time()
    conn.execute(
        "INSERT INTO services"
        " (id, name, owner, environment, deploy_ref, repo_target, health_check,"
        "  dependencies, created_at, updated_at)"
        " VALUES ('svc', 'api', '', '', '', '', '', '[]', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO incidents"
        " (id, service_id, environment, fingerprint, state, title, ticket_id,"
        "  opened_at, updated_at)"
        " VALUES ('inc', 'svc', 'prod', '', 'open', 'down', '', ?, ?)",
        (now, now),
    )
    runbook_id = create_runbook(conn, service_id="svc", environment="prod", title="restart")
    version = save_version(
        conn,
        runbook_id,
        preconditions=["described"],
        actions=[EXECUTE],
        rollback=[ROLLBACK],
    )
    if enable:
        assert enable_version(conn, runbook_id, version) == ""
    return runbook_id, version


def _body(runbook_id, version, **overrides):
    payload = {
        "runbook_id": runbook_id,
        "version": version,
        "action_kind": "execute",
        "action_name": "restart-api",
        "target": "web",
        "idempotency_key": "k1",
    }
    payload.update(overrides)
    return payload


def test_off_mode_does_not_register_recovery_routes(rigs):
    rig = rigs()
    assert rig.client.get("/internal/incidents/inc/recovery", headers=machine()).status_code == 404
    assert rig.client.post(
        "/internal/incidents/inc/recovery", headers=ADMIN, json={}
    ).status_code == 404
    assert rig.client.post("/internal/recovery/x/reconcile", headers=ADMIN).status_code == 404
    assert rig.client.post(
        "/internal/recovery/x/escalate", headers=ADMIN, json={"reason": "pause"}
    ).status_code == 404


def test_permissions_and_idempotent_post(tmp_path):
    rig = _recovery_app(tmp_path, mode="observe")
    runbook_id, version = _seed(rig.conn)
    path = "/internal/incidents/inc/recovery"
    assert rig.client.get(path, headers=machine()).status_code == 200
    assert rig.client.get(path, headers=MEMBER).status_code == 403
    assert rig.client.get(path, headers=MEMBER).json()["detail"] == "forbidden"
    listed = rig.client.get(path, headers=ADMIN)
    assert listed.status_code == 200
    assert listed.json()["actions"] == []

    body = _body(runbook_id, version)
    denied = rig.client.post(path, headers=machine(), json=body)
    assert denied.status_code == 403
    assert denied.json()["detail"] == "sign_in_required"
    member = rig.client.post(path, headers=MEMBER, json=body)
    assert member.status_code == 403
    assert member.json()["detail"] == "forbidden"

    created = rig.client.post(path, headers=ADMIN, json=body)
    assert created.status_code == 201
    action = created.json()["action"]
    assert created.json()["created"] is True
    assert action["state"] == "authorized"
    assert action["mode"] == "observe"
    replay = rig.client.post(path, headers=ADMIN, json=body)
    assert replay.status_code == 201
    assert replay.json()["created"] is False
    assert replay.json()["action"]["id"] == action["id"]
    again = rig.client.get(path, headers=ADMIN).json()
    assert again["actions"][0]["id"] == action["id"]
    assert again["actions"][0]["attempt_count"] == 0

    missing = rig.client.get("/internal/incidents/nope/recovery", headers=ADMIN)
    assert missing.status_code == 404
    assert missing.json()["reason"] == "incident_not_found"


def test_post_error_codes(tmp_path):
    rig = _recovery_app(tmp_path, mode="execute")
    runbook_id, version = _seed(rig.conn)
    path = "/internal/incidents/inc/recovery"
    missing = rig.client.post(
        "/internal/incidents/nope/recovery",
        headers=ADMIN,
        json=_body(runbook_id, version, idempotency_key="missing"),
    )
    assert missing.status_code == 404
    assert missing.json()["reason"] == "incident_not_found"

    bad_target = rig.client.post(
        path, headers=ADMIN, json=_body(runbook_id, version, target="db", idempotency_key="db")
    )
    assert bad_target.status_code == 422
    assert bad_target.json()["reason"] == "target_not_configured"

    bad_kind = rig.client.post(
        path,
        headers=ADMIN,
        json=_body(runbook_id, version, action_kind="reboot", idempotency_key="kind"),
    )
    assert bad_kind.status_code == 422
    assert bad_kind.json()["reason"] == "action_kind_invalid"

    bad_name = rig.client.post(
        path,
        headers=ADMIN,
        json=_body(runbook_id, version, action_name="nope", idempotency_key="name"),
    )
    assert bad_name.status_code == 422
    assert bad_name.json()["reason"] == "action_not_in_runbook"

    first = rig.client.post(path, headers=ADMIN, json=_body(runbook_id, version, idempotency_key="a"))
    assert first.status_code == 201
    assert first.json()["action"]["state"] == "authorized"
    busy = rig.client.post(path, headers=ADMIN, json=_body(runbook_id, version, idempotency_key="b"))
    assert busy.status_code == 409
    assert busy.json()["reason"] == "target_busy"

    draft = save_version(
        rig.conn, runbook_id, preconditions=[], actions=[EXECUTE], rollback=[ROLLBACK]
    )
    not_enabled = rig.client.post(
        path,
        headers=ADMIN,
        json=_body(runbook_id, draft, idempotency_key="draft"),
    )
    assert not_enabled.status_code == 422
    assert not_enabled.json()["reason"] == "runbook_version_not_enabled"


def test_reconcile_and_escalate(tmp_path):
    rig = _recovery_app(tmp_path, mode="execute")
    runbook_id, version = _seed(rig.conn)
    created = rig.client.post(
        "/internal/incidents/inc/recovery",
        headers=ADMIN,
        json=_body(runbook_id, version),
    )
    action_id = created.json()["action"]["id"]
    rig.conn.execute(
        "UPDATE recovery_actions SET state = 'unknown', attempts = 1 WHERE id = ?",
        (action_id,),
    )
    denied = rig.client.post(f"/internal/recovery/{action_id}/reconcile", headers=machine())
    assert denied.status_code == 403
    assert denied.json()["detail"] == "sign_in_required"

    reconciled = rig.client.post(f"/internal/recovery/{action_id}/reconcile", headers=ADMIN)
    assert reconciled.status_code == 200
    assert reconciled.json()["action"]["state"] == "authorized"
    again = rig.client.post(f"/internal/recovery/{action_id}/reconcile", headers=ADMIN)
    assert again.status_code == 409
    assert again.json()["reason"] == "not_unknown"
    missing = rig.client.post("/internal/recovery/missing/reconcile", headers=ADMIN)
    assert missing.status_code == 404

    escalated = rig.client.post(
        f"/internal/recovery/{action_id}/escalate",
        headers=ADMIN,
        json={"reason": "paused"},
    )
    assert escalated.status_code == 200
    assert escalated.json()["action"]["state"] == "escalated"
    incident = rig.conn.execute("SELECT state FROM incidents WHERE id = 'inc'").fetchone()
    assert incident["state"] == "escalated"
    assert rig.client.post(
        "/internal/recovery/missing/escalate", headers=ADMIN, json={"reason": "x"}
    ).status_code == 404
    assert rig.client.post(
        f"/internal/recovery/{action_id}/escalate", headers=MEMBER, json={"reason": "x"}
    ).status_code == 403


def test_startup_sweeps_executing_actions_and_starts_the_loop_only_when_on(tmp_path):
    off = make_app(tmp_path, name="off.db", recovery_mode="off")
    _seed(off.conn)
    off.conn.execute(
        "INSERT INTO recovery_actions"
        " (id, incident_id, runbook_id, runbook_version, action_kind, action_name,"
        "  target, mode, state, idempotency_key, actor, attempts, observation_state,"
        "  created_at, updated_at)"
        " VALUES ('act', 'inc', 'rb', 1, 'execute', 'restart-api', 'web', 'execute',"
        "  'executing', 'k', '', 1, '', 1, 1)"
    )
    with off.client:
        assert off.client.get("/health/live").status_code == 200
        assert len(off.client.app.state.recovery_tasks) == 4
    assert off.conn.execute("SELECT state FROM recovery_actions WHERE id = 'act'").fetchone()["state"] == (
        "unknown"
    )

    observing = _recovery_app(tmp_path, mode="observe", name="observe.db")
    with observing.client:
        assert observing.client.get("/health/live").status_code == 200
        assert len(observing.client.app.state.recovery_tasks) == 5
