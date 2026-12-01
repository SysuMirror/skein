import base64
import time

import pytest
from helpers import machine, make_app, signed_in


@pytest.fixture()
def rig(tmp_path):
    return make_app(tmp_path)


def test_health_and_session_probe(rig):
    assert rig.client.get("/health/live").json() == {"status": "ok"}
    session = rig.client.get("/api/session").json()
    assert session["provider"] == "headers"
    assert "user" not in session


def test_header_identity_is_resolved(rig):
    session = rig.client.get("/api/session", headers=signed_in("u9", "owner")).json()
    assert session["user"]["sub"] == "u9"
    assert session["permissions"]
    assert rig.client.post("/api/session/logout").status_code == 200


def test_internal_routes_require_a_credential(rig):
    assert rig.client.get("/internal/summary").status_code == 401
    assert rig.client.get("/internal/summary", headers=machine()).status_code == 200
    assert rig.client.get("/internal/summary", headers=signed_in("u2")).status_code == 200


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
    blocked = rig.client.post(
        f"/internal/tickets/{ticket_id}/review",
        json={"decision": "approve"},
        headers=signed_in("u1", "admin"),
    )
    assert (blocked.status_code, blocked.json()["detail"]) == (409, "verification_required")
    now = time.time()
    rig.conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, created_at, updated_at)"
        " VALUES ('d-review', ?, 'n1', 'w-review', 'app', 'done', ?, ?)",
        (ticket_id, now, now),
    )
    rig.conn.execute(
        "INSERT INTO verifications"
        " (id, ticket_id, dispatch_id, state, command, exit_code, log_tail, created_at)"
        " VALUES ('v-review', ?, 'd-review', 'passed', 'make test', 0, 'ok', ?)",
        (ticket_id, now),
    )
    approved = rig.client.post(
        f"/internal/tickets/{ticket_id}/review",
        json={"decision": "approve"},
        headers=signed_in("u1", "admin"),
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
    reply = rig.client.post(
        "/internal/router/chat",
        json={"session_id": "primary", "message": "hi"},
        headers=signed_in("u1", "admin"),
    )
    assert reply.status_code == 200
    assert "No model is configured" in reply.json()["reply"]
    thread = rig.client.get(
        "/internal/router/thread/primary", headers=signed_in("u2", "member")
    ).json()["messages"]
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
