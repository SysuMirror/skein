"""Database connections for the control plane.

SQLite (the default, and the only backend used by the unit tests) is opened directly by
``sqlite3``. When ``SKEIN_MYSQL_HOST`` is configured, a small compatibility connection
runs the existing SQL against MySQL through PyMySQL: ``?`` placeholders are rewritten,
SQLite-specific clauses are translated, table names are scoped with a per-database prefix,
and rows expose the same mapping/positional interface as ``sqlite3.Row``.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from types import TracebackType
from typing import Any

from skein.redact import redact_text

AGENT_TABLES = (
    "agent_meta",
    "project_sessions",
    "threads",
    "thread_sessions",
    "messages",
    "events",
    "works",
    "work_projects",
    "work_plan_approval",
    "worker_sessions",
    "subscriptions",
    "session_inbox",
    "reports",
    "submissions",
    "submission_targets",
    "memories",
    "decisions",
    "turns",
    "watchdog_findings",
)

HUB_TABLES = ("registry", "audit")


class IntegrityError(Exception):
    """A uniqueness / constraint violation, independent of the backend driver."""


class Row:
    """Read-only row with sqlite3.Row-like indexing by name and position."""

    __slots__ = ("_index", "_keys", "_values")

    def __init__(self, keys: Sequence[str], values: Sequence[Any]) -> None:
        self._keys = tuple(str(key) for key in keys)
        self._values = tuple(values)
        self._index = {key: index for index, key in enumerate(self._keys)}

    def keys(self) -> list[str]:
        return list(self._keys)

    def __getitem__(self, key: int | slice | str) -> Any:
        if isinstance(key, str):
            try:
                return self._values[self._index[key]]
            except KeyError as exc:
                raise IndexError(key) from exc
        return self._values[key]

    def __iter__(self) -> Iterator[Any]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __contains__(self, key: object) -> bool:
        return key in self._index

    def __repr__(self) -> str:
        return f"Row({dict(zip(self._keys, self._values))!r})"


class MySQLColumn:
    """Column definition in the small schema DSL used by the MySQL builders."""

    def __init__(self, name: str, sql: str) -> None:
        self.name = name
        self.sql = sql


def _mysql_column_sql(column: MySQLColumn) -> str:
    return f"  `{column.name}` {column.sql}"


def _mysql_table(prefix: str, table: str, columns: list[MySQLColumn], extra: list[str]) -> str:
    lines = [
        "  `rowid` BIGINT NOT NULL AUTO_INCREMENT",
        *[_mysql_column_sql(column) for column in columns],
        "  PRIMARY KEY (`rowid`)",
        *[f"  {item}" for item in extra],
    ]
    return (
        f"CREATE TABLE IF NOT EXISTS `{prefix}{table}` (\n"
        + ",\n".join(lines)
        + "\n) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;"
    )


_TEXT = "LONGTEXT NOT NULL DEFAULT ('')"
_VARCHAR = "VARCHAR(255) NOT NULL DEFAULT ''"
_ID = "VARCHAR(80) NOT NULL DEFAULT ''"
_SHORT = "VARCHAR(64) NOT NULL DEFAULT ''"
_STATUS = "VARCHAR(24) NOT NULL DEFAULT ''"
_TIME = "DOUBLE NOT NULL DEFAULT 0"
_NULL_TIME = "DOUBLE NULL"


def agent_mysql_schema(prefix: str) -> str:
    """MySQL dialect of AgentStore's fresh schema v2 (table names prefixed)."""
    statements = [
        _mysql_table(
            prefix,
            "agent_meta",
            [
                MySQLColumn("key", "VARCHAR(191) NOT NULL"),
                MySQLColumn("value", _TEXT),
            ],
            ["UNIQUE KEY `uk_agent_meta_key` (`key`)"],
        ),
        _mysql_table(
            prefix,
            "project_sessions",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("code", "VARCHAR(64) NOT NULL DEFAULT ''"),
                MySQLColumn("title", _VARCHAR),
                MySQLColumn("goal", _TEXT),
                MySQLColumn("summary", _TEXT),
                MySQLColumn("summary_upto_at", _TIME),
                MySQLColumn("status", "VARCHAR(16) NOT NULL DEFAULT 'active'"),
                MySQLColumn("created_at", _TIME),
                MySQLColumn("updated_at", _TIME),
                MySQLColumn("last_active_at", _TIME),
            ],
            [
                "UNIQUE KEY `uk_project_sessions_id` (`id`)",
                "UNIQUE KEY `uk_project_sessions_code` (`code`)",
            ],
        ),
        _mysql_table(
            prefix,
            "threads",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("channel", _SHORT),
                MySQLColumn("external_key", _VARCHAR),
                MySQLColumn("title", _VARCHAR),
                MySQLColumn("summary", _TEXT),
                MySQLColumn("summary_upto_message_id", _ID),
                MySQLColumn("archived_at", _NULL_TIME),
                MySQLColumn("created_at", _TIME),
                MySQLColumn("updated_at", _TIME),
                MySQLColumn("last_message_at", _TIME),
            ],
            [
                "UNIQUE KEY `uk_threads_id` (`id`)",
                "UNIQUE KEY `uk_threads_channel_key` (`channel`, `external_key`)",
                "KEY `idx_threads_last_message` (`last_message_at`)",
            ],
        ),
        _mysql_table(
            prefix,
            "thread_sessions",
            [
                MySQLColumn("thread_id", _ID),
                MySQLColumn("session_id", _ID),
                MySQLColumn("created_at", _TIME),
            ],
            [
                "UNIQUE KEY `uk_thread_sessions_pair` (`thread_id`, `session_id`)",
                "KEY `idx_thread_sessions_session` (`session_id`, `thread_id`)",
            ],
        ),
        _mysql_table(
            prefix,
            "messages",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("thread_id", _ID),
                MySQLColumn("role", _STATUS),
                MySQLColumn("author", _VARCHAR),
                MySQLColumn("content", _TEXT),
                MySQLColumn("channel", _VARCHAR),
                MySQLColumn("event_id", _ID),
                MySQLColumn("created_at", _TIME),
            ],
            [
                "UNIQUE KEY `uk_messages_id` (`id`)",
                "KEY `idx_messages_thread` (`thread_id`, `created_at`)",
                "KEY `idx_messages_event` (`event_id`)",
            ],
        ),
        _mysql_table(
            prefix,
            "events",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("source", _SHORT),
                MySQLColumn("external_id", _VARCHAR),
                MySQLColumn("type", _STATUS),
                MySQLColumn("thread_id", _ID),
                MySQLColumn("actor", _VARCHAR),
                MySQLColumn("text", _TEXT),
                MySQLColumn("payload", _TEXT),
                MySQLColumn("status", _STATUS),
                MySQLColumn("attempts", "INT NOT NULL DEFAULT 0"),
                MySQLColumn("available_at", _TIME),
                MySQLColumn("batch_id", _ID),
                MySQLColumn("created_at", _TIME),
                MySQLColumn("updated_at", _TIME),
                MySQLColumn("processed_at", _NULL_TIME),
            ],
            [
                "UNIQUE KEY `uk_events_id` (`id`)",
                "UNIQUE KEY `uk_events_source_external` (`source`, `external_id`)",
                "KEY `idx_events_pending` (`status`, `available_at`)",
                "KEY `idx_events_thread` (`thread_id`, `created_at`)",
            ],
        ),
        _mysql_table(
            prefix,
            "works",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("code", _SHORT),
                MySQLColumn("session_id", _ID),
                MySQLColumn("thread_id", _ID),
                MySQLColumn("title", _VARCHAR),
                MySQLColumn("summary", _TEXT),
                MySQLColumn("status", _STATUS),
                MySQLColumn("acceptance", _TEXT),
                MySQLColumn("scope", _TEXT),
                MySQLColumn("plan_first", "TINYINT NOT NULL DEFAULT 0"),
                MySQLColumn("origin_event_id", _ID),
                MySQLColumn("created_at", _TIME),
                MySQLColumn("updated_at", _TIME),
            ],
            [
                "UNIQUE KEY `uk_works_id` (`id`)",
                "UNIQUE KEY `uk_works_code` (`code`)",
                "KEY `idx_works_status` (`status`, `updated_at`)",
                "KEY `idx_works_session` (`session_id`, `status`)",
                "KEY `idx_works_thread` (`thread_id`, `updated_at`)",
            ],
        ),
        _mysql_table(
            prefix,
            "work_projects",
            [
                MySQLColumn("work_id", _ID),
                MySQLColumn("project", "VARCHAR(64) NOT NULL DEFAULT ''"),
                MySQLColumn("repository", _VARCHAR),
                MySQLColumn("created_at", _TIME),
            ],
            [
                "UNIQUE KEY `uk_work_projects_work` (`work_id`)",
                "KEY `idx_work_projects_project` (`project`)",
            ],
        ),
        _mysql_table(
            prefix,
            "work_plan_approval",
            [
                MySQLColumn("work_id", _ID),
                MySQLColumn("approver", "VARCHAR(16) NOT NULL DEFAULT 'router'"),
                MySQLColumn("created_at", _TIME),
            ],
            ["UNIQUE KEY `uk_work_plan_approval_work` (`work_id`)"],
        ),
        _mysql_table(
            prefix,
            "worker_sessions",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("work_id", _ID),
                MySQLColumn("status", _STATUS),
                MySQLColumn("branch", _VARCHAR),
                MySQLColumn("head_sha", _SHORT),
                MySQLColumn("summary", _TEXT),
                MySQLColumn("created_at", _TIME),
                MySQLColumn("updated_at", _TIME),
                MySQLColumn(
                    "live_work_id",
                    "VARCHAR(80) GENERATED ALWAYS AS "
                    "(IF(`status` IN ('active', 'waiting', 'submitted'), `work_id`, NULL)) STORED",
                ),
            ],
            [
                "UNIQUE KEY `uk_worker_sessions_id` (`id`)",
                "UNIQUE KEY `idx_worker_sessions_live` (`live_work_id`)",
                "KEY `idx_worker_history` (`work_id`, `created_at`)",
            ],
        ),
        _mysql_table(
            prefix,
            "subscriptions",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("thread_id", _ID),
                MySQLColumn("session_id", _ID),
                MySQLColumn("status", _STATUS),
                MySQLColumn("created_at", _TIME),
                MySQLColumn("updated_at", _TIME),
                MySQLColumn(
                    "active_pair",
                    "VARCHAR(170) GENERATED ALWAYS AS "
                    "(IF(`status` = 'active', CONCAT(`thread_id`, ':', `session_id`), NULL)) STORED",
                ),
            ],
            [
                "UNIQUE KEY `uk_subscriptions_id` (`id`)",
                "UNIQUE KEY `idx_subscriptions_active` (`active_pair`)",
            ],
        ),
        _mysql_table(
            prefix,
            "session_inbox",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("session_id", _ID),
                MySQLColumn("source_event_id", _ID),
                MySQLColumn("kind", _STATUS),
                MySQLColumn("text", _TEXT),
                MySQLColumn("created_at", _TIME),
                MySQLColumn("delivered_at", _NULL_TIME),
            ],
            [
                "UNIQUE KEY `uk_session_inbox_id` (`id`)",
                "KEY `idx_session_inbox` (`session_id`, `created_at`)",
            ],
        ),
        _mysql_table(
            prefix,
            "reports",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("work_id", _ID),
                MySQLColumn("session_id", _ID),
                MySQLColumn("kind", _STATUS),
                MySQLColumn("summary", _TEXT),
                MySQLColumn("proposal", _TEXT),
                MySQLColumn("status", _STATUS),
                MySQLColumn("decision", _STATUS),
                MySQLColumn("decision_note", _TEXT),
                MySQLColumn("decided_by", _VARCHAR),
                MySQLColumn("decided_at", _NULL_TIME),
                MySQLColumn("created_at", _TIME),
                MySQLColumn("updated_at", _TIME),
                MySQLColumn(
                    "open_plan_work",
                    "VARCHAR(80) GENERATED ALWAYS AS "
                    "(IF(`kind` = 'plan' AND `status` = 'open', `work_id`, NULL)) STORED",
                ),
            ],
            [
                "UNIQUE KEY `uk_reports_id` (`id`)",
                "UNIQUE KEY `idx_reports_open_plan` (`open_plan_work`)",
            ],
        ),
        _mysql_table(
            prefix,
            "submissions",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("work_id", _ID),
                MySQLColumn("session_id", _ID),
                MySQLColumn("branch", _VARCHAR),
                MySQLColumn("head_sha", _SHORT),
                MySQLColumn("base_sha", _SHORT),
                MySQLColumn("changed_files", _TEXT),
                MySQLColumn("verification", _TEXT),
                MySQLColumn("scope_check", _TEXT),
                MySQLColumn("architecture", _TEXT),
                MySQLColumn("summary", _TEXT),
                MySQLColumn("status", _STATUS),
                MySQLColumn("reviewed_by", _VARCHAR),
                MySQLColumn("review_note", _TEXT),
                MySQLColumn("review_override", "TINYINT NOT NULL DEFAULT 0"),
                MySQLColumn("reviewed_at", _NULL_TIME),
                MySQLColumn("created_at", _TIME),
                MySQLColumn("updated_at", _TIME),
                MySQLColumn(
                    "pending_work",
                    "VARCHAR(80) GENERATED ALWAYS AS "
                    "(IF(`status` = 'pending', `work_id`, NULL)) STORED",
                ),
            ],
            [
                "UNIQUE KEY `uk_submissions_id` (`id`)",
                "UNIQUE KEY `idx_submissions_pending` (`pending_work`)",
            ],
        ),
        _mysql_table(
            prefix,
            "submission_targets",
            [
                MySQLColumn("submission_id", _ID),
                MySQLColumn("project", "VARCHAR(64) NOT NULL DEFAULT ''"),
                MySQLColumn("repository", _VARCHAR),
                MySQLColumn("delivery_required", "TINYINT NOT NULL DEFAULT 0"),
                MySQLColumn("delivery_command", _TEXT),
                MySQLColumn("created_at", _TIME),
            ],
            ["UNIQUE KEY `uk_submission_targets_sub` (`submission_id`)"],
        ),
        _mysql_table(
            prefix,
            "memories",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("scope", "VARCHAR(16) NOT NULL DEFAULT 'global'"),
                MySQLColumn("scope_id", _ID),
                MySQLColumn("content", _TEXT),
                MySQLColumn("tags", _TEXT),
                MySQLColumn("source", _VARCHAR),
                MySQLColumn("created_by", _VARCHAR),
                MySQLColumn("pinned", "TINYINT NOT NULL DEFAULT 0"),
                MySQLColumn("created_at", _TIME),
                MySQLColumn("updated_at", _TIME),
            ],
            [
                "UNIQUE KEY `uk_memories_id` (`id`)",
                "KEY `idx_memories_scope` (`scope`, `scope_id`)",
            ],
        ),
        _mysql_table(
            prefix,
            "decisions",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("turn_id", _ID),
                MySQLColumn("event_id", _ID),
                MySQLColumn("work_id", _ID),
                MySQLColumn("session_id", _ID),
                MySQLColumn("report_id", _ID),
                MySQLColumn("actor", _VARCHAR),
                MySQLColumn("action", _SHORT),
                MySQLColumn("args", _TEXT),
                MySQLColumn("result", _TEXT),
                MySQLColumn("created_at", _TIME),
            ],
            [
                "UNIQUE KEY `uk_decisions_id` (`id`)",
                "KEY `idx_decisions_work` (`work_id`, `created_at`)",
            ],
        ),
        _mysql_table(
            prefix,
            "turns",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("batch_id", _ID),
                MySQLColumn("event_ids", _TEXT),
                MySQLColumn("model", _VARCHAR),
                MySQLColumn("status", _STATUS),
                MySQLColumn("prompt_tokens", "INT NOT NULL DEFAULT 0"),
                MySQLColumn("completion_tokens", "INT NOT NULL DEFAULT 0"),
                MySQLColumn("error", _TEXT),
                MySQLColumn("created_at", _TIME),
                MySQLColumn("finished_at", _NULL_TIME),
            ],
            ["UNIQUE KEY `uk_turns_id` (`id`)"],
        ),
        _mysql_table(
            prefix,
            "watchdog_findings",
            [
                MySQLColumn("id", _ID),
                MySQLColumn("key", "VARCHAR(191) NOT NULL DEFAULT ''"),
                MySQLColumn("severity", _STATUS),
                MySQLColumn("status", _STATUS),
                MySQLColumn("summary", _TEXT),
                MySQLColumn("detail", _TEXT),
                MySQLColumn("created_at", _TIME),
                MySQLColumn("updated_at", _TIME),
                MySQLColumn("resolved_at", _NULL_TIME),
            ],
            [
                "UNIQUE KEY `uk_watchdog_findings_id` (`id`)",
                "UNIQUE KEY `uk_watchdog_findings_key` (`key`)",
            ],
        ),
    ]
    return "\n".join(statements)


def hub_mysql_schema(prefix: str = "hub_") -> str:
    return "\n".join(
        [
            _mysql_table(
                prefix,
                "registry",
                [
                    MySQLColumn("id", "VARCHAR(80) NOT NULL"),
                    MySQLColumn("repo", "VARCHAR(255) NOT NULL"),
                    MySQLColumn("data", _TEXT),
                ],
                [
                    "UNIQUE KEY `uk_hub_registry_id` (`id`)",
                    "UNIQUE KEY `uk_hub_registry_repo` (`repo`)",
                ],
            ),
            _mysql_table(
                prefix,
                "audit",
                [
                    MySQLColumn("at", "BIGINT NOT NULL DEFAULT 0"),
                    MySQLColumn("actor", _VARCHAR),
                    MySQLColumn("project", "VARCHAR(80) NOT NULL DEFAULT ''"),
                    MySQLColumn("action", "VARCHAR(160) NOT NULL DEFAULT ''"),
                ],
                [],
            ),
        ]
    )


_TABLE_REF = re.compile(r"\b(FROM|JOIN|INTO|UPDATE)\s+([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)
_UPSERT = re.compile(
    r"ON\s+CONFLICT\s*\(([^)]+)\)\s+DO\s+UPDATE\s+SET\s+"
    r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*excluded\.([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)


def _quote_identifiers(sql: str, names: tuple[str, ...]) -> str:
    """Backtick reserved lowercase identifiers outside single-quoted literals."""
    out: list[str] = []
    i = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "'":
            j = i + 1
            while j < len(sql):
                if sql[j] == "'":
                    if j + 1 < len(sql) and sql[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            out.append(sql[i:j])
            i = j
            continue
        if ch == "`":
            j = sql.find("`", i + 1)
            j = len(sql) if j < 0 else j + 1
            out.append(sql[i:j])
            i = j
            continue
        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < len(sql) and (sql[j].isalnum() or sql[j] == "_"):
                j += 1
            word = sql[i:j]
            if word in names:
                out.append("`" + word + "`")
            else:
                out.append(word)
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _translate_sql(sql: str, params: Sequence[Any] | None, tables: dict[str, str]) -> tuple[str, Any]:
    text = sql.strip()
    upper = text.upper()
    if upper.startswith("BEGIN IMMEDIATE"):
        text = "START TRANSACTION" + text[len("BEGIN IMMEDIATE") :]
    elif upper.startswith("BEGIN"):
        text = "START TRANSACTION" + text[len("BEGIN") :]
    text = re.sub(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT IGNORE INTO", text, flags=re.IGNORECASE)
    text = re.sub(r"\bINSERT\s+OR\s+REPLACE\s+INTO\b", "REPLACE INTO", text, flags=re.IGNORECASE)
    text = _UPSERT.sub(
        lambda m: f"ON DUPLICATE KEY UPDATE {m.group(2)} = VALUES({m.group(3)})",
        text,
    )
    text = _TABLE_REF.sub(
        lambda m: m.group(0)
        if m.group(2).lower() not in tables
        else f"{m.group(1)} {tables[m.group(2).lower()]}",
        text,
    )
    text = _quote_identifiers(text, ("key", "value", "at"))
    has_params = params is not None and len(params) > 0
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "'":
            j = i + 1
            while j < len(text):
                if text[j] == "'":
                    if j + 1 < len(text) and text[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            quoted = text[i:j]
            if has_params:
                quoted = quoted.replace("%", "%%")
            out.append(quoted)
            i = j
            continue
        if ch == "?":
            out.append("%s")
        elif ch == "%" and has_params:
            out.append("%%")
        else:
            out.append(ch)
        i += 1
    query = "".join(out)
    args: Any = None
    if params is not None and len(params) > 0:
        args = tuple(params)
    return query, args


class MySQLCursor:
    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor
        self._keys = [str(desc[0]) for desc in (cursor.description or [])]

    @property
    def rowcount(self) -> int:
        return int(self._cursor.rowcount)

    def _wrap(self, values: Sequence[Any]) -> Row:
        return Row(self._keys, values)

    def fetchone(self) -> Row | None:
        row = self._cursor.fetchone()
        return self._wrap(row) if row is not None else None

    def fetchall(self) -> list[Row]:
        return [self._wrap(row) for row in self._cursor.fetchall()]

    def __iter__(self) -> Iterator[Row]:
        while True:
            row = self.fetchone()
            if row is None:
                return
            yield row


class MySQLConnection:
    """PyMySQL connection with the sqlite3.Connection surface used by Skein."""

    dialect = "mysql"

    def __init__(
        self,
        *,
        host: str,
        port: int,
        user: str,
        password: str,
        database: str,
        tables: Sequence[str],
        prefix: str = "",
    ) -> None:
        try:
            import pymysql
            from pymysql.constants import CLIENT
        except ImportError as exc:  # pragma: no cover - exercised only without optional dep
            raise RuntimeError(
                "PyMySQL is required when SKEIN_MYSQL_HOST is configured; install pymysql"
            ) from exc
        self._pymysql = pymysql
        self._client_flag = CLIENT.FOUND_ROWS
        self._conn = pymysql.connect(
            host=host,
            port=int(port),
            user=user,
            password=password,
            database=database,
            charset="utf8mb4",
            autocommit=True,
            ssl={"check_hostname": False},
            connect_timeout=10,
            read_timeout=60,
            write_timeout=60,
            client_flag=CLIENT.FOUND_ROWS,
        )
        self._config = {
            "host": host,
            "port": int(port),
            "user": user,
            "password": password,
            "database": database,
        }
        self._tables = {name.lower(): f"{prefix}{name}" for name in tables}
        self._prefix = prefix
        self._lock = threading.RLock()
        self._in_transaction = False

    @property
    def in_transaction(self) -> bool:
        return self._in_transaction

    def table_exists(self, name: str) -> bool:
        table = self._tables.get(name.lower(), f"{self._prefix}{name}")
        cursor = self.execute(
            "SELECT 1 FROM information_schema.tables"
            " WHERE table_schema = DATABASE() AND table_name = ?",
            (table,),
        )
        return cursor.fetchone() is not None

    def _reconnect(self) -> None:
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001, S110
            pass
        self._conn = self._pymysql.connect(
            **self._config,
            charset="utf8mb4",
            autocommit=True,
            ssl={"check_hostname": False},
            connect_timeout=10,
            read_timeout=60,
            write_timeout=60,
            client_flag=self._client_flag,
        )
        self._in_transaction = False

    def execute(self, sql: str, params: Sequence[Any] | None = None) -> MySQLCursor:
        with self._lock:
            query, args = _translate_sql(sql, params, self._tables)
            start = query.lstrip().upper()
            for attempt in range(2):
                cursor = self._conn.cursor()
                try:
                    if args is None:
                        cursor.execute(query)
                    else:
                        cursor.execute(query, args)
                    break
                except self._pymysql.err.IntegrityError as exc:
                    raise IntegrityError(redact_text(str(exc))) from exc
                except self._pymysql.err.OperationalError as exc:
                    if attempt == 0 and not self._in_transaction and exc.args and exc.args[0] in (2006, 2013):
                        self._reconnect()
                        continue
                    raise
            if start.startswith(("START TRANSACTION", "BEGIN")):
                self._in_transaction = True
            elif start.startswith(("COMMIT", "ROLLBACK")):
                self._in_transaction = False
            return MySQLCursor(cursor)

    def executescript(self, script: str) -> None:
        with self._lock:
            for statement in script.split(";"):
                if statement.strip():
                    self.execute(statement)

    def commit(self) -> None:
        self.execute("COMMIT")

    def rollback(self) -> None:
        self.execute("ROLLBACK")

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except self._pymysql.err.Error:
                pass

    def __enter__(self) -> MySQLConnection:  # noqa: PYI034
        self.execute("START TRANSACTION")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()


def open_mysql(
    *,
    host: str,
    port: int,
    user: str,
    password: str,
    database: str,
    tables: Sequence[str],
    prefix: str = "",
) -> MySQLConnection:
    return MySQLConnection(
        host=host,
        port=port,
        user=user,
        password=password,
        database=database,
        tables=tables,
        prefix=prefix,
    )


def register_sqlite_functions(conn: sqlite3.Connection) -> None:
    """SQLite helpers so one SQL expression works on both backends."""

    def concat(*parts: Any) -> str:
        return "".join("" if part is None else str(part) for part in parts)

    conn.create_function("CONCAT", -1, concat)
