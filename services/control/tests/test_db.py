import sqlite3
import threading
import time

import pytest

from skein import db, store


def fresh(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    db.migrate(conn)
    return conn


def test_schema_has_only_the_new_core(tmp_path):
    conn = fresh(tmp_path)
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {
        "triggers",
        "threads",
        "tickets",
        "workers",
        "dispatches",
        "candidates",
        "thread_bindings",
        "router_sessions",
        "router_messages",
        "router_turns",
        "outbox",
        "verifications",
        "control_verifications",
        "nodes",
        "node_tokens",
        "connectors",
    } <= tables
    assert "events" not in tables
    assert "assignments" not in tables
    assert "prompt_revisions" not in tables
    assert {"users", "identities", "login_sessions"}.isdisjoint(tables)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION


def test_v3_database_gains_control_verifications(tmp_path):
    conn = sqlite3.connect(tmp_path / "v3.db")
    conn.executescript(db.SCHEMA)
    conn.execute("DROP TABLE control_verifications")
    conn.execute("PRAGMA user_version = 3")
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert (
        conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name = 'control_verifications'"
        ).fetchone()
        is not None
    )
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    conn.close()


def test_newer_database_is_rejected_not_downgraded(tmp_path):
    conn = sqlite3.connect(tmp_path / "newer.db")
    conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
    with pytest.raises(RuntimeError, match="newer release"):
        db.migrate(conn)
    conn.close()


def test_trigger_is_unique_per_source_and_external_id(tmp_path):
    conn = fresh(tmp_path)
    thread_id = store.ensure_thread(conn, "community", "post:1")
    now = time.time()
    conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, thread_id, created_at, updated_at)"
        " VALUES ('t1', 'community', 'post:1', ?, ?, ?)",
        (thread_id, now, now),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO triggers"
            " (id, source, external_id, thread_id, created_at, updated_at)"
            " VALUES ('t2', 'community', 'post:1', ?, ?, ?)",
            (thread_id, now, now),
        )
    conn.close()


def test_ticket_transition_guard(tmp_path):
    conn = fresh(tmp_path)
    thread_id = store.ensure_thread(conn, "community", "post:1")
    ticket_id = store.create_ticket(
        conn,
        title="Fix it",
        thread_id=thread_id,
        source="community",
        external_id="post:1",
    )
    assert store.transition_ticket(conn, ticket_id, ("staged",), "assigned")
    assert not store.transition_ticket(conn, ticket_id, ("staged",), "review")
    assert store.transition_ticket(conn, ticket_id, ("assigned",), "running")
    assert store.transition_ticket(conn, ticket_id, ("running",), "review")
    assert not store.transition_ticket(conn, ticket_id, ("assigned",), "staged")
    conn.close()


def test_ticket_ref_and_active_ticket(tmp_path):
    conn = fresh(tmp_path)
    thread_id = store.ensure_thread(conn, "community", "post:1")
    ticket_id = store.create_ticket(
        conn,
        title="Fix it",
        thread_id=thread_id,
        source="community",
        external_id="post:1",
    )
    row = store.ticket_ref(conn, ticket_id)
    assert row is not None and row["id"] == ticket_id
    assert store.ticket_ref(conn, row["code"].lower())["id"] == ticket_id
    assert store.active_ticket_for_thread(conn, thread_id)["id"] == ticket_id
    store.transition_ticket(conn, ticket_id, ("staged",), "rejected")
    assert store.active_ticket_for_thread(conn, thread_id) is None
    conn.close()


def test_write_transaction_serializes_concurrent_writers(tmp_path):
    conn = fresh(tmp_path)
    start = threading.Event()
    results: list[tuple[int, str]] = []
    errors: list[BaseException] = []

    def writer(index: int) -> None:
        start.wait()
        try:
            with db.write_transaction(conn) as tx:
                tx.execute("INSERT INTO kv (key, value) VALUES (?, ?)", (f"k{index}-a", "1"))
                time.sleep(0.05)
                tx.execute("INSERT INTO kv (key, value) VALUES (?, ?)", (f"k{index}-b", "2"))
            results.append((index, "ok"))
        except Exception as exc:  # noqa: BLE001 - pragma: no cover - assertion reports the error
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(index,)) for index in range(4)]
    for thread in threads:
        thread.start()
    start.set()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sorted(results) == [(index, "ok") for index in range(4)]
    keys = {row[0] for row in conn.execute("SELECT key FROM kv")}
    assert keys == {f"k{i}-{part}" for i in range(4) for part in ("a", "b")}
    conn.close()


def test_write_transaction_rolls_back_on_error(tmp_path):
    conn = fresh(tmp_path)
    with pytest.raises(RuntimeError, match="boom"), db.write_transaction(conn) as tx:
        tx.execute("INSERT INTO kv (key, value) VALUES ('rolled-back', '1')")
        raise RuntimeError("boom")
    assert conn.execute("SELECT 1 FROM kv WHERE key = 'rolled-back'").fetchone() is None
    conn.close()
