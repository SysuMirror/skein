import base64
import time

import pytest
from helpers import TOKEN, machine, make_app


@pytest.fixture()
def rig(tmp_path):
    return make_app(tmp_path)


def login(client):
    response = client.post("/api/session/login", json={"token": TOKEN})
    assert response.status_code == 200, response.text
    return client


def test_health_and_session_probe(rig):
    assert rig.client.get("/health/live").json() == {"status": "ok"}
    assert rig.client.get("/api/session").json()["mode"] == "token"


def test_token_login_and_logout(rig):
    client = rig.client
    assert login(client).get("/api/session").json()["user"]["role"] == "owner"
    assert client.post("/api/session/logout").status_code == 200
    assert client.get("/api/session").json() == {"mode": "token", "provider": "token"}


def test_internal_routes_require_a_credential(rig):
    assert rig.client.get("/internal/summary").status_code == 401
    assert rig.client.get("/internal/summary", headers=machine()).status_code == 200


def test_create_trigger_and_read_the_ticket(rig):
    body = {
        "source": "community",
        "external_id": "event-1",
        "title": "Fix the login button",
        "text": "The button is off screen.",
        "mentioned": True,
    }
    created = rig.client.post("/internal/triggers", json=body, headers=machine())
    assert created.status_code == 200, created.text
    payload = created.json()
    assert payload["ticket_id"]
    ticket = rig.client.get(
        f"/internal/tickets/{payload['ticket_id']}", headers=machine()
    ).json()["ticket"]
    assert ticket["status"] == "staged"
    assert ticket["source"] == "community"


def test_review_is_human_only(rig):
    created = rig.client.post(
        "/internal/triggers",
        json={
            "source": "community",
            "external_id": "event-1",
            "title": "Fix it",
            "text": "Fix it.",
            "mentioned": True,
        },
        headers=machine(),
    ).json()
    ticket_id = created["ticket_id"]
    rig.conn.execute("UPDATE tickets SET status = 'review' WHERE id = ?", (ticket_id,))
    assert (
        rig.client.post(
            f"/internal/tickets/{ticket_id}/review",
            json={"decision": "approve"},
            headers=machine(),
        ).status_code
        == 403
    )
    login(rig.client)
    approved = rig.client.post(
        f"/internal/tickets/{ticket_id}/review", json={"decision": "approve"}
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "done"


def test_router_chat_is_the_human_interface(rig):
    assert (
        rig.client.post(
            "/internal/router/chat", json={"message": "hi"}, headers=machine()
        ).status_code
        == 403
    )
    login(rig.client)
    reply = rig.client.post(
        "/internal/router/chat", json={"session_id": "primary", "message": "hi"}
    )
    assert reply.status_code == 200
    assert "No model is configured" in reply.json()["reply"]
    thread = rig.client.get("/internal/router/thread/primary").json()["messages"]
    assert [item["role"] for item in thread] == ["user", "assistant"]


def test_turn_upload_and_conflict(rig):
    client = rig.client
    body = {
        "source": "community",
        "external_id": "event-1",
        "title": "Fix it",
        "text": "Fix it.",
        "mentioned": True,
    }
    trigger = client.post("/internal/triggers", json=body, headers=machine()).json()
    ticket_id = trigger["ticket_id"]
    now = time.time()
    rig.conn.execute(
        "INSERT INTO workers"
        " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen, created_at, updated_at)"
        " SELECT 'w-1', 'n1', 'app', id, thread_id, 'idle', ?, ?, ? FROM tickets WHERE id = ?",
        (now, now, now, ticket_id),
    )
    payload = {
        "worker_id": "w-1",
        "ticket_id": ticket_id,
        "turn_index": 0,
        "data": base64.b64encode(b'{"turn":0}').decode(),
    }
    node_headers = {"X-Skein-Node-Token": "unit-node-token"}
    assert client.post("/internal/worker/turn", json=payload, headers=node_headers).status_code == 200
    assert client.post("/internal/worker/turn", json=payload, headers=node_headers).status_code == 200
    payload["data"] = base64.b64encode(b"other").decode()
    assert client.post("/internal/worker/turn", json=payload, headers=node_headers).status_code == 409
    payload["turn_index"] = 1
    payload["data"] = "not base64!"
    assert client.post("/internal/worker/turn", json=payload, headers=node_headers).status_code == 400
