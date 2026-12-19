"""The control plane creates the current schema only; old databases are refused."""

from __future__ import annotations

import pytest

from skein import db


def _tables(conn) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _columns(conn, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def test_fresh_database_gets_the_current_schema(tmp_path):
    conn = db.connect(tmp_path / "fresh.db")
    assert db.migrate(conn) == db.SCHEMA_VERSION == 1
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1

    tables = _tables(conn)
    assert {
        "threads",
        "thread_links",
        "thread_bindings",
        "triggers",
        "tickets",
        "workers",
        "dispatches",
        "candidates",
        "verifications",
        "control_verifications",
        "authorization_decisions",
        "routing_decisions",
        "router_sessions",
        "router_messages",
        "router_turns",
        "outbox",
        "audit",
        "kv",
        "nodes",
        "node_tokens",
        "llm_calls",
        "transcript_turns",
        "connectors",
        "repo_baselines",
        "watchdog_findings",
        "memories",
        "thread_observations",
        "router_chat_jobs",
    } <= tables
    assert not {
        "services",
        "incidents",
        "runbooks",
        "recovery_actions",
        "external_prs",
        "pr_reviews",
        "schema_migrations",
    } & tables

    ticket_columns = _columns(conn, "tickets")
    assert {"reproduction", "acceptance", "scope", "execution", "parent_ticket_id"} <= ticket_columns
    assert "service_id" not in ticket_columns
    assert "worker_id" in _columns(conn, "thread_bindings")

    indexes = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
    }
    assert {
        "idx_candidates_one_ready",
        "idx_thread_bindings_one_active_write",
        "idx_thread_bindings_worker",
        "idx_routing_decisions_replay",
        "idx_router_turns_client_message",
        "idx_dispatches_pr_pending",
        "idx_tickets_parent",
        "idx_memories_active_key",
        "idx_router_chat_jobs_client",
    } <= indexes

    assert db.migrate(conn) == db.SCHEMA_VERSION
    conn.close()


@pytest.mark.parametrize("version", [3, 16, 17, 99])
def test_existing_database_is_refused(tmp_path, version):
    conn = db.connect(tmp_path / f"old-{version}.db")
    conn.execute(f"PRAGMA user_version = {version}")
    with pytest.raises(RuntimeError, match="fresh data directory"):
        db.migrate(conn)
    conn.close()
