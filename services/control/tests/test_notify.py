"""Durable connector callbacks: the outbox rows ticket_status queues and flush_due drains."""

from __future__ import annotations

import json
import time

import pytest

from skein import db, store
from skein.notify import Notifier, Target

URL = "https://connector.example/callback"
SECRET = "whsec_test_secret"
IDLE = {"sent": 0, "retried": 0, "done": 0, "skipped": 0}


class Poster:
    """Stands in for the HTTP send; each outcome is None (success) or an exception."""

    def __init__(self, outcomes=None):
        self.calls: list[tuple[str, dict, str]] = []
        self.outcomes = list(outcomes or [])

    def __call__(self, url: str, body: dict, secret: str) -> None:
        self.calls.append((url, body, secret))
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if isinstance(outcome, Exception):
            raise outcome


def fresh(tmp_path):
    conn = db.connect(tmp_path / "notify.db")
    db.migrate(conn)
    return conn


def seed_ticket(conn, n: int, *, connector_id: str = "con-1") -> str:
    thread_id = store.ensure_thread(conn, "community", f"thread-{n}")
    return store.create_ticket(
        conn,
        title=f"Fix the login button {n}",
        thread_id=thread_id,
        source="community",
        external_id=f"event-{n}",
        requester="user:1",
        connector_id=connector_id,
    )


def targets(**by_id):
    """A resolver backed by a mutable dict, so a test can revoke a target mid-flight."""
    table = {"con-1": Target(url=URL, secret=SECRET), **by_id}
    return table, lambda connector_id: table.get(connector_id)


def rows(conn):
    return [dict(row) for row in conn.execute("SELECT * FROM outbox ORDER BY rowid")]


def test_ticket_status_queues_exactly_one_row(tmp_path):
    conn = fresh(tmp_path)
    ticket_id = seed_ticket(conn, 1)
    notifier = Notifier(conn, targets()[1], poster=Poster())

    assert notifier.ticket_status(ticket_id, "working") == "working"
    assert conn.execute(
        "SELECT public_status FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()[0] == "working"

    queued = rows(conn)
    assert len(queued) == 1
    row = queued[0]
    assert row["kind"] == "ticket.status"
    assert row["dedup_key"] == f"{ticket_id}:working"
    assert row["state"] == "pending"
    assert row["attempts"] == 0
    assert row["last_error"] == ""

    payload = json.loads(row["payload"])
    assert payload["event"] == "ticket.status"
    assert payload["connector_id"] == "con-1"
    ticket = payload["ticket"]
    assert ticket["id"] == ticket_id
    assert ticket["status"] == "working"
    assert ticket["public_status"] == "working"
    assert ticket["title"] == "Fix the login button 1"
    assert ticket["source"] == "community"
    assert ticket["external_id"] == "event-1"
    assert ticket["requester"] == "user:1"
    assert "url" not in ticket
    assert SECRET not in row["payload"]

    # The same public status again changes nothing and queues nothing.
    assert notifier.ticket_status(ticket_id, "working") == "working"
    assert len(rows(conn)) == 1


def test_unknown_status_does_nothing(tmp_path):
    conn = fresh(tmp_path)
    ticket_id = seed_ticket(conn, 1)
    notifier = Notifier(conn, targets()[1], poster=Poster())
    assert notifier.ticket_status(ticket_id, "bogus") is None
    assert rows(conn) == []


def test_status_change_without_callback_target_skips_the_row(tmp_path):
    conn = fresh(tmp_path)
    orphan = seed_ticket(conn, 1, connector_id="")
    revoked = seed_ticket(conn, 2)
    empty_url = seed_ticket(conn, 3, connector_id="con-2")
    table, resolve = targets(**{"con-2": Target(url="", secret="")})
    del table["con-1"]  # the connector for the revoked ticket is gone before the change
    poster = Poster()
    notifier = Notifier(conn, resolve, poster=poster)

    assert notifier.ticket_status(orphan, "working") == "working"
    assert notifier.ticket_status(revoked, "working") == "working"
    assert notifier.ticket_status(empty_url, "working") == "working"
    assert notifier.ticket_status(revoked, "done") == "fixed"

    assert rows(conn) == []
    assert poster.calls == []
    statuses = conn.execute(
        "SELECT public_status FROM tickets WHERE id IN (?, ?, ?)"
        " ORDER BY rowid",
        (orphan, revoked, empty_url),
    ).fetchall()
    assert [str(row[0]) for row in statuses] == ["working", "fixed", "working"]


def test_flush_due_sends_and_marks_done(tmp_path):
    conn = fresh(tmp_path)
    ticket_id = seed_ticket(conn, 1)
    poster = Poster()
    notifier = Notifier(conn, targets()[1], poster=poster)
    notifier.ticket_status(ticket_id, "working")

    assert notifier.flush_due() == {"sent": 1, "retried": 0, "done": 0, "skipped": 0}
    assert len(poster.calls) == 1
    url, body, secret = poster.calls[0]
    assert url == URL
    assert secret == SECRET
    assert body["event"] == "ticket.status"
    assert body["ticket"]["id"] == ticket_id
    assert body["ticket"]["url"] == notifier.ticket_url(ticket_id)
    row = rows(conn)[0]
    assert row["state"] == "done"
    assert row["last_error"] == ""

    # Delivered rows are never sent twice.
    assert notifier.flush_due() == IDLE
    assert len(poster.calls) == 1


def test_failed_send_schedules_one_retry_then_succeeds(tmp_path):
    conn = fresh(tmp_path)
    ticket_id = seed_ticket(conn, 1)
    poster = Poster([OSError("x" * 500)])
    notifier = Notifier(conn, targets()[1], poster=poster)
    notifier.ticket_status(ticket_id, "working")

    due = time.time() + 1.0
    assert notifier.flush_due(now=due) == {"sent": 0, "retried": 1, "done": 0, "skipped": 0}
    row = rows(conn)[0]
    assert row["state"] == "pending"
    assert row["attempts"] == 1
    assert row["next_attempt_at"] == pytest.approx(due + 10.0)  # min(300, 5 * 2**1)
    assert len(row["last_error"]) == 300
    assert "OSError" in row["last_error"]

    # Not due yet: the early flush sends nothing.
    assert notifier.flush_due(now=due + 5.0) == IDLE
    assert len(poster.calls) == 1

    assert notifier.flush_due(now=row["next_attempt_at"]) == {
        "sent": 1,
        "retried": 0,
        "done": 0,
        "skipped": 0,
    }
    assert len(poster.calls) == 2
    assert rows(conn)[0]["state"] == "done"


def test_ten_failures_park_the_row_as_failed(tmp_path):
    conn = fresh(tmp_path)
    ticket_id = seed_ticket(conn, 1)
    poster = Poster([OSError("gateway down")] * 10)
    notifier = Notifier(conn, targets()[1], poster=poster)
    notifier.ticket_status(ticket_id, "working")

    now = time.time() + 1.0
    for attempt in range(1, 10):
        assert notifier.flush_due(now=now) == {
            "sent": 0,
            "retried": 1,
            "done": 0,
            "skipped": 0,
        }
        row = rows(conn)[0]
        assert row["attempts"] == attempt
        assert row["state"] == "pending"
        assert row["next_attempt_at"] - now == pytest.approx(min(300.0, 5.0 * 2**attempt))
        now = row["next_attempt_at"]

    assert notifier.flush_due(now=now) == {"sent": 0, "retried": 0, "done": 0, "skipped": 1}
    row = rows(conn)[0]
    assert row["state"] == "failed"
    assert row["attempts"] == 10
    assert row["last_error"] != ""

    # A parked row is never picked up again.
    assert notifier.flush_due(now=now + 10_000.0) == IDLE
    assert len(poster.calls) == 10


def test_new_notifier_recovers_pending_rows(tmp_path):
    conn = fresh(tmp_path)
    ticket_id = seed_ticket(conn, 1)
    first_poster = Poster()
    first = Notifier(conn, targets()[1], poster=first_poster)
    first.ticket_status(ticket_id, "working")
    assert rows(conn)[0]["state"] == "pending"
    assert first_poster.calls == []  # queueing never sends directly

    # A restarted process builds a fresh Notifier on the same database.
    second_poster = Poster()
    second = Notifier(conn, targets()[1], poster=second_poster)
    assert second.flush_due() == {"sent": 1, "retried": 0, "done": 0, "skipped": 0}
    assert len(second_poster.calls) == 1
    assert rows(conn)[0]["state"] == "done"


def test_missing_target_at_drain_time_marks_done_without_sending(tmp_path):
    conn = fresh(tmp_path)
    ticket_id = seed_ticket(conn, 1)
    table, resolve = targets()
    poster = Poster()
    notifier = Notifier(conn, resolve, poster=poster)
    notifier.ticket_status(ticket_id, "working")

    del table["con-1"]  # revoked (or unregistered) between the change and the drain
    assert notifier.flush_due() == {"sent": 0, "retried": 0, "done": 1, "skipped": 0}
    assert poster.calls == []
    row = rows(conn)[0]
    assert row["state"] == "done"
    assert row["last_error"] == "no_callback_target"


def test_candidate_change_is_a_separate_durable_event(tmp_path):
    conn = fresh(tmp_path)
    ticket_id = seed_ticket(conn, 1)
    notifier = Notifier(conn, targets()[1], poster=Poster())
    notifier.ticket_status(ticket_id, "working")

    assert notifier.ticket_candidate(ticket_id, "c-1", "b" * 40, "a" * 40) == "c-1"
    queued = rows(conn)
    assert len(queued) == 2
    row = next(item for item in queued if item["kind"] == "ticket.candidate")
    payload = json.loads(row["payload"])
    assert payload["event"] == "ticket.candidate"
    assert payload["ticket"]["public_status"] == "working"
    assert payload["candidate"] == {
        "id": "c-1",
        "head_sha": "b" * 40,
        "previous_head_sha": "a" * 40,
    }
    assert conn.execute(
        "SELECT public_status FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()[0] == "working"

    assert notifier.ticket_candidate(ticket_id, "c-1", "b" * 40, "a" * 40) == "c-1"
    assert len(rows(conn)) == 2


def test_candidate_change_without_callback_target_queues_nothing(tmp_path):
    conn = fresh(tmp_path)
    ticket_id = seed_ticket(conn, 1, connector_id="")
    notifier = Notifier(conn, targets()[1], poster=Poster())
    assert notifier.ticket_candidate(ticket_id, "c-1", "b" * 40, "a" * 40) is None
    assert rows(conn) == []
