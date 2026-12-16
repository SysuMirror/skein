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
