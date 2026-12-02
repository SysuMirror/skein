"""Per-node token issuance, binding and worker ownership."""

from __future__ import annotations

import base64
import time

import pytest
from helpers import NODE_TOKEN, machine, make_app

from skein import db
from skein.node_tokens import NodeTokenStore


def test_node_tokens_are_bound_and_revocable(tmp_path):
    conn = db.connect(tmp_path / "tokens.db")
    db.migrate(conn)
    store = NodeTokenStore(conn)
    issued = store.issue("n1")
    assert store.authenticate(issued.token) == "n1"
    assert store.authenticate("wrong") is None
    assert store.declare("n1", issued.token) is False
    with pytest.raises(ValueError, match="already bound"):
        store.declare("n2", issued.token)
    assert store.revoke(issued.id)
    assert store.authenticate(issued.token) is None
    conn.close()


def test_revoked_env_token_is_not_revived_by_redeclare(tmp_path):
    conn = db.connect(tmp_path / "revived.db")
    db.migrate(conn)
    store = NodeTokenStore(conn)
    issued = store.issue("n1")
    assert store.revoke(issued.id)
    assert store.declare("n1", issued.token) is False
    assert store.authenticate(issued.token) is None
    conn.close()


def test_node_token_api_and_worker_ownership(tmp_path):
    rig = make_app(tmp_path)
    issued = rig.client.post(
        "/internal/node-tokens", json={"node_id": "n2"}, headers=machine()
    )
    assert issued.status_code == 201, issued.text
    n2_token = issued.json()["token"]
    listed = rig.client.get("/internal/node-tokens", headers=machine()).json()["tokens"]
    assert {item["node_id"] for item in listed} >= {"n1", "n2"}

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
    assert (
        rig.client.post(
            "/internal/worker/turn",
            json=payload,
            headers={"X-Skein-Node-Token": NODE_TOKEN},
        ).status_code
        == 200
    )
    wrong_node = rig.client.post(
        "/internal/worker/turn",
        json={**payload, "turn_index": 1},
        headers={"X-Skein-Node-Token": n2_token},
    )
    assert (wrong_node.status_code, wrong_node.json()["detail"]) == (403, "worker_not_owned")

    rotated = rig.client.post("/internal/node-tokens/n2/rotate", headers=machine())
    assert rotated.status_code == 200
    assert rotated.json()["token"] != n2_token
    revoked = rig.client.delete(
        f"/internal/node-tokens/{rotated.json()['id']}", headers=machine()
    )
    assert revoked.status_code == 200
    assert (
        rig.client.post(
            "/internal/node-tokens", json={"node_id": "n2"}, headers=machine()
        ).status_code
        == 201
    )
