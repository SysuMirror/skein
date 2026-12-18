import time

import pytest

from skein import db, scheduler, store


@pytest.fixture()
def conn(tmp_path):
    conn = db.connect(tmp_path / "s.db")
    db.migrate(conn)
    yield conn
    conn.close()


def add_node(conn, node_id="n1", targets=("app",), capabilities=("steer",), max_workers=1):
    scheduler.upsert_node(
        conn,
        node_id,
        name=node_id,
        repo_targets=list(targets),
        capabilities=list(capabilities),
        max_workers=max_workers,
    )


def ticket(conn, external_id="e1"):
    thread_id = store.ensure_thread(conn, "test", external_id)
    return store.create_ticket(
        conn,
        title="A ticket",
        thread_id=thread_id,
        source="test",
        external_id=external_id,
    )


def dispatch(conn, ticket_id, node_id="n1", worker_id="w1", state="dispatched"):
    now = time.time()
    conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 'app', ?, ?, ?)",
        (f"d-{worker_id}", ticket_id, node_id, worker_id, state, now, now),
    )


def test_online_and_repo_targets(conn):
    add_node(conn)
    assert [row["id"] for row in scheduler.online(conn)] == ["n1"]
    assert scheduler.online_repo_targets(conn) == ["app"]
    assert scheduler.pick_node(conn, "app") == "n1"
    assert scheduler.pick_node(conn, "other") is None


def test_wildcard_node_accepts_any_target(conn):
    add_node(conn, targets=("*",))
    assert scheduler.pick_node(conn, "anything") == "n1"


def test_capacity_is_respected(conn):
    add_node(conn, max_workers=1)
    dispatch(conn, ticket(conn, "e1"))
    assert scheduler.pick_node(conn, "app") is None


def test_update_dispatch_refuses_to_revive_a_final_state(conn):
    ticket_id = ticket(conn)
    dispatch(conn, ticket_id, state="done")
    changed = scheduler.update_dispatch(
        conn, "d-w1", state="dispatched", keep_final=True
    )
    assert changed is False
    row = conn.execute("SELECT state FROM dispatches WHERE id = 'd-w1'").fetchone()
    assert row["state"] == "done"


def test_update_dispatch_works_on_an_active_row(conn):
    ticket_id = ticket(conn)
    dispatch(conn, ticket_id, state="pending")
    assert scheduler.update_dispatch(conn, "d-w1", state="dispatched", keep_final=True)
    row = conn.execute("SELECT state FROM dispatches WHERE id = 'd-w1'").fetchone()
    assert row["state"] == "dispatched"


def test_pick_node_requires_capabilities_and_skips_draining(conn):
    add_node(conn, "n1", capabilities=("steer", "verify"))
    add_node(conn, "n2", capabilities=("steer", "verify", "sandbox"))
    assert scheduler.pick_node(conn, "app") in ("n1", "n2")
    assert scheduler.pick_node(conn, "app", required_capabilities=["sandbox"]) == "n2"
    assert scheduler.missing_capabilities(conn, "app", ["gpu"]) is True
    assert scheduler.set_draining(conn, "n2", True) == "draining"
    assert scheduler.pick_node(conn, "app") == "n1"
    assert scheduler.pick_node(conn, "app", required_capabilities=["sandbox"]) is None
    assert scheduler.missing_capabilities(conn, "app", ["sandbox"]) is True
    # Heartbeat and re-registration must not clear the operator's drain.
    scheduler.touch(conn, "n2")
    scheduler.upsert_node(conn, "n2", repo_targets=["app"], capabilities=["steer", "sandbox"])
    row = conn.execute("SELECT status FROM nodes WHERE id = 'n2'").fetchone()
    assert row["status"] == "draining"
    assert scheduler.set_draining(conn, "n2", False) == "online"
    assert scheduler.pick_node(conn, "app", required_capabilities=["sandbox"]) == "n2"
    assert scheduler.set_draining(conn, "missing", True) is None
