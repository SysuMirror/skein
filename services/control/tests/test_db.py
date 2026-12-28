"""Offline tests for the database compatibility layer and MySQL configuration."""

from __future__ import annotations

import sqlite3

import pytest

from skein.config import Config
from skein.db import (
    AGENT_TABLES,
    HUB_TABLES,
    Row,
    _translate_sql,
    agent_mysql_schema,
    hub_mysql_schema,
    register_sqlite_functions,
)


def _tables(prefix: str = "p_ab_") -> dict[str, str]:
    return {name: prefix + name for name in AGENT_TABLES}


def test_mysql_configuration_parses_and_validates():
    cfg = Config.from_env(
        {
            "SKEIN_MYSQL_HOST": " mysql.internal ",
            "SKEIN_MYSQL_PORT": "3307",
            "SKEIN_MYSQL_DATABASE": "skein_db",
            "SKEIN_MYSQL_USER": "skein",
            "SKEIN_MYSQL_PASSWORD": "secret",
        }
    )
    assert cfg.mysql_host == "mysql.internal"
    assert cfg.mysql_port == 3307
    assert cfg.mysql_database == "skein_db"
    assert cfg.mysql_user == "skein"
    assert cfg.mysql_password == "secret"
    assert Config.from_env({}).mysql_host == ""
    with pytest.raises(ValueError, match="SKEIN_MYSQL_PORT"):
        Config.from_env({"SKEIN_MYSQL_PORT": "70000"})
    with pytest.raises(ValueError, match="SKEIN_MYSQL_DATABASE"):
        Config.from_env({"SKEIN_MYSQL_HOST": "db"})
    with pytest.raises(ValueError, match="SKEIN_MYSQL_USER"):
        Config.from_env({"SKEIN_MYSQL_HOST": "db", "SKEIN_MYSQL_DATABASE": "d"})


def test_sql_translation_rewrites_placeholders_prefixes_and_literals():
    tables = _tables()
    query, args = _translate_sql(
        "SELECT key, value FROM messages WHERE thread_id = ? AND key LIKE 'd:%'",
        ("th_1",),
        tables,
    )
    assert "FROM p_ab_messages" in query
    assert "`key`" in query and "`value`" in query
    assert "thread_id = %s" in query
    assert "LIKE 'd:%%'" in query
    assert args == ("th_1",)
    query, args = _translate_sql("SELECT '100%' FROM works WHERE code = ?", ("W-1",), tables)
    assert "'100%%'" in query and "FROM p_ab_works" in query and args == ("W-1",)
    query, args = _translate_sql("SELECT 1 FROM works", None, tables)
    assert query == "SELECT 1 FROM p_ab_works" and args is None


def test_sql_translation_handles_sqlite_inserts_and_upserts():
    tables = _tables()
    query, _ = _translate_sql(
        "INSERT OR IGNORE INTO thread_sessions (thread_id, session_id, created_at)"
        " VALUES (?, ?, ?)",
        ("t", "s", 1.0),
        tables,
    )
    assert query.startswith("INSERT IGNORE INTO p_ab_thread_sessions")
    query, _ = _translate_sql(
        "INSERT OR REPLACE INTO agent_meta (key, value) VALUES (?, ?)",
        ("k", "v"),
        tables,
    )
    assert query.startswith("REPLACE INTO p_ab_agent_meta")
    query, _ = _translate_sql(
        "INSERT INTO agent_meta (key, value) VALUES ('schema_version', ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        ("2",),
        tables,
    )
    assert "ON DUPLICATE KEY UPDATE `value` = VALUES(`value`)" in query
    query, _ = _translate_sql(
        "BEGIN IMMEDIATE", None, tables
    )
    assert query == "START TRANSACTION"


def test_mysql_schemas_cover_every_table_and_prefix():
    agent = agent_mysql_schema("p_ab_")
    for name in AGENT_TABLES:
        assert f"CREATE TABLE IF NOT EXISTS `p_ab_{name}`" in agent
    assert "idx_worker_sessions_live" in agent
    assert "idx_subscriptions_active" in agent
    assert "idx_reports_open_plan" in agent
    assert "idx_submissions_pending" in agent
    assert "GENERATED ALWAYS AS" in agent
    hub = hub_mysql_schema("hub_")
    for name in HUB_TABLES:
        assert f"CREATE TABLE IF NOT EXISTS `hub_{name}`" in hub


def test_row_supports_name_position_and_dict_conversion():
    row = Row(["id", "name"], ("a", 2))
    assert row["id"] == "a" and row[1] == 2
    assert list(row) == ["a", 2]
    assert dict(row) == {"id": "a", "name": 2}
    assert row.keys() == ["id", "name"]
    assert "name" in row and "missing" not in row
    with pytest.raises(IndexError):
        _ = row["missing"]


def test_sqlite_concat_helper_matches_mysql_concat():
    conn = sqlite3.connect(":memory:")
    register_sqlite_functions(conn)
    assert conn.execute("SELECT CONCAT('a', NULL, 2)").fetchone()[0] == "a2"
    conn.close()
