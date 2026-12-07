"""Schema migration tests: fresh baseline, frozen-fixture upgrades, rollback, backup.

The frozen fixtures under ``fixtures/`` are the DDL of each released schema, taken from
that release's ``db.py`` — an upgrade test starts from the real old shape, never from
"current schema minus a dropped table".
"""

from __future__ import annotations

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
    assert steps == {"v5.dispatch_pr_retry"}
    # The pending-PR partial index exists on the fresh baseline too.
    indexes = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'dispatches'"
        )
    }
    assert "idx_dispatches_pr_pending" in indexes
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
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 1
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
    backups = sorted(tmp_path.glob("backed.db.pre-v5-*.bak"))
    assert len(backups) == 1
    saved = sqlite3.connect(backups[0])
    assert saved.execute("PRAGMA user_version").fetchone()[0] == 4
    assert saved.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert saved.execute("SELECT COUNT(*) FROM dispatches").fetchone()[0] == 1
    saved.close()
    # A second upgrade attempt on the already-current database makes no new backup.
    db.migrate(conn, backup=True)
    assert len(sorted(tmp_path.glob("backed.db.pre-v5-*.bak"))) == 1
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
    backups = sorted(tmp_path.glob("plain-backup.db.pre-v5-*.bak"))
    assert len(backups) == 1
    saved = sqlite3.connect(backups[0])
    assert saved.execute("PRAGMA user_version").fetchone()[0] == 4
    assert saved.execute("SELECT COUNT(*) FROM dispatches").fetchone()[0] == 1
    saved.close()
    conn.close()


def test_creating_a_fresh_database_makes_no_upgrade_backup(tmp_path):
    # There is no prior state to roll back to; a pre-v5 copy of an empty file is noise.
    conn = db.connect(tmp_path / "fresh-backup.db")
    db.migrate(conn, backup=True)
    assert not list(tmp_path.glob("fresh-backup.db.pre-v5-*.bak"))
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
    assert not list(tmp_path.glob("partial.db.pre-v5-*.bak"))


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
