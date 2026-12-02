import json
import time

import pytest

from skein import admission, db, store, triggers
from skein.store import kv_set


@pytest.fixture()
def conn(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    db.migrate(conn)
    yield conn
    conn.close()


def ingest(conn, **overrides):
    fields = {
        "source": "community",
        "external_id": "event-1",
        "thread_key": "thread-1",
        "title": "Fix the button",
        "text": "The button is off screen.",
        "mentioned": True,
    }
    fields.update(overrides)
    return triggers.ingest(conn, triggers.TriggerIn(**fields))


def test_mentioned_trigger_creates_a_ticket(conn):
    result = ingest(conn)
    assert result.created
    assert result.state == "routed"
    assert result.ticket_id
    row = conn.execute("SELECT * FROM tickets WHERE id = ?", (result.ticket_id,)).fetchone()
    assert row["status"] == "staged"
    assert row["source"] == "community"
    assert row["external_id"] == "event-1"


def test_same_external_id_is_idempotent(conn):
    first = ingest(conn)
    second = ingest(conn)
    assert first.trigger_id == second.trigger_id
    assert second.created is False
    assert second.ticket_id == first.ticket_id
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1


def test_same_key_with_different_content_conflicts(conn):
    ingest(conn)
    with pytest.raises(triggers.TriggerConflict):
        ingest(conn, text="A different body.")


def test_unmentioned_trigger_is_recorded_without_a_ticket(conn):
    result = ingest(conn, mentioned=False)
    assert result.state == "recorded"
    assert result.ticket_id == ""
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0


def test_reply_to_agent_processes_without_a_mention(conn):
    result = ingest(
        conn,
        external_id="event-2",
        text="A reply to the agent.",
        mentioned=False,
        payload={"replies_to_agent": True},
    )
    assert result.state == "routed"
    assert result.ticket_id


def test_allowlist_false_ignores_a_followup_but_not_a_mention(conn):
    kv_set(
        conn,
        admission.POLICIES_KEY,
        json.dumps({"default": {}, "sources": {"community": {"allowlist": False}}}),
    )
    blocked = ingest(
        conn,
        external_id="event-2",
        text="An unmentioned follow-up.",
        mentioned=False,
        payload={"replies_to_agent": True},
    )
    assert blocked.state == "ignored"
    assert blocked.reason == "not_allowlisted"
    assert blocked.ticket_id == ""
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0

    mentioned = ingest(conn, external_id="event-3", text="A mentioned message.")
    assert mentioned.state == "routed"
    assert mentioned.ticket_id


def test_followup_appends_to_the_active_ticket(conn):
    first = ingest(conn)
    second = ingest(conn, external_id="event-2", text="A second message.")
    assert second.created
    assert second.ticket_id == first.ticket_id
    row = conn.execute("SELECT summary FROM tickets WHERE id = ?", (first.ticket_id,)).fetchone()
    assert "[followup]" in row["summary"]
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1


def test_failed_direct_through_keeps_the_message_on_the_ticket(conn):
    first = ingest(conn)
    conn.execute("UPDATE triggers SET state = 'delivering' WHERE id = ?", (first.trigger_id,))
    assert triggers.fallback_followup(conn, first.trigger_id, "Please also cover logout.")
    trigger = conn.execute("SELECT state, reason FROM triggers WHERE id = ?", (first.trigger_id,)).fetchone()
    summary = conn.execute("SELECT summary FROM tickets WHERE id = ?", (first.ticket_id,)).fetchone()["summary"]
    assert (trigger["state"], trigger["reason"]) == ("routed", "steer_unavailable")
    assert "Please also cover logout." in summary
    assert triggers.fallback_followup(conn, first.trigger_id, "Please also cover logout.") is False
    assert conn.execute("SELECT summary FROM tickets WHERE id = ?", (first.ticket_id,)).fetchone()["summary"].count("Please also cover logout.") == 1


def test_active_subscription_takes_the_direct_path(conn):
    thread_id = store.ensure_thread(conn, "community", "thread-1")
    ticket_id = store.create_ticket(
        conn,
        title="Fix the button",
        thread_id=thread_id,
        source="community",
        external_id="event-1",
    )
    now = time.time()
    conn.execute(
        "INSERT INTO workers"
        " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen, created_at, updated_at)"
        " VALUES ('w-1', 'n1', 'app', ?, ?, 'idle', ?, ?, ?)",
        (ticket_id, thread_id, now, now, now),
    )
    conn.execute(
        "INSERT INTO subscriptions (thread_id, worker_id, ticket_id, mode, state, created_at)"
        " VALUES (?, 'w-1', ?, 'write', 'active', ?)",
        (thread_id, ticket_id, now),
    )
    result = ingest(conn, external_id="event-2", text="A follow-up.")
    assert result.direct is True
    assert result.state == "delivering"
    assert result.worker_id == "w-1"
    assert result.ticket_id == ticket_id
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1
