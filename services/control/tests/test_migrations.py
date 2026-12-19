"""Schema migration tests: fresh baseline, frozen-fixture upgrades, rollback, backup.

The frozen fixtures under ``fixtures/`` are the DDL of each released schema, taken from
that release's ``db.py`` — an upgrade test starts from the real old shape, never from
"current schema minus a dropped table".
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from skein import db

FIXTURES = Path(__file__).parent / "fixtures"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _make_v4_database(path: Path, with_rows: bool = True) -> sqlite3.Connection:
    """A real v4 database from the frozen fixture, optionally holding sample rows."""
    conn = sqlite3.connect(path)
    conn.executescript(_fixture("schema_v4.sql"))
    conn.execute("PRAGMA user_version = 4")
    if with_rows:
        now = 1_700_000_000.0
        conn.execute(
            "INSERT INTO threads (id, source, thread_key, created_at, updated_at)"
            " VALUES ('th1', 'community', 'post:1', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO triggers (id, source, external_id, thread_id, text, state,"
            " created_at, updated_at)"
            " VALUES ('tr1', 'community', 'post:1', 'th1', 'please fix', 'accepted', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO tickets (id, code, thread_id, title, source, external_id,"
            " status, created_at, updated_at)"
            " VALUES ('tk1', 'SK-0001', 'th1', 'Fix it', 'community', 'post:1',"
            " 'review', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO dispatches (id, ticket_id, node_id, worker_id, repo_target,"
            " state, head_sha, pushed, created_at, updated_at)"
            " VALUES ('d1', 'tk1', 'n1', 'w1', 'app', 'done', 'sha-1', 1, ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO audit (actor, action, detail, created_at)"
            " VALUES ('skein', 'test', '{}', ?)",
            (now,),
        )
        conn.commit()
    return conn


def _make_v5_database(path: Path) -> sqlite3.Connection:
    """A real v5 database (frozen fixture) holding rows the v6 cleanup and backfill touch."""
    conn = sqlite3.connect(path)
    conn.executescript(_fixture("schema_v5.sql"))
    conn.execute("PRAGMA user_version = 5")
    now = 1_700_000_000.0
    conn.execute(
        "INSERT INTO threads (id, source, thread_key, created_at, updated_at)"
        " VALUES ('th1', 'community', 'post:1', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO tickets (id, code, thread_id, title, source, external_id, status,"
        " current_candidate_id, created_at, updated_at)"
        " VALUES ('tk1', 'SK-0001', 'th1', 'Fix it', 'community', 'post:1', 'review',"
        " 'c1', ?, ?)",
        (now, now),
    )
    # A second in-flight ticket on the same Thread: multiple active tickets are existing
    # behaviour, so the v6 binding backfill must demote this one to observe and audit it.
    conn.execute(
        "INSERT INTO tickets (id, code, thread_id, title, source, external_id, status,"
        " created_at, updated_at)"
        " VALUES ('tk2', 'SK-0002', 'th1', 'Older work', 'community', 'post:0', 'running',"
        " ?, ?)",
        (now - 10, now - 10),
    )
    conn.execute(
        "INSERT INTO triggers (id, source, external_id, thread_id, text, state,"
        " ticket_id, created_at, updated_at)"
        " VALUES ('tr1', 'community', 'post:1', 'th1', 'please fix', 'routed', 'tk1', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO triggers (id, source, external_id, thread_id, text, state,"
        " ticket_id, created_at, updated_at)"
        " VALUES ('tr2', 'community', 'post:2', 'th1', 'also this', 'routed', 'tk1', ?, ?)",
        (now + 5, now + 5),
    )
    conn.execute(
        "INSERT INTO workers (id, node_id, repo_target, ticket_id, thread_id, state,"
        " last_seen, created_at, updated_at)"
        " VALUES ('w1', 'n1', 'app', 'tk1', 'th1', 'busy', ?, ?, ?)",
        (now, now, now),
    )
    conn.execute(
        "INSERT INTO workers (id, node_id, repo_target, ticket_id, thread_id, state,"
        " last_seen, created_at, updated_at)"
        " VALUES ('w2', 'n1', 'app', 'tk1', 'th1', 'released', ?, ?, ?)",
        (now, now, now),
    )
    conn.execute(
        "INSERT INTO dispatches (id, ticket_id, node_id, worker_id, repo_target, state,"
        " head_sha, created_at, updated_at)"
        " VALUES ('d1', 'tk1', 'n1', 'w1', 'app', 'done', 'sha-1', ?, ?)",
        (now, now),
    )
    # Two ready candidates for one ticket and two active writers for one Thread: the v6
    # unique indexes reject these unless the migration cleans them first.
    conn.execute(
        "INSERT INTO candidates (id, ticket_id, dispatch_id, worker_id, head_sha, state,"
        " created_at, updated_at)"
        " VALUES ('c1', 'tk1', 'd1', 'w1', 'sha-1', 'ready', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO candidates (id, ticket_id, dispatch_id, worker_id, head_sha, state,"
        " created_at, updated_at)"
        " VALUES ('c2', 'tk1', 'd1', 'w1', 'sha-2', 'ready', ?, ?)",
        (now + 1, now + 1),
    )
    conn.execute(
        "INSERT INTO subscriptions (thread_id, worker_id, ticket_id, mode, state, created_at)"
        " VALUES ('th1', 'w1', 'tk1', 'write', 'active', ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO subscriptions (thread_id, worker_id, ticket_id, mode, state, created_at)"
        " VALUES ('th1', 'w2', 'tk1', 'write', 'active', ?)",
        (now + 1,),
    )
    conn.execute(
        "INSERT INTO audit (actor, action, detail, created_at)"
        " VALUES ('alice', 'review',"
        " '{\"ticket_id\":\"tk1\",\"decision\":\"reject\",\"candidate_id\":\"c1\","
        "\"dispatch_id\":\"d1\",\"head_sha\":\"sha-1\"}', ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO audit (actor, action, detail, created_at)"
        " VALUES ('bob', 'review',"
        " '{\"ticket_id\":\"tk1\",\"decision\":\"approve\",\"candidate_id\":\"c1\","
        "\"dispatch_id\":\"d1\",\"head_sha\":\"sha-1\"}', ?)",
        (now + 2,),
    )
    conn.execute(
        "INSERT INTO audit (actor, action, detail, created_at)"
        " VALUES ('skein', 'test', 'not json', ?)",
        (now + 3,),
    )
    conn.commit()
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def test_fresh_database_reaches_current_version_with_recorded_steps(tmp_path):
    conn = db.connect(tmp_path / "fresh.db")
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    # The baseline already contains the v5 columns; the step is recorded, not re-run.
    assert {"pr_error", "pr_retry_count", "pr_next_attempt_at"} <= _columns(conn, "dispatches")
    steps = {str(row[0]) for row in conn.execute("SELECT name FROM schema_migrations")}
    assert steps == {
        "v5.dispatch_pr_retry",
        "v6.bindings_and_ledgers",
        "v7.outbox_updated",
        "v8.p2_tables",
        "v9.scope_and_followup",
        "v10.execution_and_baselines",
        "v11.watchdog_findings",
        "v12.memories",
        "v13.thread_observations",
        "v14.router_chat_jobs",
        "v15.unified_bindings",
    }
    # The pending-PR partial index exists on the fresh baseline too.
    indexes = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'dispatches'"
        )
    }
    assert "idx_dispatches_pr_pending" in indexes
    conn.close()


def test_fresh_database_is_built_at_latest_not_upgraded_into_it(tmp_path):
    conn = db.connect(tmp_path / "fresh-latest.db")
    db.migrate(conn)
    tables = _tables(conn)
    assert {
        "thread_links",
        "thread_bindings",
        "authorization_decisions",
        "routing_decisions",
    } <= tables
    assert {"event_type", "work_kind", "work_id", "resume_attempts"} <= _columns(
        conn, "triggers"
    )
    assert "origin_trigger_id" in _columns(conn, "tickets")
    assert {"resume_decision_id", "resume_trigger_id", "resume_context"} <= _columns(
        conn, "dispatches"
    )
    assert "updated_at" in _columns(conn, "outbox")
    assert {"ticket_id", "work_kind", "work_id"} <= _columns(conn, "audit")
    assert "client_message_id" in _columns(conn, "router_turns")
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
        "idx_incidents_active_fingerprint",
        "idx_runbook_versions_one_enabled",
        "idx_recovery_one_unsettled_per_target",
    } <= indexes
    assert "subscriptions" not in tables
    assert "worker_id" in _columns(conn, "thread_bindings")
    assert {
        "services",
        "service_events",
        "incidents",
        "incident_events",
        "runbooks",
        "runbook_versions",
        "recovery_actions",
        "recovery_attempts",
        "external_prs",
        "pr_reviews",
    } <= tables
    assert {"service_id", "reproduction", "acceptance", "scope"} <= _columns(conn, "tickets")
    assert {"outcome", "outcome_note"} <= _columns(conn, "triggers")
    conn.close()


def test_deferred_architecture_tables_are_absent(tmp_path):
    """ADR-0003's conversation/memory/sandbox model is not part of the current schema."""
    conn = db.connect(tmp_path / "fresh-absent.db")
    db.migrate(conn)
    # ADR-0003's conversation, memory and sandbox tables stay absent.
    deferred = {
        "conversations",
        "conversation_messages",
        "conversation_participants",
        "conversation_threads",
        "conversation_edges",
        "context_bundles",
        "context_bundle_items",
        "memory_blocks",
        "memory_versions",
        "sandboxes",
    }
    assert not (deferred & _tables(conn))
    assert not ({"sandbox_id", "context_bundle_id"} & _columns(conn, "workers"))
    conn.close()


def test_v4_upgrade_preserves_rows_and_adds_only_the_v5_columns(tmp_path):
    old = _make_v4_database(tmp_path / "v4.db")
    before = old.execute("SELECT * FROM dispatches").fetchall()
    old.close()

    conn = db.connect(tmp_path / "v4.db")
    assert db.migrate(conn) == db.SCHEMA_VERSION
    after = conn.execute("SELECT * FROM dispatches").fetchall()

    # Every v4 column keeps its value; the row only gains the three new columns.
    assert len(before) == len(after) == 1
    before_row, after_row = before[0], after[0]
    v4_width = len(before_row)
    assert after_row[:v4_width] == before_row
    # The added columns carry their documented defaults.
    row = conn.execute(
        "SELECT pr_error, pr_retry_count, pr_next_attempt_at FROM dispatches"
    ).fetchone()
    assert tuple(row) == ("", 0, 0)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    conn.close()


def test_upgrade_is_idempotent(tmp_path):
    _make_v4_database(tmp_path / "v4b.db").close()
    conn = db.connect(tmp_path / "v4b.db")
    db.migrate(conn)
    steps = conn.execute("SELECT name FROM schema_migrations").fetchall()
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert conn.execute("SELECT name FROM schema_migrations").fetchall() == steps
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 11
    conn.close()


def test_v6_outbox_rows_get_updated_at_backfilled(tmp_path):
    conn = db.connect(tmp_path / "v6-outbox.db")
    db.migrate(conn)
    now = 1_700_000_000.0
    # Rewind to v6: forget the v7 step, drop the column, add a legacy row.
    conn.execute("DELETE FROM schema_migrations WHERE name = 'v7.outbox_updated'")
    conn.execute("ALTER TABLE outbox DROP COLUMN updated_at")
    conn.execute("PRAGMA user_version = 6")
    conn.execute(
        "INSERT INTO outbox (id, kind, dedup_key, payload, state, attempts,"
        " next_attempt_at, last_error, created_at)"
        " VALUES ('ob1', 'thread.reply', 'k1', '{}', 'failed', 2, 0, 'boom', ?)",
        (now,),
    )
    conn.commit()

    assert db.migrate(conn) == db.SCHEMA_VERSION
    row = conn.execute(
        "SELECT state, attempts, created_at, updated_at FROM outbox WHERE id = 'ob1'"
    ).fetchone()
    assert (row[0], row[1], row[2]) == ("failed", 2, now)
    assert row[3] == now  # backfilled from created_at, not left at the default 0
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    conn.close()


def test_v7_database_gets_the_p2_tables(tmp_path):
    conn = db.connect(tmp_path / "v7.db")
    db.migrate(conn)
    # Rewind a fresh database to v7: drop the step, the new tables and the new columns.
    conn.execute("DELETE FROM schema_migrations WHERE name = 'v8.p2_tables'")
    conn.execute("PRAGMA foreign_keys = OFF")
    for table in (
        "pr_reviews",
        "external_prs",
        "recovery_attempts",
        "recovery_actions",
        "runbook_versions",
        "runbooks",
        "incident_events",
        "incidents",
        "service_events",
        "services",
    ):
        conn.execute(f"DROP TABLE {table}")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("ALTER TABLE tickets DROP COLUMN service_id")
    conn.execute("ALTER TABLE tickets DROP COLUMN reproduction")
    conn.execute("ALTER TABLE tickets DROP COLUMN acceptance")
    conn.execute("PRAGMA user_version = 7")
    now = 1_700_000_000.0
    conn.execute(
        "INSERT INTO threads (id, source, thread_key, created_at, updated_at)"
        " VALUES ('th1', 'community', 'post:1', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO tickets (id, code, thread_id, title, source, external_id,"
        " status, created_at, updated_at)"
        " VALUES ('tk1', 'SK-0001', 'th1', 'Fix it', 'community', 'post:1',"
        " 'review', ?, ?)",
        (now, now),
    )
    conn.commit()

    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert {
        "services",
        "service_events",
        "incidents",
        "incident_events",
        "runbooks",
        "runbook_versions",
        "recovery_actions",
        "recovery_attempts",
        "external_prs",
        "pr_reviews",
    } <= _tables(conn)
    row = conn.execute(
        "SELECT service_id, reproduction, acceptance FROM tickets WHERE id = 'tk1'"
    ).fetchone()
    assert tuple(row) == ("", "", "[]")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    conn.close()


def test_v8_database_gets_the_scope_and_followup_columns(tmp_path):
    conn = sqlite3.connect(tmp_path / "v8.db")
    conn.executescript(_fixture("schema_v8.sql"))
    conn.execute("PRAGMA user_version = 8")
    now = 1_700_000_000.0
    conn.execute(
        "INSERT INTO threads (id, source, thread_key, created_at, updated_at)"
        " VALUES ('th1', 'community', 'post:1', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO tickets (id, code, thread_id, title, source, external_id,"
        " status, created_at, updated_at)"
        " VALUES ('tk1', 'SK-0001', 'th1', 'Fix it', 'community', 'post:1',"
        " 'staged', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO triggers (id, source, external_id, thread_id, text, state,"
        " created_at, updated_at)"
        " VALUES ('tr1', 'community', 'post:1', 'th1', 'please fix', 'routed', ?, ?)",
        (now, now),
    )
    conn.commit()
    conn.close()

    conn = db.connect(tmp_path / "v8.db")
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert conn.execute("SELECT scope FROM tickets WHERE id = 'tk1'").fetchone()[0] == "{}"
    row = conn.execute(
        "SELECT outcome, outcome_note FROM triggers WHERE id = 'tr1'"
    ).fetchone()
    assert tuple(row) == ("", "")
    assert "scope" in _columns(conn, "tickets")
    assert {"outcome", "outcome_note"} <= _columns(conn, "triggers")
    assert {"execution", "parent_ticket_id"} <= _columns(conn, "tickets")
    assert "repo_baselines" in _tables(conn)
    # A second migrate is a no-op.
    assert db.migrate(conn) == db.SCHEMA_VERSION
    conn.close()


def test_v9_database_gets_execution_parent_and_baselines(tmp_path):
    conn = sqlite3.connect(tmp_path / "v9.db")
    conn.executescript(_fixture("schema_v9.sql"))
    conn.execute("PRAGMA user_version = 9")
    now = 1_700_000_000.0
    conn.execute(
        "INSERT INTO threads (id, source, thread_key, created_at, updated_at)"
        " VALUES ('th1', 'community', 'post:1', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO tickets (id, code, thread_id, title, source, external_id,"
        " status, created_at, updated_at)"
        " VALUES ('tk1', 'SK-0001', 'th1', 'Fix it', 'community', 'post:1',"
        " 'staged', ?, ?)",
        (now, now),
    )
    conn.commit()
    conn.close()

    conn = db.connect(tmp_path / "v9.db")
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    row = conn.execute(
        "SELECT execution, parent_ticket_id FROM tickets WHERE id = 'tk1'"
    ).fetchone()
    assert tuple(row) == ("{}", "")
    assert {"execution", "parent_ticket_id"} <= _columns(conn, "tickets")
    assert "repo_baselines" in _tables(conn)
    indexes = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'tickets'"
        )
    }
    assert "idx_tickets_parent" in indexes
    # A second migrate is a no-op.
    assert db.migrate(conn) == db.SCHEMA_VERSION
    conn.close()


def test_v3_database_is_brought_to_current(tmp_path):
    # A v3 database is a v4 database without control_verifications.
    old = _make_v4_database(tmp_path / "v3.db")
    old.execute("DROP TABLE control_verifications")
    old.execute("PRAGMA user_version = 3")
    old.close()

    conn = db.connect(tmp_path / "v3.db")
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert "control_verifications" in _tables(conn)
    assert {"pr_error", "pr_retry_count", "pr_next_attempt_at"} <= _columns(conn, "dispatches")
    assert conn.execute("SELECT COUNT(*) FROM tickets WHERE id = 'tk1'").fetchone()[0] == 1
    conn.close()


def test_newer_database_is_rejected(tmp_path):
    old = _make_v4_database(tmp_path / "future.db")
    old.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
    old.close()
    conn = db.connect(tmp_path / "future.db")
    with pytest.raises(RuntimeError, match="newer release"):
        db.migrate(conn)
    conn.close()


def test_unknown_older_version_is_rejected(tmp_path):
    old = _make_v4_database(tmp_path / "ancient.db")
    old.execute("PRAGMA user_version = 2")
    old.close()
    conn = db.connect(tmp_path / "ancient.db")
    with pytest.raises(RuntimeError, match="older release"):
        db.migrate(conn)
    conn.close()


def test_failed_migration_rolls_back_completely(tmp_path, monkeypatch):
    old = _make_v4_database(tmp_path / "failing.db")
    old.close()
    conn = db.connect(tmp_path / "failing.db")

    def boom(_conn: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("injected DDL failure")

    monkeypatch.setattr(db, "_apply_v5_dispatch_pr_retry", boom)
    with pytest.raises(sqlite3.OperationalError, match="injected DDL failure"):
        db.migrate(conn)
    # Nothing from the failed run survived: version, columns, step rows.
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
    assert "schema_migrations" not in _tables(conn)
    assert "pr_error" not in _columns(conn, "dispatches")
    # And the database still upgrades once the fault is gone.
    monkeypatch.undo()
    assert db.migrate(conn) == db.SCHEMA_VERSION
    conn.close()


def test_upgrade_backup_is_a_valid_prior_snapshot(tmp_path):
    old = _make_v4_database(tmp_path / "backed.db")
    old.close()
    conn = db.connect(tmp_path / "backed.db")
    db.migrate(conn, backup=True)
    backups = sorted(tmp_path.glob(f"backed.db.pre-v{db.SCHEMA_VERSION}-*.bak"))
    assert len(backups) == 1
    saved = sqlite3.connect(backups[0])
    assert saved.execute("PRAGMA user_version").fetchone()[0] == 4
    assert saved.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert saved.execute("SELECT COUNT(*) FROM dispatches").fetchone()[0] == 1
    saved.close()
    # A second upgrade attempt on the already-current database makes no new backup.
    db.migrate(conn, backup=True)
    assert len(sorted(tmp_path.glob(f"backed.db.pre-v{db.SCHEMA_VERSION}-*.bak"))) == 1
    conn.close()


def test_plain_sqlite_connection_migrates(tmp_path):
    """migrate() must not depend on the row factory or WAL pragmas of db.connect."""
    old = _make_v4_database(tmp_path / "plain.db")
    old.close()
    conn = sqlite3.connect(tmp_path / "plain.db")
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert conn.execute(
        "SELECT pr_error, pr_retry_count FROM dispatches WHERE id = 'd1'"
    ).fetchone() == ("", 0)
    conn.close()


def test_plain_connection_can_take_the_upgrade_backup(tmp_path):
    """The pre-upgrade backup must work on the same plain connections migrate() accepts."""
    old = _make_v4_database(tmp_path / "plain-backup.db")
    old.close()
    conn = sqlite3.connect(tmp_path / "plain-backup.db")
    assert db.migrate(conn, backup=True) == db.SCHEMA_VERSION
    backups = sorted(tmp_path.glob(f"plain-backup.db.pre-v{db.SCHEMA_VERSION}-*.bak"))
    assert len(backups) == 1
    saved = sqlite3.connect(backups[0])
    assert saved.execute("PRAGMA user_version").fetchone()[0] == 4
    assert saved.execute("SELECT COUNT(*) FROM dispatches").fetchone()[0] == 1
    saved.close()
    conn.close()


def test_creating_a_fresh_database_makes_no_upgrade_backup(tmp_path):
    # There is no prior state to roll back to; a pre-v6 copy of an empty file is noise.
    conn = db.connect(tmp_path / "fresh-backup.db")
    db.migrate(conn, backup=True)
    assert not list(tmp_path.glob(f"fresh-backup.db.pre-v{db.SCHEMA_VERSION}-*.bak"))
    conn.close()


class _BackupFailingConnection:
    """Enough of a connection for _backup_before_upgrade, with a failing backup()."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def execute(self, sql: str):
        assert sql == "PRAGMA database_list"
        return [(0, "main", str(self.path))]

    def backup(self, _dest: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("disk full (injected)")


def test_a_failed_upgrade_backup_leaves_no_partial_file(tmp_path):
    target_db = tmp_path / "partial.db"
    target_db.write_bytes(b"")
    with pytest.raises(sqlite3.OperationalError, match="injected"):
        db._backup_before_upgrade(_BackupFailingConnection(target_db), 4)
    assert not list(tmp_path.glob("partial.db.pre-v*.bak"))


def test_an_error_after_sqlite_rolled_back_keeps_its_message(tmp_path, monkeypatch):
    """A step that aborts the transaction itself must not be masked by ROLLBACK."""
    _make_v4_database(tmp_path / "aborted.db").close()
    conn = db.connect(tmp_path / "aborted.db")

    def abort(_conn: sqlite3.Connection) -> None:
        _conn.execute("ROLLBACK")
        raise RuntimeError("step aborted the transaction")

    monkeypatch.setattr(db, "_apply_v5_dispatch_pr_retry", abort)
    with pytest.raises(RuntimeError, match="step aborted the transaction"):
        db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 4
    conn.close()


def test_migration_records_step_detail(tmp_path):
    _make_v4_database(tmp_path / "detail.db").close()
    conn = db.connect(tmp_path / "detail.db")
    db.migrate(conn)
    row = conn.execute(
        "SELECT name, applied_at, detail FROM schema_migrations WHERE name = 'v5.dispatch_pr_retry'"
    ).fetchone()
    assert row is not None
    name, applied_at, detail = tuple(row)
    assert name == "v5.dispatch_pr_retry"
    assert applied_at > 0 and detail
    conn.close()


def test_v5_upgrade_preserves_rows_and_adds_v6_columns(tmp_path):
    old = _make_v5_database(tmp_path / "v5.db")
    before = old.execute("SELECT * FROM dispatches").fetchall()
    old.close()

    conn = db.connect(tmp_path / "v5.db")
    assert db.migrate(conn) == db.SCHEMA_VERSION
    after = conn.execute("SELECT * FROM dispatches").fetchall()
    assert len(before) == len(after) == 1
    v5_width = len(before[0])
    assert after[0][:v5_width] == before[0]
    assert tuple(after[0][v5_width:]) == ("", "", "{}")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    # The v6 artifacts are all in place after an upgrade, not only on a fresh database.
    assert {"thread_links", "thread_bindings", "routing_decisions"} <= _tables(conn)
    assert "client_message_id" in _columns(conn, "router_turns")
    conn.close()


def test_v5_upgrade_cleans_duplicates_before_creating_unique_indexes(tmp_path):
    _make_v5_database(tmp_path / "clean.db").close()
    conn = db.connect(tmp_path / "clean.db")
    db.migrate(conn)

    ready = dict(conn.execute("SELECT id, state FROM candidates").fetchall())
    assert ready == {"c1": "superseded", "c2": "ready"}
    assert conn.execute("SELECT current_candidate_id FROM tickets").fetchone()[0] == "c2"
    assert "subscriptions" not in _tables(conn)
    holder = conn.execute(
        "SELECT worker_id FROM thread_bindings"
        " WHERE thread_id = 'th1' AND work_kind = 'ticket' AND work_id = 'tk1'"
        "   AND mode = 'write' AND state = 'active'"
    ).fetchone()
    # The busy worker survives as the single live writer on the unified binding.
    assert holder["worker_id"] == "w1"
    actions = {
        str(row[0]) for row in conn.execute("SELECT action FROM audit").fetchall()
    }
    assert {"migration.candidate_superseded", "migration.subscription_released"} <= actions
    detail = conn.execute(
        "SELECT detail FROM schema_migrations WHERE name = 'v6.bindings_and_ledgers'"
    ).fetchone()[0]
    assert "superseded=1" in detail and "released=1" in detail
    # The indexes really exist after the cleanup.
    indexes = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
    }
    assert {
        "idx_candidates_one_ready",
        "idx_thread_bindings_one_active_write",
        "idx_thread_bindings_worker",
    } <= indexes
    conn.close()


def test_v5_upgrade_backfills_bindings_work_columns_and_decisions(tmp_path):
    _make_v5_database(tmp_path / "backfill.db").close()
    conn = db.connect(tmp_path / "backfill.db")
    db.migrate(conn)

    bindings = conn.execute(
        "SELECT thread_id, work_kind, work_id, mode, state FROM thread_bindings"
        " ORDER BY work_id"
    ).fetchall()
    assert tuple(tuple(row) for row in bindings) == (
        ("th1", "ticket", "tk1", "write", "active"),
        ("th1", "ticket", "tk2", "observe", "active"),
    )
    conflict = conn.execute(
        "SELECT detail FROM audit WHERE action = 'migration.binding_conflict'"
    ).fetchall()
    assert len(conflict) == 1
    detail = json.loads(conflict[0][0])
    assert (detail["work_id"], detail["kept_work_id"], detail["mode"]) == ("tk2", "tk1", "observe")
    trigger_work = dict(
        conn.execute("SELECT id, work_id FROM triggers").fetchall()
    )
    assert trigger_work == {"tr1": "tk1", "tr2": "tk1"}
    assert conn.execute("SELECT origin_trigger_id FROM tickets").fetchone()[0] == "tr1"
    audit_rows = conn.execute(
        "SELECT action, ticket_id, work_kind, work_id FROM audit ORDER BY id"
    ).fetchall()
    reviews = [row for row in audit_rows if row["action"] == "review"]
    assert len(reviews) == 2
    for _action, ticket_id, work_kind, work_id in reviews:
        assert ticket_id == "tk1" and work_kind == "ticket" and work_id == "tk1"
    # An unparseable detail stays empty rather than failing the upgrade.
    unparsed = next(row for row in audit_rows if row["action"] == "test")
    assert unparsed["ticket_id"] == ""
    decisions = conn.execute(
        "SELECT id, kind, decision, actor, version, candidate_id FROM authorization_decisions"
        " ORDER BY version"
    ).fetchall()
    assert [(row["decision"], row["actor"], row["version"]) for row in decisions] == [
        ("reject", "alice", 1),
        ("approve", "bob", 2),
    ]
    assert all(row["kind"] == "review" and row["candidate_id"] == "c1" for row in decisions)
    conn.close()


def test_v5_upgrade_is_idempotent(tmp_path):
    _make_v5_database(tmp_path / "v5-idem.db").close()
    conn = db.connect(tmp_path / "v5-idem.db")
    db.migrate(conn)
    steps = conn.execute("SELECT name FROM schema_migrations ORDER BY name").fetchall()
    snapshot = conn.execute("SELECT id, state FROM candidates ORDER BY id").fetchall()
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert conn.execute("SELECT name FROM schema_migrations ORDER BY name").fetchall() == steps
    assert conn.execute("SELECT id, state FROM candidates ORDER BY id").fetchall() == snapshot
    assert conn.execute("SELECT COUNT(*) FROM authorization_decisions").fetchone()[0] == 2
    conn.close()


def test_a_v6_failure_rolls_back_everything(tmp_path, monkeypatch):
    _make_v5_database(tmp_path / "v6-fail.db").close()
    conn = db.connect(tmp_path / "v6-fail.db")

    def boom(_conn: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("injected v6 failure")

    monkeypatch.setattr(db, "_apply_v6_bindings_and_ledgers", boom)
    with pytest.raises(sqlite3.OperationalError, match="injected v6 failure"):
        db.migrate(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    assert not ({"thread_links", "thread_bindings", "authorization_decisions",
                 "routing_decisions"} & _tables(conn))
    assert "event_type" not in _columns(conn, "triggers")
    # The v5 step ran in the same transaction and is rolled back with it.
    assert "schema_migrations" not in _tables(conn)
    monkeypatch.undo()
    assert db.migrate(conn) == db.SCHEMA_VERSION
    conn.close()


def test_plain_sqlite_connection_upgrades_v5(tmp_path):
    _make_v5_database(tmp_path / "v5-plain.db").close()
    conn = sqlite3.connect(tmp_path / "v5-plain.db")
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert "origin_trigger_id" in _columns(conn, "tickets")
    assert conn.execute("SELECT COUNT(*) FROM thread_bindings").fetchone()[0] == 2
    conn.close()


def _schema_shape(conn: sqlite3.Connection) -> dict:
    """Tables, column definitions and indexes, independent of column creation order."""
    tables = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    columns: dict[str, dict[str, tuple[str, int, object]]] = {}
    indexes: dict[str, tuple[str, int, int, tuple[str, ...]]] = {}
    for table in tables:
        columns[table] = {
            str(row[1]): (str(row[2]), int(row[3]), row[4])
            for row in conn.execute(f"PRAGMA table_info({table})")
        }
        for row in conn.execute(f"PRAGMA index_list({table})"):
            name = str(row[1])
            if name.startswith("sqlite_autoindex"):
                continue
            info = tuple(
                str(entry[2]) for entry in conn.execute(f"PRAGMA index_info({name})")
            )
            indexes[name] = (table, int(row[2]), int(row[4]), info)
    return {"tables": tables, "columns": columns, "indexes": indexes}


def test_fresh_and_upgraded_databases_converge(tmp_path):
    """A fresh baseline and every upgrade path must expose the same schema.

    ``SCHEMA`` is the fresh path and the version steps are the upgrade path; a column or
    index added to only one of them would leave one kind of deployment broken. Column
    order legitimately differs (ALTER appends), so the shape compares definitions, not
    positions.
    """
    fresh = db.connect(tmp_path / "shape-fresh.db")
    db.migrate(fresh)
    expected = _schema_shape(fresh)
    fresh.close()

    for version in (3, 4):
        old = _make_v4_database(tmp_path / f"shape-v{version}.db")
        old.execute(f"PRAGMA user_version = {version}")
        old.close()
        conn = db.connect(tmp_path / f"shape-v{version}.db")
        db.migrate(conn)
        assert _schema_shape(conn) == expected, f"v{version} upgrade diverges from fresh"
        conn.close()

    _make_v5_database(tmp_path / "shape-v5.db").close()
    conn = db.connect(tmp_path / "shape-v5.db")
    db.migrate(conn)
    assert _schema_shape(conn) == expected, "v5 upgrade diverges from fresh"
    conn.close()
