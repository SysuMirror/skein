import json
import time

import pytest

from helpers import make_app, machine, signed_in

from skein import admission, context, db, observations, store, triggers


@pytest.fixture()
def conn(tmp_path):
    conn = db.connect(tmp_path / "obs.db")
    db.migrate(conn)
    yield conn
    conn.close()


def _ticket(conn, thread_key, title, external):
    thread_id = store.ensure_thread(conn, "forum", thread_key)
    ticket_id = store.create_ticket(
        conn,
        title=title,
        thread_id=thread_id,
        source="forum",
        external_id=external,
    )
    return ticket_id, thread_id


def _ingest_on(conn, thread_key, external, text, *, mentioned=True):
    return triggers.ingest(
        conn,
        triggers.TriggerIn(
            source="forum",
            external_id=external,
            thread_key=thread_key,
            text=text,
            mentioned=mentioned,
        ),
    )


def test_subscribe_observes_events_without_stealing_write_binding(conn):
    observer_id, observer_thread = _ticket(conn, "thread-b", "Observer ticket", "eb1")
    owner_id, owner_thread = _ticket(conn, "thread-a", "Owner ticket", "ea1")
    store.bind_thread(conn, owner_thread, "ticket", owner_id, actor="test")
    store.bind_thread(conn, observer_thread, "ticket", observer_id, actor="test")
    result = observations.subscribe(conn, observer_id, thread_key="thread-a", actor="u1")
    assert result["ok"] is True
    assert result["noop"] is False
    assert result["mode"] == "observe"
    subs = observations.list_subscriptions(conn, observer_id)
    assert [(item["thread_id"], item["mode"]) for item in subs] == [
        (owner_thread, "observe")
    ]
    # The observed thread's active write binding is untouched.
    assert store.active_binding(conn, owner_thread)["work_id"] == owner_id
    # Subscribing to one's own thread is a write no-op.
    own = observations.subscribe(conn, observer_id, thread_id=observer_thread)
    assert own["noop"] is True and own["mode"] == "write"
    # Idempotent observe subscription.
    again = observations.subscribe(conn, observer_id, thread_id=owner_thread)
    assert again["noop"] is False
    assert len(observations.list_subscriptions(conn, observer_id)) == 1

    trigger = _ingest_on(conn, "thread-a", "event-a1", "please check this token ghp_abcdefghijklmnopqrstuvwxyz0123456789")
    assert trigger.created is True
    rows = observations.list_observations(conn, observer_id)
    assert len(rows) == 1
    assert rows[0]["trigger_id"] == trigger.trigger_id
    assert rows[0]["thread_key"] == "thread-a"
    assert "ghp_abcdefghijklmnopqrstuvwxyz0123456789" not in json.dumps(rows)
    assert "[redacted]" in rows[0]["text"]
    # The owner is not an observer of its own event.
    assert observations.list_observations(conn, owner_id) == []

    bundle = context.build_ticket_context(conn, observer_id)
    observed = [item for item in bundle["slices"] if item["kind"] == "observation"]
    assert len(observed) == 1
    assert observed[0]["source"] == "thread_observations"
    assert observed[0]["refs"]["trigger_id"] == trigger.trigger_id

    # Ignored noise does not create observations.
    conn.execute(
        "INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)",
        (admission.POLICIES_KEY, json.dumps({"sources": {"forum": {"accept": False}}})),
    )
    noise = _ingest_on(conn, "thread-a", "event-a-noise", "hello there", mentioned=True)
    assert noise.state == "ignored"
    assert len(observations.list_observations(conn, observer_id)) == 1

    assert observations.unsubscribe(conn, observer_id, thread_id=owner_thread) is True
    assert observations.unsubscribe(conn, observer_id, thread_id=owner_thread) is False
    _ingest_on(conn, "thread-a", "event-a2", "another follow up")
    assert len(observations.list_observations(conn, observer_id)) == 1


def test_observation_validates_ticket_and_thread(conn):
    ticket_id, _ = _ticket(conn, "thread-x", "Ticket", "ex1")
    with pytest.raises(ValueError):
        observations.subscribe(conn, "missing", thread_key="thread-x")
    with pytest.raises(ValueError):
        observations.subscribe(conn, ticket_id, thread_id="missing")
    with pytest.raises(ValueError):
        observations.subscribe(conn, ticket_id)
    # Two sources with the same thread_key make a source-less lookup ambiguous.
    store.ensure_thread(conn, "github", "thread-x")
    with pytest.raises(ValueError, match="thread_ambiguous"):
        observations.subscribe(conn, ticket_id, thread_key="thread-x")
    assert observations.subscribe(
        conn, ticket_id, thread_key="thread-x", source="github"
    )["mode"] == "observe"


def test_observation_api_subscriptions_and_observations(tmp_path):
    rig = make_app(tmp_path)
    conn = rig.conn
    observer_id, _ = _ticket(conn, "thread-b", "Observer", "eb1")
    owner_id, owner_thread = _ticket(conn, "thread-a", "Owner", "ea1")
    denied = rig.client.post(
        f"/internal/tickets/{observer_id}/subscriptions",
        json={"thread_id": owner_thread},
        headers=signed_in("u2", "member"),
    )
    assert denied.status_code == 403
    created = rig.client.post(
        f"/internal/tickets/{observer_id}/subscriptions",
        json={"thread_id": owner_thread},
        headers=signed_in("u1", "admin"),
    )
    assert created.status_code == 200
    assert created.json()["subscription"]["mode"] == "observe"
    subs = rig.client.get(
        f"/internal/tickets/{observer_id}/subscriptions", headers=machine()
    )
    assert [item["thread_id"] for item in subs.json()["subscriptions"]] == [owner_thread]
    # A mention trigger on the observed thread through the internal API records it.
    posted = rig.client.post(
        "/internal/triggers",
        json={
            "source": "forum",
            "external_id": "api-a1",
            "thread_key": "thread-a",
            "text": "mentioned update on the observed thread",
            "mentioned": True,
        },
        headers=machine(),
    )
    assert posted.status_code == 200
    listed = rig.client.get(
        f"/internal/tickets/{observer_id}/observations", headers=machine()
    )
    assert listed.status_code == 200
    rows = listed.json()["observations"]
    assert len(rows) == 1 and "mentioned update" in rows[0]["text"]
    deleted = rig.client.delete(
        f"/internal/tickets/{observer_id}/subscriptions/{owner_thread}",
        headers=signed_in("u1", "admin"),
    )
    assert deleted.status_code == 200
    assert rig.client.delete(
        f"/internal/tickets/{observer_id}/subscriptions/{owner_thread}",
        headers=machine(),
    ).status_code == 404
    missing = rig.client.post(
        f"/internal/tickets/{observer_id}/subscriptions",
        json={"thread_id": "none"},
        headers=machine(),
    )
    assert missing.status_code == 404
