"""In-place thread replies: queue gating, marker-guarded delivery and the retry route.

``replies.compose`` (the public-safe text) has its own suite; these tests cover the
Notifier wiring — when a reply is queued at all, how it leaves the process (connector
callback or native GitHub comment), and what is visible when delivery is impossible.
"""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient
from helpers import NODE_TOKEN, TOKEN, default_authenticator, machine, make_app, signed_in

from skein import db, store
from skein.api import create_app
from skein.node_tokens import NodeTokenStore
from skein.notify import ForgeReplyChannel, Notifier, Target
from skein.replies import MARKER_PREFIX, delivery_marker

URL = "https://connector.example/callback"
SECRET = "whsec_test_secret"


class Poster:
    def __init__(self, outcomes=None):
        self.calls: list[tuple[str, dict, str]] = []
        self.outcomes = list(outcomes or [])

    def __call__(self, url: str, body: dict, secret: str) -> None:
        self.calls.append((url, body, secret))
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if isinstance(outcome, Exception):
            raise outcome


class FakeChannel:
    """A GitHub comment channel whose marker state and failures are scripted."""

    def __init__(self, error: Exception | None = None, land_despite_error: bool = False):
        self.markers: set[str] = set()
        self.posts: list[tuple[str, int, str]] = []
        self.error = error
        self.land_despite_error = land_despite_error

    def has_marker(self, repo: str, number: int, marker: str) -> bool:
        return marker in self.markers

    def post_comment(self, repo: str, number: int, body: str) -> None:
        self.posts.append((repo, number, body))
        if self.land_despite_error:
            marker = body.rsplit(MARKER_PREFIX, 1)[1].removesuffix(" -->")
            self.markers.add(f"{MARKER_PREFIX}{marker} -->")
        if self.error is not None:
            raise self.error


def resolver(**extra):
    table = {"con-1": Target(url=URL, secret=SECRET), **extra}
    return lambda connector_id: table.get(connector_id)


def fresh(tmp_path):
    conn = db.connect(tmp_path / "replies.db")
    db.migrate(conn)
    return conn


def link_thread(conn, n: int, *, source: str = "github", connector_id: str = "") -> tuple[str, str]:
    """A ticket on a thread that already has an identity link to reply to."""
    thread_id = store.ensure_thread(conn, source, f"thread-{n}")
    ticket_id = store.create_ticket(
        conn,
        title=f"Secret internal title {n}",
        thread_id=thread_id,
        source=source,
        external_id=f"event-{n}",
        connector_id=connector_id,
    )
    now = time.time()
    conn.execute(
        "INSERT INTO thread_links (id, thread_id, source, repo, kind, number, url,"
        " audience, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 'issue', ?, ?, 'public', ?, ?)",
        (f"link-{n}", thread_id, source, "acme-corp/app", 100 + n,
         f"https://example.com/acme-corp/app/issues/{100 + n}", now, now),
    )
    conn.commit()
    return thread_id, ticket_id


def reply_rows(conn):
    return [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM outbox WHERE kind = 'thread.reply' ORDER BY rowid"
        )
    ]


# --- queueing -----------------------------------------------------------------


def test_nothing_is_queued_without_a_target_or_the_github_flag(tmp_path):
    conn = fresh(tmp_path)

    off = Notifier(conn, resolver(), poster=Poster())
    _, connectorless = link_thread(conn, 1, connector_id="")
    assert off.queue_ticket_reply(connectorless, "ticket.received") is None

    on = Notifier(conn, resolver(), poster=Poster(), github_reply=True)
    assert on.queue_ticket_reply(connectorless, "ticket.received")

    # A non-github link never takes the native path, flag or not.
    _, community = link_thread(conn, 2, source="community", connector_id="")
    assert on.queue_ticket_reply(community, "ticket.received") is None

    # A thread with no link at all never queues.
    bare_thread = store.ensure_thread(conn, "community", "thread-bare")
    bare_ticket = store.create_ticket(
        conn, title="t", thread_id=bare_thread, source="community", external_id="e"
    )
    assert on.queue_ticket_reply(bare_ticket, "ticket.received") is None
    assert len(reply_rows(conn)) == 1


def test_connector_ticket_queues_without_the_github_flag(tmp_path):
    conn = fresh(tmp_path)
    _, ticket_id = link_thread(conn, 1, connector_id="con-1")
    notifier = Notifier(conn, resolver(), poster=Poster())

    assert notifier.queue_ticket_reply(ticket_id, "ticket.received")
    rows = reply_rows(conn)
    assert len(rows) == 1
    payload = json.loads(rows[0]["payload"])
    assert payload["event"] == "ticket.received"
    assert payload["target"]["connector_id"] == "con-1"
    assert payload["target"]["provider"] == ""
    assert payload["target"]["repo"] == "acme-corp/app"
    assert payload["target"]["number"] == 101
    # Public-safe text: the ticket code, never the internal title.
    assert "SK-" in payload["text"]
    assert "Secret internal title" not in payload["text"]
    assert (
        rows[0]["dedup_key"]
        == f"github:{payload['target']['thread_id']}:ticket.received"
    )


def test_requeue_of_the_same_event_is_ignored_and_suffixes_split(tmp_path):
    conn = fresh(tmp_path)
    _, ticket_id = link_thread(conn, 1, connector_id="con-1")
    notifier = Notifier(conn, resolver(), poster=Poster())

    assert notifier.queue_ticket_reply(ticket_id, "pr.opened", pr_url="https://x/1")
    assert notifier.queue_ticket_reply(ticket_id, "pr.opened", pr_url="https://x/1")
    assert len(reply_rows(conn)) == 1

    assert notifier.queue_ticket_reply(ticket_id, "candidate.ready", suffix="h1")
    assert notifier.queue_ticket_reply(ticket_id, "candidate.ready", suffix="h2")
    assert len(reply_rows(conn)) == 3
    keys = [row["dedup_key"] for row in reply_rows(conn)]
    assert any(key.endswith(":candidate.ready:h1") for key in keys)
    assert any(key.endswith(":candidate.ready:h2") for key in keys)


# --- connector delivery --------------------------------------------------------


def test_connector_reply_is_a_signed_thread_reply_event(tmp_path):
    conn = fresh(tmp_path)
    _, ticket_id = link_thread(conn, 1, connector_id="con-1")
    poster = Poster()
    notifier = Notifier(conn, resolver(), poster=poster)
    delivery_id = notifier.queue_ticket_reply(ticket_id, "candidate.ready", short_sha="abc12345")

    assert notifier.flush_due() == {"sent": 1, "retried": 0, "done": 0, "skipped": 0}
    url, body, secret = poster.calls[0]
    assert (url, secret) == (URL, SECRET)
    assert body["event"] == "thread.reply"
    assert body["connector_id"] == "con-1"
    reply = body["reply"]
    assert reply["delivery_id"] == delivery_id
    assert reply["event"] == "candidate.ready"
    assert reply["text"]
    assert reply["target"]["repo"] == "acme-corp/app"
    row = reply_rows(conn)[0]
    assert row["state"] == "done" and row["id"] == delivery_id


def test_connector_reply_without_a_callback_fails_visibly(tmp_path):
    conn = fresh(tmp_path)
    _, ticket_id = link_thread(conn, 1, connector_id="con-1")
    # Registered connector, empty callback URL.
    notifier = Notifier(
        conn, resolver(**{"con-1": Target(url="", secret="")}), poster=Poster()
    )
    notifier.queue_ticket_reply(ticket_id, "ticket.received")

    assert notifier.flush_due() == {"sent": 0, "retried": 0, "done": 0, "skipped": 1}
    row = reply_rows(conn)[0]
    assert row["state"] == "failed"
    assert row["last_error"] == "no_callback_target"


# --- native GitHub delivery -----------------------------------------------------


def test_marker_precheck_closes_a_delivered_reply_without_posting(tmp_path):
    conn = fresh(tmp_path)
    _, ticket_id = link_thread(conn, 1, connector_id="")
    channel = FakeChannel()
    notifier = Notifier(
        conn, resolver(), poster=Poster(), reply_channel=channel, github_reply=True
    )
    delivery_id = notifier.queue_ticket_reply(ticket_id, "review.approved")
    channel.markers.add(delivery_marker(delivery_id))  # the comment already landed

    assert notifier.flush_due() == {"sent": 0, "retried": 0, "done": 1, "skipped": 0}
    assert channel.posts == []
    assert reply_rows(conn)[0]["last_error"] == "already_delivered"


def test_github_comment_carries_the_delivery_marker(tmp_path):
    conn = fresh(tmp_path)
    _, ticket_id = link_thread(conn, 1, connector_id="")
    channel = FakeChannel()
    notifier = Notifier(
        conn, resolver(), poster=Poster(), reply_channel=channel, github_reply=True
    )
    delivery_id = notifier.queue_ticket_reply(ticket_id, "ticket.received")

    assert notifier.flush_due() == {"sent": 1, "retried": 0, "done": 0, "skipped": 0}
    repo, number, body = channel.posts[0]
    assert (repo, number) == ("acme-corp/app", 101)
    assert body.endswith(delivery_marker(delivery_id))
    assert reply_rows(conn)[0]["state"] == "done"


def test_unknown_send_result_is_recovered_by_the_marker(tmp_path):
    conn = fresh(tmp_path)
    _, ticket_id = link_thread(conn, 1, connector_id="")
    channel = FakeChannel(error=OSError("gateway 502"), land_despite_error=True)
    notifier = Notifier(
        conn, resolver(), poster=Poster(), reply_channel=channel, github_reply=True
    )
    delivery_id = notifier.queue_ticket_reply(ticket_id, "ticket.received")

    assert notifier.flush_due() == {"sent": 1, "retried": 0, "done": 0, "skipped": 0}
    row = reply_rows(conn)[0]
    assert row["state"] == "done"
    assert row["last_error"] == ""
    assert channel.has_marker("acme-corp/app", 101, delivery_marker(delivery_id))


def test_failed_send_retries_with_backoff_then_parks_as_failed(tmp_path):
    conn = fresh(tmp_path)
    _, ticket_id = link_thread(conn, 1, connector_id="")
    channel = FakeChannel(error=OSError("down"))
    notifier = Notifier(
        conn, resolver(), poster=Poster(), reply_channel=channel, github_reply=True
    )
    notifier.queue_ticket_reply(ticket_id, "ticket.received")

    now = time.time() + 1.0
    assert notifier.flush_due(now=now) == {"sent": 0, "retried": 1, "done": 0, "skipped": 0}
    row = reply_rows(conn)[0]
    assert row["state"] == "pending" and row["attempts"] == 1
    assert row["next_attempt_at"] == pytest.approx(now + 10.0)

    for attempt in range(2, 10):
        assert notifier.flush_due(now=row["next_attempt_at"]) == {
            "sent": 0, "retried": 1, "done": 0, "skipped": 0,
        }
        row = reply_rows(conn)[0]
        assert row["attempts"] == attempt
    assert notifier.flush_due(now=row["next_attempt_at"]) == {
        "sent": 0, "retried": 0, "done": 0, "skipped": 1,
    }
    row = reply_rows(conn)[0]
    assert row["state"] == "failed" and row["attempts"] == 10
    assert "OSError" in row["last_error"]


def test_github_reply_without_a_channel_fails_visibly(tmp_path):
    conn = fresh(tmp_path)
    _, ticket_id = link_thread(conn, 1, connector_id="")  # no connector: native path
    notifier = Notifier(conn, resolver(), poster=Poster(), github_reply=True)
    notifier.queue_ticket_reply(ticket_id, "ticket.received")

    assert notifier.flush_due() == {"sent": 0, "retried": 0, "done": 0, "skipped": 1}
    row = reply_rows(conn)[0]
    assert row["state"] == "failed"
    assert row["last_error"] == "reply_channel_unavailable"


# --- HTTP routes ----------------------------------------------------------------


def seed_failed_row(conn) -> str:
    now = time.time()
    row_id = db.new_id()
    conn.execute(
        "INSERT INTO outbox (id, kind, dedup_key, payload, state, attempts,"
        " next_attempt_at, last_error, created_at)"
        " VALUES (?, 'thread.reply', 'k', '{}', 'failed', 10, ?, 'boom', ?)",
        (row_id, now, now),
    )
    conn.commit()
    return row_id


def test_outbox_retry_route_rearms_a_failed_row(tmp_path):
    rig = make_app(tmp_path)
    row_id = seed_failed_row(rig.conn)

    response = rig.client.post(f"/internal/outbox/{row_id}/retry", headers=machine())
    assert response.status_code == 200
    assert response.json() == {"id": row_id, "state": "pending"}
    row = rig.conn.execute(
        "SELECT state, next_attempt_at FROM outbox WHERE id = ?", (row_id,)
    ).fetchone()
    assert row["state"] == "pending" and row["next_attempt_at"] == 0

    again = rig.client.post(f"/internal/outbox/{row_id}/retry", headers=machine())
    assert again.status_code == 409
    assert again.json()["detail"] == "row_is_not_failed"

    missing = rig.client.post("/internal/outbox/nope/retry", headers=machine())
    assert missing.status_code == 404
    assert missing.json()["detail"] == "no_such_outbox_row"


def test_outbox_retry_route_needs_connector_manage(tmp_path):
    rig = make_app(tmp_path)
    row_id = seed_failed_row(rig.conn)

    assert (
        rig.client.post(
            f"/internal/outbox/{row_id}/retry", headers=signed_in("u2", "member")
        ).status_code
        == 403
    )
    assert (
        rig.client.post(
            f"/internal/outbox/{row_id}/retry", headers=signed_in("u1", "admin")
        ).status_code
        == 200
    )


def make_rig(tmp_path, notifier_factory):
    """Like helpers.make_app, but the Notifier is bound to the app's connection."""
    conn = db.connect(tmp_path / "rig.db")
    db.migrate(conn)
    node_tokens = NodeTokenStore(conn)
    node_tokens.declare("n1", NODE_TOKEN)
    app = create_app(
        conn,
        str(tmp_path / "blobs"),
        TOKEN,
        node_tokens=node_tokens,
        authenticator=default_authenticator(),
        notifier=notifier_factory(conn),
    )
    return TestClient(app), conn


def test_internal_trigger_route_queues_ticket_received(tmp_path):
    client, conn = make_rig(
        tmp_path, lambda conn: Notifier(conn, resolver(), github_reply=True)
    )

    thread_id = store.ensure_thread(conn, "github", "acme-corp/app#9")
    now = time.time()
    conn.execute(
        "INSERT INTO thread_links (id, thread_id, source, repo, kind, number, url,"
        " audience, created_at, updated_at)"
        " VALUES ('l9', ?, 'github', 'acme-corp/app', 'issue', 9, 'https://x',"
        " 'public', ?, ?)",
        (thread_id, now, now),
    )
    conn.commit()

    response = client.post(
        "/internal/triggers",
        json={
            "source": "github",
            "external_id": "gh-1",
            "thread_key": "acme-corp/app#9",
            "title": "Bug",
            "text": "@skein-bot fix it",
            "mentioned": True,
            "actor": "alice",
        },
        headers=machine(),
    )
    assert response.status_code == 200
    rows = reply_rows(conn)
    assert len(rows) == 1
    payload = json.loads(rows[0]["payload"])
    assert payload["event"] == "ticket.received"
    assert payload["target"]["number"] == 9


def test_forge_reply_channel_posts_public_text_only(tmp_path):
    """End to end through the GitHub adapter: the posted comment carries the marker
    and none of the internal summary, log or ids."""
    conn = fresh(tmp_path)
    _, ticket_id = link_thread(conn, 1, connector_id="")
    ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    conn.execute(
        "UPDATE tickets SET summary = ? WHERE id = ?",
        ("internal summary with log tail: ERROR secret-stack", ticket_id),
    )
    conn.commit()

    posted: list[tuple[str, int, str]] = []

    class FakeGitHub:
        def list_comments(self, repo, number):
            return []

        def create_comment(self, repo, number, body):
            posted.append((repo, number, body))
            return {"id": 1}

    channel = ForgeReplyChannel(FakeGitHub())
    notifier = Notifier(
        conn, resolver(), poster=Poster(), reply_channel=channel, github_reply=True
    )
    delivery_id = notifier.queue_ticket_reply(
        ticket_id, "candidate.ready", short_sha="abc1234567", verification="passed"
    )

    assert notifier.flush_due() == {"sent": 1, "retried": 0, "done": 0, "skipped": 0}
    repo, number, body = posted[0]
    assert (repo, number) == ("acme-corp/app", 101)
    assert body.endswith(delivery_marker(delivery_id))
    assert "SK-" in body and "abc1234567" in body and "passed" in body
    for forbidden in (
        str(ticket["title"]),
        "internal summary",
        "secret-stack",
        "ERROR",
        ticket_id,
    ):
        assert forbidden not in body, forbidden
