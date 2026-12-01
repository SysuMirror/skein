import pytest
from fastapi.testclient import TestClient
from helpers import TOKEN, make_login

from skein import db, store
from skein.api import create_app
from skein.connectors import ConnectorStore


@pytest.fixture()
def rig(tmp_path):
    conn = db.connect(tmp_path / "api.db")
    db.migrate(conn)
    login, directory = make_login(conn)
    connectors = ConnectorStore(conn)
    issued = connectors.issue("inbox", purpose="test", source="community")
    app = create_app(
        conn,
        str(tmp_path / "blobs"),
        TOKEN,
        node_token="node-token",
        login=login,
        directory=directory,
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


def test_duplicate_trigger_is_idempotent(rig):
    client, _, key = rig
    first = client.post("/api/v1/triggers", json=trigger(), headers=headers(key))
    second = client.post("/api/v1/triggers", json=trigger(), headers=headers(key))
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert second.json()["ticket"]["id"] == first.json()["ticket"]["id"]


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
