import json
import time

import pytest

from skein import db, scheduler, store, watchdog


@pytest.fixture()
def conn(tmp_path):
    conn = db.connect(tmp_path / "w.db")
    db.migrate(conn)
    scheduler.upsert_node(conn, "n1", repo_targets=["app"], max_workers=2)
    thread_id = store.ensure_thread(conn, "test", "t1")
    ticket_id = store.create_ticket(
        conn,
        title="A ticket",
        thread_id=thread_id,
        source="test",
        external_id="e1",
    )
    yield conn, ticket_id
    conn.close()


def add_dispatch(conn, ticket_id, state="dispatched", age_s=0):
    now = time.time() - age_s
    conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, detail, created_at, updated_at)"
        " VALUES ('d1', ?, 'n1', 'w1', 'app', ?, 'boom', ?, ?)",
        (ticket_id, state, now, now),
    )


def test_dispatch_timeout_is_reported(conn):
    conn, ticket_id = conn
    add_dispatch(conn, ticket_id, age_s=7200)
    kinds = [item["kind"] for item in watchdog.signals(conn)]
    assert "dispatch_timeout" in kinds


def test_failed_dispatch_is_reported(conn):
    conn, ticket_id = conn
    add_dispatch(conn, ticket_id, state="failed")
    signals = watchdog.signals(conn)
    assert any(item["kind"] == "dispatch_failed" for item in signals)


def test_offline_node_with_work_is_reported(conn):
    conn, ticket_id = conn
    add_dispatch(conn, ticket_id)
    scheduler.set_status(conn, "n1", "offline")
    kinds = [item["kind"] for item in watchdog.signals(conn)]
    assert "node_offline_with_work" in kinds


def test_a_dispatch_without_progress_is_reported_as_stalled(conn):
    conn, ticket_id = conn
    add_dispatch(conn, ticket_id, age_s=600)
    conn.execute(
        "UPDATE dispatches SET progress = ?, worker_id = 'w1' WHERE id = 'd1'",
        (json.dumps({"step": "tool", "message": "Opening modal.tsx"}),),
    )
    stalled = [item for item in watchdog.signals(conn) if item["kind"] == "dispatch_stalled"]
    assert len(stalled) == 1
    assert stalled[0]["ticket_id"] == ticket_id
    assert stalled[0]["age_s"] >= 599
    assert "Opening modal.tsx" in stalled[0]["detail"]
    # A timed-out dispatch is reported once as a timeout, not also as stalled.
    conn.execute("UPDATE dispatches SET updated_at = updated_at - 7200 WHERE id = 'd1'")
    kinds = [item["kind"] for item in watchdog.signals(conn)]
    assert "dispatch_timeout" in kinds
    assert "dispatch_stalled" not in kinds


def test_brief_lists_active_dispatch_progress_and_redacts(conn):
    conn, ticket_id = conn
    add_dispatch(conn, ticket_id, state="dispatched", age_s=120)
    conn.execute(
        "UPDATE dispatches SET progress = ?, detail = ? WHERE id = 'd1'",
        (
            json.dumps(
                {
                    "step": "tool",
                    "message": "calling gateway with Bearer abcdefghijklmnopqrstuvwx",
                }
            ),
            "token ghp_abcdefghijklmnopqrstuvwxyz0123456789 rejected",
        ),
    )
    brief = watchdog.brief(conn, limit=10)
    assert brief["generated_at"]
    assert len(brief["active_dispatches"]) == 1
    active = brief["active_dispatches"][0]
    assert active["dispatch_id"] == "d1"
    assert active["ticket_id"] == ticket_id
    assert active["ticket_code"].startswith("SK-")
    assert active["progress"]["step"] == "tool"
    assert "abcdefghijklmnopqrstuvwx" not in active["progress"]["message"]
    assert "ghp_abcdefghijklmnopqrstuvwxyz0123456789" not in active["detail"]
    assert brief["signals"] == []
    assert brief["open_findings"] == []
    assert brief["open_worker_reports"] == []


def test_finding_dedup_and_resolve(conn):
    conn, ticket_id = conn
    first, created = watchdog.create_finding(
        conn,
        summary="dispatch looks stuck at tool step",
        severity="warning",
        target_kind="dispatch",
        target_id="d1",
        ticket_id=ticket_id,
        dedup_key="stuck:d1",
        detail={"note": "secret ghp_abcdefghijklmnopqrstuvwxyz0123456789"},
    )
    assert created is True
    assert first["state"] == "open"
    assert "ghp_abcdefghijklmnopqrstuvwxyz0123456789" not in json.dumps(first)
    again, created_again = watchdog.create_finding(
        conn,
        summary="same finding",
        target_id="d1",
        dedup_key="stuck:d1",
    )
    assert created_again is False
    assert again["id"] == first["id"]
    assert len(watchdog.list_findings(conn, state="open")) == 1
    resolved = watchdog.resolve_finding(
        conn, first["id"], state="resolved", resolved_by="u1", note="worker moved on"
    )
    assert resolved is not None
    assert resolved["state"] == "resolved"
    assert resolved["detail"]["resolution_note"] == "worker moved on"
    assert watchdog.resolve_finding(conn, first["id"]) is None
    # Once the old finding is closed, the same dedup key may open a new one.
    fresh, created_fresh = watchdog.create_finding(
        conn, summary="stuck again", target_id="d1", dedup_key="stuck:d1"
    )
    assert created_fresh is True
    assert fresh["id"] != first["id"]


def test_finding_validates_severity_and_kind(conn):
    conn, _ = conn
    with pytest.raises(ValueError):
        watchdog.create_finding(conn, summary="x", severity="urgent")
    with pytest.raises(ValueError):
        watchdog.create_finding(conn, summary="x", target_kind="planet")
    with pytest.raises(ValueError):
        watchdog.create_finding(conn, summary="   ")


def test_brief_includes_redacted_open_worker_reports(conn):
    conn, ticket_id = conn
    token = "skein_ct_" + "c" * 40
    from skein import routing

    routing.record_worker_report(
        conn,
        ticket_id=ticket_id,
        worker_id="w1",
        dispatch_id="d1",
        report={
            "kind": "proposal",
            "severity": "warning",
            "summary": "scope needs approval " + token,
            "proposal": {"summary": "extend scope to " + token},
            "needs_decision": True,
        },
    )
    brief = watchdog.brief(conn, limit=10)
    assert len(brief["open_worker_reports"]) == 1
    report = brief["open_worker_reports"][0]
    assert report["ticket_code"].startswith("SK-")
    assert report["kind"] == "proposal"
    assert report["needs_decision"] is True
    assert token not in json.dumps(report)
