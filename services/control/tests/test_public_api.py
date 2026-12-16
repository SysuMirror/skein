import pytest
from channel_helpers import steer_frames, subscribed_worker
from fastapi.testclient import TestClient
from helpers import TOKEN

from skein import db, store
from skein.api import create_app
from skein.connectors import ConnectorStore


@pytest.fixture()
def rig(tmp_path):
    conn = db.connect(tmp_path / "api.db")
    db.migrate(conn)
    connectors = ConnectorStore(conn)
    issued = connectors.issue("inbox", purpose="test", source="community")
    app = create_app(
        conn,
        str(tmp_path / "blobs"),
        TOKEN,
        connectors=connectors,
    )
    yield TestClient(app), conn, issued.key
    conn.close()


def headers(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def trigger(**overrides):
    body = {
        "title": "Fix the login button",
        "description": "The button is off screen.",
        "source": "community",
        "external_id": "event-1",
        "mentioned": True,
        "requester": "user:1",
    }
    body.update(overrides)
    return body


def test_requires_a_connector_key(rig):
    client, _, _ = rig
    assert client.post("/api/v1/triggers", json=trigger()).status_code == 401


def test_create_trigger_creates_a_ticket(rig):
    client, conn, key = rig
    response = client.post("/api/v1/triggers", json=trigger(), headers=headers(key))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["created"] is True
    assert body["ticket"]["source"] == "community"
    assert body["ticket"]["status"] == "staged"
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1


def test_a_trigger_body_sent_as_text_is_not_dropped(rig):
    client, conn, key = rig
    body = trigger(external_id="event-text")
    del body["description"]
    body["text"] = "The witch must not poison a player she saved."

    response = client.post("/api/v1/triggers", json=body, headers=headers(key))

    assert response.status_code == 201, response.text
    ticket = conn.execute("SELECT summary FROM tickets").fetchone()
    assert ticket["summary"] == "The witch must not poison a player she saved."


def test_unknown_trigger_fields_are_rejected_with_422(rig):
    client, conn, key = rig
    body = trigger(external_id="event-unknown")
    body["summary"] = "a misspelled field"
    response = client.post("/api/v1/triggers", json=body, headers=headers(key))
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_request"
    assert conn.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0


def test_canonical_text_and_requester_fields_and_the_actor_alias(rig):
    client, conn, key = rig
    body = trigger(external_id="event-canonical")
    del body["description"]
    del body["requester"]
    body["text"] = "The seer sees who the wolves visited."
    body["actor"] = "user:9"
    response = client.post("/api/v1/triggers", json=body, headers=headers(key))
    assert response.status_code == 201, response.text
    ticket = conn.execute("SELECT summary, requester FROM tickets").fetchone()
    assert ticket["summary"] == "The seer sees who the wolves visited."
    assert ticket["requester"] == "user:9"


def test_body_limit_rejects_an_oversized_trigger_before_parsing(rig):
    client, _, key = rig
    response = client.post(
        "/api/v1/triggers",
        json=trigger(description="x" * (300 * 1024)),
        headers=headers(key),
    )
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "payload_too_large"


def test_wildcard_connector_reads_tickets_across_sources(rig):
    client, conn, _ = rig
    wildcard = ConnectorStore(conn).issue("all-sources", source="*")
    created = client.post(
        "/api/v1/triggers", json=trigger(), headers=headers(wildcard.key)
    ).json()
    ticket_id = created["ticket"]["id"]

    listed = client.get("/api/v1/tickets", headers=headers(wildcard.key)).json()["tickets"]
    assert [item["id"] for item in listed] == [ticket_id]
    one = client.get(f"/api/v1/tickets/{ticket_id}", headers=headers(wildcard.key))
    assert one.status_code == 200
    assert one.json()["ticket"]["id"] == ticket_id


def test_duplicate_trigger_is_idempotent(rig):
    client, _, key = rig
    first = client.post("/api/v1/triggers", json=trigger(), headers=headers(key))
    second = client.post("/api/v1/triggers", json=trigger(), headers=headers(key))
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert second.json()["ticket"]["id"] == first.json()["ticket"]["id"]


def test_duplicate_followup_after_acceptance_is_not_sent_again(rig):
    client, conn, key = rig
    ws = subscribed_worker(client, conn)
    body = trigger(
        external_id="follow-1",
        thread_key="thread-1",
        description="Please also cover logout.",
    )
    first = client.post("/api/v1/triggers", json=body, headers=headers(key))
    assert first.status_code == 201, first.text
    created = first.json()
    assert created["direct"] is True
    assert len(steer_frames(ws)) == 1

    client.app.state.hub._mark_steer_accepted(steer_frames(ws)[0]["worker_id"], created["trigger"]["id"])
    second = client.post("/api/v1/triggers", json=body, headers=headers(key))
    assert second.status_code == 200, second.text
    duplicate = second.json()
    assert duplicate["created"] is False
    assert duplicate["direct"] is True
    assert duplicate["trigger"]["state"] == "delivering"
    assert duplicate["trigger"]["reason"] == "steer_accepted"
    assert len(steer_frames(ws)) == 1


def test_different_content_for_the_same_key_conflicts(rig):
    client, _, key = rig
    client.post("/api/v1/triggers", json=trigger(), headers=headers(key))
    response = client.post(
        "/api/v1/triggers",
        json=trigger(description="A different body."),
        headers=headers(key),
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "trigger_conflict"


def test_source_mismatch_is_refused(rig):
    client, _, key = rig
    response = client.post(
        "/api/v1/triggers", json=trigger(source="other"), headers=headers(key)
    )
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "source_mismatch"


def test_connector_reads_only_its_own_tickets(rig):
    client, conn, key = rig
    created = client.post("/api/v1/triggers", json=trigger(), headers=headers(key)).json()
    listed = client.get("/api/v1/tickets", headers=headers(key)).json()["tickets"]
    assert [item["id"] for item in listed] == [created["ticket"]["id"]]
    assert client.get(f"/api/v1/tickets/{created['ticket']['code']}", headers=headers(key)).status_code == 200

    thread_id = store.ensure_thread(conn, "other", "other-1")
    other = store.create_ticket(
        conn,
        title="Not yours",
        thread_id=thread_id,
        source="other",
        external_id="other-1",
    )
    assert client.get(f"/api/v1/tickets/{other}", headers=headers(key)).status_code == 404


def test_me_lists_scopes(rig):
    client, _, key = rig
    body = client.get("/api/v1/me", headers=headers(key)).json()
    assert body["connector"]["source"] == "community"
    assert "api.trigger.create" in body["scopes"]
