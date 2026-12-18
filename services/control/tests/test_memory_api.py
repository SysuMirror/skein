from helpers import make_app, machine, signed_in

from skein import store


def _seed(rig):
    thread_id = store.ensure_thread(rig.conn, "forum", "thread-1")
    ticket_id = store.create_ticket(
        rig.conn,
        title="Fix the button",
        thread_id=thread_id,
        source="forum",
        external_id="e1",
    )
    return ticket_id


def test_memory_api_roundtrip_and_permissions(tmp_path):
    rig = make_app(tmp_path)
    ticket_id = _seed(rig)
    denied = rig.client.post(
        "/internal/memories", json={"content": "x"}, headers=signed_in("u2", "member")
    )
    assert denied.status_code == 403
    created = rig.client.post(
        "/internal/memories",
        json={
            "content": "Prefer backend-only fixes for this ticket",
            "scope": "ticket",
            "scope_id": ticket_id,
            "key": "scope-pref",
            "tags": ["pref"],
        },
        headers=signed_in("u1", "admin"),
    )
    assert created.status_code == 200
    memory_id = created.json()["memory"]["id"]
    listed = rig.client.get("/internal/memories?scope=ticket", headers=machine())
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["memories"]] == [memory_id]
    recalled = rig.client.get(
        "/internal/memories?q=backend&scope=ticket&scope_id=" + ticket_id,
        headers=signed_in("u2", "member"),
    )
    assert recalled.status_code == 200
    assert recalled.json()["recalled"] is True
    assert recalled.json()["memories"][0]["id"] == memory_id
    assert rig.client.delete(
        f"/internal/memories/{memory_id}", headers=signed_in("u2", "member")
    ).status_code == 403
    deleted = rig.client.delete(
        f"/internal/memories/{memory_id}", headers=machine()
    )
    assert deleted.status_code == 200
    assert rig.client.delete(
        f"/internal/memories/{memory_id}", headers=machine()
    ).status_code == 404
    assert rig.audit("memory.delete")[0]["detail"]["memory_id"] == memory_id


def test_memory_api_validates_body(tmp_path):
    rig = make_app(tmp_path)
    bad_scope = rig.client.post(
        "/internal/memories",
        json={"content": "x", "scope": "ticket", "scope_id": ""},
        headers=machine(),
    )
    assert bad_scope.status_code == 422
    unknown = rig.client.post(
        "/internal/memories", json={"content": "x", "extra": True}, headers=machine()
    )
    assert unknown.status_code == 422
