import json
import time

from helpers import make_app, machine, signed_in

from skein import db, scheduler, store


def _seed(tmp_path):
    rig = make_app(tmp_path)
    conn = rig.conn
    scheduler.upsert_node(conn, "n1", repo_targets=["app"], max_workers=1)
    thread_id = store.ensure_thread(conn, "forum", "thread-1")
    ticket_id = store.create_ticket(
        conn,
        title="Fix the button",
        thread_id=thread_id,
        source="forum",
        external_id="event-1",
    )
    now = time.time()
    conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, detail, progress,"
        "  created_at, updated_at)"
        " VALUES ('d1', ?, 'n1', 'w1', 'app', 'dispatched', '', ?, ?, ?)",
        (ticket_id, json.dumps({"step": "tool", "message": "Running tests"}), now, now),
    )
    return rig, ticket_id


def test_watchdog_brief_is_readable_and_bounded(tmp_path):
    rig, ticket_id = _seed(tmp_path)
    response = rig.client.get("/internal/watchdog/brief?limit=10", headers=machine())
    assert response.status_code == 200
    body = response.json()
    assert body["active_dispatches"][0]["ticket_id"] == ticket_id
    assert body["active_dispatches"][0]["progress"]["message"] == "Running tests"
    assert rig.client.get(
        "/internal/watchdog/brief", headers=signed_in("u1", "member")
    ).status_code == 200


def test_watchdog_findings_report_dedup_and_resolve(tmp_path):
    rig, ticket_id = _seed(tmp_path)
    body = {
        "summary": "dispatch is stuck in the test step",
        "severity": "warning",
        "target_kind": "dispatch",
        "target_id": "d1",
        "ticket_id": ticket_id,
        "dispatch_id": "d1",
        "node_id": "n1",
        "signal_kind": "dispatch_stalled",
        "action": "note",
        "source": "model",
        "model": "test-model",
        "dedup_key": "stuck:d1",
        "detail": {"reason": "same step for 10 minutes"},
    }
    first = rig.client.post(
        "/internal/watchdog/findings", json=body, headers=machine()
    )
    assert first.status_code == 200
    assert first.json()["created"] is True
    finding_id = first.json()["finding"]["id"]
    second = rig.client.post(
        "/internal/watchdog/findings", json=body, headers=machine()
    )
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert second.json()["finding"]["id"] == finding_id
    listing = rig.client.get(
        "/internal/watchdog/findings?state=open", headers=machine()
    )
    assert [item["id"] for item in listing.json()["findings"]] == [finding_id]
    resolved = rig.client.post(
        f"/internal/watchdog/findings/{finding_id}/resolve",
        json={"state": "resolved", "note": "worker advanced"},
        headers=signed_in("u1", "admin"),
    )
    assert resolved.status_code == 200
    assert resolved.json()["finding"]["state"] == "resolved"
    assert rig.client.post(
        f"/internal/watchdog/findings/{finding_id}/resolve",
        json={"state": "resolved"},
        headers=machine(),
    ).status_code == 409
    audits = rig.audit("watchdog.finding")
    assert audits and audits[0]["detail"]["finding_id"] == finding_id


def test_watchdog_findings_require_ops_permission(tmp_path):
    rig, _ = _seed(tmp_path)
    body = {"summary": "something happened"}
    denied = rig.client.post(
        "/internal/watchdog/findings", json=body, headers=signed_in("u2", "member")
    )
    assert denied.status_code == 403
    invalid = rig.client.post(
        "/internal/watchdog/findings",
        json={"summary": "x", "severity": "urgent"},
        headers=machine(),
    )
    assert invalid.status_code == 422
