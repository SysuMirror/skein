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


def test_active_write_binding_takes_the_direct_path(conn):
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
    # Direct-through resolves through the Thread's write binding and its live writer.
    conn.execute(
        "INSERT INTO thread_bindings"
        " (thread_id, work_kind, work_id, mode, state, created_at, worker_id)"
        " VALUES (?, 'ticket', ?, 'write', 'active', ?, 'w-1')",
        (thread_id, ticket_id, now),
    )
    result = ingest(conn, external_id="event-2", text="A follow-up.")
    assert result.direct is True
    assert result.state == "delivering"
    assert result.worker_id == "w-1"
    assert result.ticket_id == ticket_id
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1


def test_ingress_fields_round_trip(conn):
    result = ingest(
        conn,
        event_type="issue_comment.created",
        audience="public",
        source_url="https://example.com/org/repo/issues/1",
        channel_message_id="ic-1",
        verified_by="hmac",
    )
    row = conn.execute(
        "SELECT event_type, audience, source_url, channel_message_id, verified_by"
        " FROM triggers WHERE id = ?",
        (result.trigger_id,),
    ).fetchone()
    assert row["event_type"] == "issue_comment.created"
    assert row["audience"] == "public"
    assert row["source_url"] == "https://example.com/org/repo/issues/1"
    assert row["channel_message_id"] == "ic-1"
    assert row["verified_by"] == "hmac"


def test_work_columns_are_backfilled_only_for_a_ticket(conn):
    created = ingest(conn)
    row = conn.execute(
        "SELECT work_kind, work_id FROM triggers WHERE id = ?",
        (created.trigger_id,),
    ).fetchone()
    assert row["work_kind"] == "ticket"
    assert row["work_id"] == created.ticket_id

    kv_set(
        conn,
        admission.POLICIES_KEY,
        json.dumps({"default": {}, "sources": {"community": {"allowlist": False}}}),
    )
    ignored = ingest(conn, external_id="event-2", mentioned=False, text="A stranger.")
    assert ignored.state == "ignored"
    assert ignored.ticket_id == ""
    ignored_row = conn.execute(
        "SELECT work_kind, work_id FROM triggers WHERE id = ?",
        (ignored.trigger_id,),
    ).fetchone()
    assert ignored_row["work_kind"] == ""
    assert ignored_row["work_id"] == ""


def test_normalize_rejects_bad_ingress_fields():
    base = {"source": "community", "external_id": "event-1"}
    with pytest.raises(ValueError, match="event_type"):
        triggers.normalize(triggers.TriggerIn(**base, event_type="Comment!"))
    with pytest.raises(ValueError, match="audience must be public or private"):
        triggers.normalize(triggers.TriggerIn(**base, audience="friends"))
    with pytest.raises(ValueError, match="source_url must be an http"):
        triggers.normalize(triggers.TriggerIn(**base, source_url="ftp://example.com/x"))


def test_different_audience_conflicts_but_the_same_envelope_does_not(conn):
    first = ingest(conn, audience="public")
    with pytest.raises(triggers.TriggerConflict):
        ingest(conn, audience="private")
    again = ingest(conn, audience="public")
    assert again.created is False
    assert again.trigger_id == first.trigger_id


def test_default_ingress_fields_replay_is_unchanged(conn):
    first = ingest(conn)
    second = ingest(conn)
    assert second.created is False
    assert second.trigger_id == first.trigger_id
    row = conn.execute(
        "SELECT event_type, audience, source_url, channel_message_id, verified_by"
        " FROM triggers WHERE id = ?",
        (first.trigger_id,),
    ).fetchone()
    assert row["event_type"] == ""
    assert row["audience"] == ""
    assert row["source_url"] == ""
    assert row["channel_message_id"] == ""
    assert row["verified_by"] == ""


def test_new_ticket_records_its_origin_trigger(conn):
    first = ingest(conn)
    row = conn.execute(
        "SELECT origin_trigger_id FROM tickets WHERE id = ?", (first.ticket_id,)
    ).fetchone()
    assert row["origin_trigger_id"] == first.trigger_id


def test_closed_ticket_thread_opens_a_new_ticket(conn):
    first = ingest(conn)
    store.transition_ticket(conn, first.ticket_id, ("staged",), "done")
    before = conn.execute(
        "SELECT summary FROM tickets WHERE id = ?", (first.ticket_id,)
    ).fetchone()["summary"]

    second = ingest(conn, external_id="event-2", text="A new problem on the same thread.")

    assert second.created
    assert second.ticket_id and second.ticket_id != first.ticket_id
    after = conn.execute(
        "SELECT summary, origin_trigger_id FROM tickets WHERE id = ?", (first.ticket_id,)
    ).fetchone()
    assert after["summary"] == before
    new_ticket = conn.execute(
        "SELECT status, origin_trigger_id FROM tickets WHERE id = ?", (second.ticket_id,)
    ).fetchone()
    assert new_ticket["status"] == "staged"
    assert new_ticket["origin_trigger_id"] == second.trigger_id
    thread_id = conn.execute(
        "SELECT thread_id FROM tickets WHERE id = ?", (second.ticket_id,)
    ).fetchone()["thread_id"]
    bindings = {
        (row["work_id"], row["mode"], row["state"])
        for row in conn.execute(
            "SELECT work_id, mode, state FROM thread_bindings WHERE thread_id = ?",
            (thread_id,),
        ).fetchall()
    }
    assert (first.ticket_id, "observe", "active") in bindings
    assert (second.ticket_id, "write", "active") in bindings


def test_closed_ticket_thread_queues_for_semantic_intake(conn):
    first = ingest(conn)
    store.transition_ticket(conn, first.ticket_id, ("staged",), "done")

    queued = triggers.ingest(
        conn,
        triggers.TriggerIn(
            source="community",
            external_id="event-3",
            thread_key="thread-1",
            title="Fix the button",
            text="Another report on a finished thread.",
            mentioned=True,
        ),
        router_intake=True,
    )
    assert queued.state == "queued"
    assert queued.ticket_id == ""

    resolved = triggers.resolve_queued_trigger(
        conn, queued.trigger_id, action="ticket", title="New problem"
    )
    assert resolved["ok"] and resolved["ticket_id"] != first.ticket_id
    row = conn.execute(
        "SELECT origin_trigger_id FROM tickets WHERE id = ?", (resolved["ticket_id"],)
    ).fetchone()
    assert row["origin_trigger_id"] == queued.trigger_id
