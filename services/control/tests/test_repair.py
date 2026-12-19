"""Orphaned dispatches are requeued instead of silently occupying capacity."""

from __future__ import annotations

import sqlite3
import time

import pytest

from skein import db, repair, scheduler, store


def make_dispatch(tmp_path, *, state="dispatched", updated_at=None, node_status="offline"):
    conn = db.connect(tmp_path / "repair.db")
    db.migrate(conn)
    thread_id = store.ensure_thread(conn, "community", "thread-1")
    ticket_id = store.create_ticket(
        conn,
        title="Fix it",
        thread_id=thread_id,
        source="community",
        external_id="event-1",
    )
    store.transition_ticket(conn, ticket_id, ("staged",), "assigned")
    now = time.time()
    conn.execute(
        "INSERT INTO workers"
        " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen, created_at, updated_at)"
        " VALUES ('w-1', 'n1', 'app', ?, ?, 'busy', ?, ?, ?)",
        (ticket_id, thread_id, now, now, now),
    )
    conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, created_at, updated_at)"
        " VALUES ('d-1', ?, 'n1', 'w-1', 'app', ?, ?, ?)",
        (ticket_id, state, now, updated_at if updated_at is not None else now),
    )
    scheduler.upsert_node(conn, "n1", repo_targets=["app"], max_workers=2)
    conn.execute(
        "UPDATE nodes SET status = ?, last_seen = ? WHERE id = 'n1'",
        (node_status, now),
    )
    return conn, ticket_id


def test_offline_node_dispatch_is_requeued(tmp_path):
    conn, ticket_id = make_dispatch(tmp_path)
    changed = repair.converge(conn, now=time.time() + repair.NODE_GRACE_S + 1)
    assert len(changed) == 1 and changed[0]["reason"] == "node_offline"
    assert conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()[0] == "staged"
    assert conn.execute("SELECT state FROM dispatches WHERE id = 'd-1'").fetchone()[0] == "failed"
    assert conn.execute("SELECT state FROM workers WHERE id = 'w-1'").fetchone()[0] == "released"
    assert repair.converge(conn, now=time.time() + repair.NODE_GRACE_S + 2) == []
    conn.close()


def test_grace_keeps_a_transient_disconnect(tmp_path):
    conn, _ = make_dispatch(tmp_path)
    assert repair.converge(conn, now=time.time() + 5) == []
    conn.close()


def test_stale_dispatch_on_a_live_node_times_out(tmp_path):
    old = time.time() - repair.DISPATCH_MAX_AGE_S - 1
    conn, _ = make_dispatch(tmp_path, updated_at=old, node_status="online")
    changed = repair.converge(conn)
    assert len(changed) == 1 and changed[0]["reason"] == "dispatch_timeout"
    conn.close()


def test_orphan_recovery_keeps_the_current_candidate(tmp_path):
    conn, ticket_id = make_dispatch(tmp_path)
    store.transition_ticket(conn, ticket_id, ("assigned",), "review")
    candidate_id, _ = store.create_candidate(
        conn,
        ticket_id=ticket_id,
        dispatch_id="d-1",
        worker_id="w-1",
        repo_target="app",
        base_sha="base",
        head_sha="a" * 40,
        branch="fix/sk-1",
    )
    changed = repair.converge(conn, now=time.time() + repair.NODE_GRACE_S + 1)
    assert len(changed) == 1
    assert conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()[0] == "review"
    assert conn.execute(
        "SELECT state FROM candidates WHERE id = ?", (candidate_id,)
    ).fetchone()[0] == "ready"
    assert conn.execute("SELECT state FROM workers WHERE id = 'w-1'").fetchone()[0] == "released"
    conn.close()


def test_repair_is_atomic_when_a_later_update_fails(tmp_path):
    conn, ticket_id = make_dispatch(tmp_path)
    conn.execute(
        "CREATE TRIGGER block_worker_release BEFORE UPDATE OF state ON workers"
        " BEGIN SELECT RAISE(ABORT, 'blocked'); END"
    )
    with pytest.raises(sqlite3.IntegrityError):
        repair.converge(conn, now=time.time() + repair.NODE_GRACE_S + 1)
    assert conn.execute("SELECT state FROM dispatches WHERE id = 'd-1'").fetchone()[0] == "dispatched"
    assert conn.execute("SELECT status FROM tickets WHERE id = ?", (ticket_id,)).fetchone()[0] == "assigned"
    assert conn.execute("SELECT state FROM workers WHERE id = 'w-1'").fetchone()[0] == "busy"
    conn.close()
