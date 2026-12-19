"""Unit tests for the central operator-hold registry (`skein.pending`)."""

from __future__ import annotations

import sqlite3

from skein import db, pending, routing, store


def _conn(tmp_path) -> sqlite3.Connection:
    conn = db.connect(tmp_path / "pending.db")
    db.migrate(conn)
    return conn


def _ticket(conn: sqlite3.Connection, suffix: str) -> str:
    thread_id = store.ensure_thread(conn, "community", f"thread-{suffix}")
    return store.create_ticket(
        conn,
        title=f"Ticket {suffix}",
        thread_id=thread_id,
        source="community",
        external_id=f"event-{suffix}",
    )


def _row(conn: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM routing_decisions WHERE replay_key = ?", (key,)
    ).fetchone()


def test_keys_are_stable_and_ordered(tmp_path):
    conn = _conn(tmp_path)
    try:
        assert pending.conflict_key(["b", "a"]) == "conflict:a:b"
        assert pending.stall_key(["b", "a"]) == "tick_stalled:a:b"
        assert pending.confirm_key("dispatch", "t-1") == "dispatch_confirm:t-1"
        assert pending.blocked_key("t-1") == "dispatch_blocked:t-1"
        assert pending.model_key("primary") == "model_unavailable:primary"
    finally:
        conn.close()


def test_dispatch_blocked_reopens_after_it_was_cleared(tmp_path):
    conn = _conn(tmp_path)
    try:
        ticket_id = _ticket(conn, "1")
        first = pending.record_dispatch_blocked(
            conn,
            ticket_id=ticket_id,
            ticket_code="SK-1",
            failures=3,
            last_error="gateway down",
        )
        assert first["decision"]["state"] == "pending_human"
        key = pending.blocked_key(ticket_id)
        assert routing.resolve_pending(conn, replay_key=key) is True
        assert _row(conn, key)["state"] == "done"

        second = pending.record_dispatch_blocked(
            conn,
            ticket_id=ticket_id,
            ticket_code="SK-1",
            failures=4,
            last_error="still down",
        )
        assert second["duplicate"] is True
        row = _row(conn, key)
        assert row["state"] == "pending_human"
        assert row["finished_at"] is None
        assert '"failures": 4' in row["args"]
    finally:
        conn.close()


def test_tick_stall_reopens_with_fresh_reason(tmp_path):
    conn = _conn(tmp_path)
    try:
        ticket_id = _ticket(conn, "2")
        staged = [{"id": ticket_id, "code": "SK-2"}]
        pending.record_tick_stall(
            conn, staged, "cannot decide", [{"tool": "inspect"}], mode="model"
        )
        key = pending.stall_key([ticket_id])
        assert routing.resolve_pending(conn, replay_key=key) is True
        pending.record_tick_stall(conn, staged, "still stuck", [], mode="model")
        row = _row(conn, key)
        assert row["state"] == "pending_human"
        assert "still stuck" in row["reason"]
        assert pending.resolve_stall_holds(conn, {ticket_id}) is None
        assert _row(conn, key)["state"] == "done"
    finally:
        conn.close()


def test_sweep_clears_holds_when_tickets_move_on(tmp_path):
    conn = _conn(tmp_path)
    try:
        first = _ticket(conn, "3")
        second = _ticket(conn, "4")
        pending.record_confirmation(
            conn,
            action="dispatch",
            ticket=store.ticket_ref(conn, first),
            session_id="primary",
            input_text="dispatch it",
        )
        pending.record_confirmation(
            conn,
            action="cancel",
            ticket=store.ticket_ref(conn, second),
            session_id="primary",
            input_text="cancel it",
        )
        pending.record_conflict(
            conn,
            [
                {"id": first, "code": "SK-3", "status": "staged"},
                {"id": second, "code": "SK-4", "status": "staged"},
            ],
            "contradictory requirements",
        )
        pending.record_tick_stall(
            conn,
            [
                {"id": first, "code": "SK-3"},
                {"id": second, "code": "SK-4"},
            ],
            "stuck",
            [],
        )
        assert pending.confirmation_pending(conn, "dispatch", first, "primary")
        assert pending.conflict_held_tickets(conn) == {first, second}

        store.transition_ticket(conn, first, ("staged",), "assigned")
        cleared = pending.sweep_stale_holds(conn)

        assert cleared == 2
        assert not pending.confirmation_pending(conn, "dispatch", first, "primary")
        assert pending.confirmation_pending(conn, "cancel", second, "primary")
        assert _row(conn, pending.conflict_key([first, second]))["state"] == "done"
        # second is still staged, so its tick_stalled hold remains open
        assert _row(conn, pending.stall_key([first, second]))["state"] == "pending_human"
    finally:
        conn.close()


def test_resolve_action_holds_clears_confirmation_failure_and_conflict(tmp_path):
    conn = _conn(tmp_path)
    try:
        first = _ticket(conn, "5")
        second = _ticket(conn, "6")
        pending.record_confirmation(
            conn,
            action="dispatch",
            ticket=store.ticket_ref(conn, first),
            session_id="primary",
            input_text="dispatch it",
        )
        pending.record_dispatch_blocked(
            conn, ticket_id=first, ticket_code="SK-5", failures=3
        )
        pending.record_conflict(
            conn,
            [
                {"id": first, "code": "SK-5", "status": "staged"},
                {"id": second, "code": "SK-6", "status": "staged"},
            ],
            "overlap",
        )

        changed = pending.resolve_action_holds(conn, first, "dispatch")

        assert changed == 3
        assert _row(conn, pending.confirm_key("dispatch", first))["state"] == "done"
        assert _row(conn, pending.blocked_key(first))["state"] == "done"
        assert _row(conn, pending.conflict_key([first, second]))["state"] == "done"
    finally:
        conn.close()
