"""Thread bindings: the single-writer law, its store API and its HTTP routes.

``_bind_thread_rows`` also runs inside ingest and ``_open_pr``; these tests pin
the contract those callers rely on — one active write binding per Thread, newest
ticket wins when the caller demotes, a person's manual bind never preempts.
"""

from __future__ import annotations

import json

import pytest
from helpers import machine, make_app, signed_in

from skein import db, store


@pytest.fixture()
def conn(tmp_path):
    conn = db.connect(tmp_path / "b.db")
    db.migrate(conn)
    yield conn
    conn.close()


def thread_with_ticket(conn, n: int) -> tuple[str, str]:
    thread_id = store.ensure_thread(conn, "community", f"thread-{n}")
    ticket_id = store.create_ticket(
        conn,
        title=f"Fix thing {n}",
        thread_id=thread_id,
        source="community",
        external_id=f"event-{n}",
    )
    return thread_id, ticket_id


def binding_rows(conn, thread_id: str) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT work_kind, work_id, mode, state FROM thread_bindings"
            " WHERE thread_id = ? ORDER BY created_at, work_id",
            (thread_id,),
        )
    ]


def audit_actions(conn) -> list[str]:
    return [str(row[0]) for row in conn.execute("SELECT action FROM audit ORDER BY rowid")]


def bind_writer(conn, worker_id: str, ticket_id: str, thread_id: str, *, state="active"):
    store.bind_thread(conn, thread_id, "ticket", ticket_id)
    if state == "active":
        assert store.claim_writer(
            conn, thread_id=thread_id, ticket_id=ticket_id, worker_id=worker_id
        )


# --- store -------------------------------------------------------------------


def test_bind_thread_creates_the_first_active_write_binding(conn):
    thread_id, ticket_id = thread_with_ticket(conn, 1)
    result = store.bind_thread(conn, thread_id, "ticket", ticket_id, actor="alice")

    assert result["ok"] and result["conflict"] is None
    assert binding_rows(conn, thread_id) == [
        {"work_kind": "ticket", "work_id": ticket_id, "mode": "write", "state": "active"}
    ]
    assert audit_actions(conn) == ["binding.create"]


def test_binding_the_same_work_again_is_idempotent(conn):
    thread_id, ticket_id = thread_with_ticket(conn, 1)
    assert store.bind_thread(conn, thread_id, "ticket", ticket_id)["ok"]
    assert store.bind_thread(conn, thread_id, "ticket", ticket_id)["ok"]

    assert binding_rows(conn, thread_id) == [
        {"work_kind": "ticket", "work_id": ticket_id, "mode": "write", "state": "active"}
    ]


def test_a_second_work_record_is_a_conflict_never_preempted(conn):
    thread_id, first = thread_with_ticket(conn, 1)
    _, second = thread_with_ticket(conn, 2)
    store.bind_thread(conn, thread_id, "ticket", first)

    result = store.bind_thread(conn, thread_id, "ticket", second, actor="bob")

    assert result["ok"] is False
    assert result["reason"] == "conflict"
    assert result["binding"]["work_id"] == first
    assert binding_rows(conn, thread_id) == [
        {"work_kind": "ticket", "work_id": first, "mode": "write", "state": "active"}
    ]
    assert audit_actions(conn) == ["binding.create", "binding.conflict"]
    detail = json.loads(
        conn.execute("SELECT detail FROM audit WHERE action = 'binding.conflict'").fetchone()[0]
    )
    assert detail["action"] == "kept_existing"
    assert detail["work_id"] == second
    assert detail["kept_work_id"] == first


def test_demote_conflicts_moves_the_write_slot_to_the_new_work(conn):
    thread_id, first = thread_with_ticket(conn, 1)
    _, second = thread_with_ticket(conn, 2)
    store.bind_thread(conn, thread_id, "ticket", first)

    result = store.bind_thread(
        conn, thread_id, "ticket", second, actor="skein", demote_conflicts=True
    )

    assert result["ok"] and result["conflict"] == first
    rows = binding_rows(conn, thread_id)
    by_id = {row["work_id"]: row for row in rows}
    assert by_id[first] == {
        "work_kind": "ticket",
        "work_id": first,
        "mode": "observe",
        "state": "active",
    }
    assert by_id[second] == {
        "work_kind": "ticket",
        "work_id": second,
        "mode": "write",
        "state": "active",
    }
    assert audit_actions(conn) == ["binding.create", "binding.conflict"]
    detail = json.loads(
        conn.execute("SELECT detail FROM audit WHERE action = 'binding.conflict'").fetchone()[0]
    )
    assert detail["demoted_work_id"] == first

    # The active write binding is the new ticket, and the demoted row is no longer it.
    assert str(store.active_binding(conn, thread_id)["work_id"]) == second


def test_release_thread_closes_the_binding_once(conn):
    thread_id, ticket_id = thread_with_ticket(conn, 1)
    store.bind_thread(conn, thread_id, "ticket", ticket_id)

    assert store.release_thread(conn, thread_id, "ticket", ticket_id, actor="alice") is True
    row = conn.execute("SELECT * FROM thread_bindings WHERE thread_id = ?", (thread_id,)).fetchone()
    assert row["state"] == "released"
    assert row["released_at"] is not None
    assert store.active_binding(conn, thread_id) is None
    assert audit_actions(conn) == ["binding.create", "binding.release"]

    assert store.release_thread(conn, thread_id, "ticket", ticket_id) is False
    assert store.active_binding(conn, thread_id) is None


def test_active_writer_for_ticket_follows_the_worker_not_the_thread(conn):
    """The write slot is held ticket-level: a stopped worker leaves it empty."""
    live_thread, live_ticket = thread_with_ticket(conn, 1)
    dead_thread, dead_ticket = thread_with_ticket(conn, 2)
    conn.execute(
        "INSERT INTO workers (id, node_id, ticket_id, thread_id, repo_target,"
        " state, last_seen, created_at, updated_at)"
        " VALUES ('w-live', 'n1', ?, ?, 'app', 'idle', 1.0, 1.0, 1.0)",
        (live_ticket, live_thread),
    )
    conn.execute(
        "INSERT INTO workers (id, node_id, ticket_id, thread_id, repo_target,"
        " state, last_seen, created_at, updated_at)"
        " VALUES ('w-stopped', 'n1', ?, ?, 'app', 'stopped', 1.0, 1.0, 1.0)",
        (dead_ticket, dead_thread),
    )
    bind_writer(conn, "w-live", live_ticket, live_thread)
    bind_writer(conn, "w-stopped", dead_ticket, dead_thread)

    writer = store.active_writer_for_ticket(conn, live_ticket)
    assert writer is not None
    assert str(writer["worker_id"]) == "w-live"
    assert str(writer["ticket_id"]) == live_ticket
    assert store.active_writer_for_ticket(conn, dead_ticket) is None

    # Detaching the worker clears the write slot while the binding stays active.
    store.release_writer(conn, worker_id="w-live")
    assert store.active_writer_for_ticket(conn, live_ticket) is None
    assert store.active_binding(conn, live_thread)["worker_id"] == ""


# --- HTTP routes --------------------------------------------------------------


def seed(conn, n: int) -> tuple[str, str]:
    return thread_with_ticket(conn, n)


def test_routes_bind_list_and_release(tmp_path):
    rig = make_app(tmp_path)
    thread_id, ticket_id = seed(rig.conn, 1)

    created = rig.client.post(
        "/internal/bindings",
        json={"thread_id": thread_id, "work_kind": "ticket", "work_id": ticket_id},
        headers=machine(),
    )
    assert created.status_code == 200
    assert created.json() == {"ok": True, "thread_id": thread_id, "work_id": ticket_id}

    listed = rig.client.get("/internal/bindings", params={"thread_id": thread_id}, headers=machine())
    assert listed.status_code == 200
    rows = listed.json()["bindings"]
    assert len(rows) == 1
    assert rows[0]["work_id"] == ticket_id
    assert rows[0]["mode"] == "write"
    assert rows[0]["state"] == "active"

    released = rig.client.delete(
        "/internal/bindings",
        params={"thread_id": thread_id, "work_kind": "ticket", "work_id": ticket_id},
        headers=machine(),
    )
    assert released.status_code == 200
    assert released.json() == {"ok": True, "released": True}

    again = rig.client.delete(
        "/internal/bindings",
        params={"thread_id": thread_id, "work_kind": "ticket", "work_id": ticket_id},
        headers=machine(),
    )
    assert again.status_code == 404
    assert again.json()["detail"] == "no_active_binding"


def test_route_conflict_reports_the_kept_binding(tmp_path):
    rig = make_app(tmp_path)
    thread_id, first = seed(rig.conn, 1)
    _, second = seed(rig.conn, 2)
    assert (
        rig.client.post(
            "/internal/bindings",
            json={"thread_id": thread_id, "work_kind": "ticket", "work_id": first},
            headers=machine(),
        ).status_code
        == 200
    )

    conflict = rig.client.post(
        "/internal/bindings",
        json={"thread_id": thread_id, "work_kind": "ticket", "work_id": second},
        headers=machine(),
    )
    assert conflict.status_code == 409
    detail = conflict.json()["detail"]
    assert detail["code"] == "binding_conflict"
    assert detail["binding"]["work_id"] == first

    # demote=true hands the write slot over instead.
    taken = rig.client.post(
        "/internal/bindings",
        json={
            "thread_id": thread_id,
            "work_kind": "ticket",
            "work_id": second,
            "demote": True,
        },
        headers=machine(),
    )
    assert taken.status_code == 200
    assert str(store.active_binding(rig.conn, thread_id)["work_id"]) == second


def test_binding_routes_require_admin_for_people_machine_always_allowed(tmp_path):
    rig = make_app(tmp_path)
    thread_id, ticket_id = seed(rig.conn, 1)

    member = signed_in("u2", "member")
    admin = signed_in("u1", "admin")

    listing = rig.client.get("/internal/bindings", headers=member)
    assert listing.status_code == 200  # READ

    assert (
        rig.client.post(
            "/internal/bindings",
            json={"thread_id": thread_id, "work_kind": "ticket", "work_id": ticket_id},
            headers=member,
        ).status_code
        == 403
    )
    assert (
        rig.client.delete(
            "/internal/bindings",
            params={"thread_id": thread_id, "work_kind": "ticket", "work_id": ticket_id},
            headers=member,
        ).status_code
        == 403
    )

    assert (
        rig.client.post(
            "/internal/bindings",
            json={"thread_id": thread_id, "work_kind": "ticket", "work_id": ticket_id},
            headers=admin,
        ).status_code
        == 200
    )


def test_binding_routes_reject_bad_input(tmp_path):
    rig = make_app(tmp_path)
    for body in (
        {"thread_id": "", "work_kind": "ticket", "work_id": "x"},
        {"thread_id": "t", "work_kind": "ticket", "work_id": ""},
        {"thread_id": "t", "work_kind": "evil" * 20, "work_id": "x"},
        {"thread_id": "t", "work_kind": "service", "work_id": "x"},
    ):
        response = rig.client.post("/internal/bindings", json=body, headers=machine())
        assert response.status_code == 422


def test_ticket_detail_lists_its_bindings(tmp_path):
    rig = make_app(tmp_path)
    thread_id, ticket_id = seed(rig.conn, 1)
    store.bind_thread(rig.conn, thread_id, "ticket", ticket_id)

    detail = rig.client.get(f"/internal/tickets/{ticket_id}", headers=machine())
    assert detail.status_code == 200
    bindings = detail.json()["bindings"]
    assert [row["work_id"] for row in bindings] == [ticket_id]
    assert bindings[0]["thread_id"] == thread_id
    assert bindings[0]["mode"] == "write"


def test_store_rejects_non_ticket_bindings(conn):
    thread_id, ticket_id = thread_with_ticket(conn, 1)
    with pytest.raises(ValueError, match="ticket"):
        store.bind_thread(conn, thread_id, "service", ticket_id)
