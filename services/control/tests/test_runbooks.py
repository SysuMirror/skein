"""Runbook versions: append-only drafts, one enabled version, rollback required."""

from __future__ import annotations

import time

import pytest

from skein import db
from skein.runbooks import (
    create_runbook,
    enable_version,
    enabled_version,
    get_runbook,
    list_runbooks,
    retire_version,
    save_version,
)

EXECUTE = {"name": "restart-api", "kind": "execute", "command": "systemctl restart api"}
ROLLBACK = {"name": "restore", "kind": "rollback", "command": "systemctl start api"}


@pytest.fixture()
def conn(tmp_path):
    connection = db.connect(tmp_path / "runbooks.db")
    db.migrate(connection)
    yield connection
    connection.close()


def _service(conn, service_id="svc", name="api"):
    now = time.time()
    conn.execute(
        "INSERT INTO services"
        " (id, name, owner, environment, deploy_ref, repo_target, health_check,"
        "  dependencies, created_at, updated_at)"
        " VALUES (?, ?, '', '', '', '', '', '[]', ?, ?)",
        (service_id, name, now, now),
    )


def test_versions_are_append_only_and_enable_is_unique(conn):
    _service(conn)
    runbook_id = create_runbook(conn, service_id="svc", environment="prod", title="Restart API")
    first = save_version(
        conn,
        runbook_id,
        preconditions=["process is up"],
        actions=[EXECUTE],
        rollback=[ROLLBACK],
        escalation="page the owner",
        observe_window_s=120,
        max_attempts=2,
    )
    assert first == 1
    assert enable_version(conn, runbook_id, first) == ""

    second = save_version(
        conn,
        runbook_id,
        preconditions=["still up"],
        actions=[{**EXECUTE, "name": "restart-api-v2"}],
        rollback=[ROLLBACK],
    )
    assert second == 2
    book = get_runbook(conn, runbook_id)
    assert book is not None
    assert [item["version"] for item in book["versions"]] == [1, 2]
    assert book["versions"][0]["state"] == "enabled"
    assert book["versions"][0]["actions"] == [EXECUTE]
    assert book["versions"][0]["preconditions"] == ["process is up"]
    assert book["versions"][0]["observe_window_s"] == 120
    assert book["versions"][0]["max_attempts"] == 2
    assert book["versions"][1]["state"] == "draft"
    assert book["versions"][1]["actions"][0]["name"] == "restart-api-v2"

    assert enable_version(conn, runbook_id, second) == ""
    book = get_runbook(conn, runbook_id)
    states = {item["version"]: item["state"] for item in book["versions"]}
    assert states == {1: "retired", 2: "enabled"}
    enabled = [item for item in book["versions"] if item["state"] == "enabled"]
    assert len(enabled) == 1


def test_enable_requires_a_rollback_action_and_known_ids(conn):
    _service(conn)
    runbook_id = create_runbook(conn, service_id="svc", environment="", title="No rollback")
    version = save_version(
        conn, runbook_id, preconditions=[], actions=[EXECUTE], rollback=[]
    )
    assert enable_version(conn, runbook_id, version) == "no_rollback_action"
    assert get_runbook(conn, runbook_id)["versions"][0]["state"] == "draft"
    assert enable_version(conn, "missing", 1) == "runbook_not_found"
    assert enable_version(conn, runbook_id, 9) == "version_not_found"
    assert retire_version(conn, runbook_id, 9) == "version_not_found"
    assert retire_version(conn, runbook_id, version) == ""
    assert get_runbook(conn, runbook_id)["versions"][0]["state"] == "retired"
    assert get_runbook(conn, "missing") is None


def test_enabled_version_prefers_the_exact_environment(conn):
    _service(conn, "svc", "api")
    _service(conn, "other", "other")
    exact = create_runbook(conn, service_id="svc", environment="prod", title="prod")
    fallback = create_runbook(conn, service_id="svc", environment="", title="any")
    other = create_runbook(conn, service_id="other", environment="prod", title="other")
    save_version(conn, exact, preconditions=["a"], actions=[EXECUTE], rollback=[ROLLBACK])
    save_version(conn, fallback, preconditions=["b"], actions=[EXECUTE], rollback=[ROLLBACK])
    save_version(conn, other, preconditions=["c"], actions=[EXECUTE], rollback=[ROLLBACK])
    assert enable_version(conn, exact, 1) == ""
    assert enable_version(conn, fallback, 1) == ""
    assert enable_version(conn, other, 1) == ""

    found = enabled_version(conn, service_id="svc", environment="prod")
    assert found is not None
    assert found["runbook_id"] == exact
    assert found["environment"] == "prod"
    assert found["preconditions"] == ["a"]
    assert found["rollback"][0]["name"] == "restore"

    assert enabled_version(conn, service_id="svc", environment="staging")["runbook_id"] == fallback
    assert enabled_version(conn, service_id="svc", environment="")["runbook_id"] == fallback
    assert enabled_version(conn, service_id="absent", environment="prod") is None

    listed = list_runbooks(conn, service_id="svc")
    assert {item["id"] for item in listed} == {exact, fallback}
    assert list_runbooks(conn, service_id="nobody") == []
    assert {item["id"] for item in list_runbooks(conn)} == {exact, fallback, other}


def test_save_version_rejects_a_missing_runbook(conn):
    with pytest.raises(ValueError, match="runbook_not_found"):
        save_version(conn, "missing", preconditions=[], actions=[], rollback=[])
