"""Failure-injection tests for the atomic initial result transaction.

The initial result used to autocommit the terminal dispatch before its receipt, ticket and
worker writes. A fault between those writes made a replay ACK a terminal dispatch and left
the ticket running forever. These tests abort the verification insert once the dispatch
write has happened: the abort must roll the whole outcome back, and replaying the same
result through the hub after the fault is removed must converge on one receipt. They also
pin the rule that an ignored ticket state produces no external effect.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest
from channel_helpers import FIRST_RESULT, FakePR, FakeWS, dispatched, register, worker_row

from skein import db
from skein.channel import ChannelHub
from skein.node_tokens import NodeTokenStore

NODE_ID = "n1"
NODE_TOKEN = "node-token"

FAILURE = {
    "ok": False,
    "summary": "agent failed",
    "head_sha": "abc1234",
    "verification": {
        "state": "error",
        "command": "python -m pytest -q",
        "exit_code": 1,
        "log_tail": "boom",
        "head_sha": "abc1234",
    },
}


@pytest.fixture()
def rig(tmp_path):
    conn = db.connect(tmp_path / "result.db")
    db.migrate(conn)
    tokens = NodeTokenStore(conn)
    tokens.declare(NODE_ID, NODE_TOKEN)
    yield conn, tokens
    conn.close()


def connect(hub_conn, tokens, ws, *, retain=True, pr=None):
    hub = ChannelHub(
        hub_conn,
        tokens,
        {"app": "/srv/app"},
        pr_service=pr,
        retain_workers=retain,
    )
    assert register(hub, ws) == NODE_ID
    return hub


def start_dispatch(conn, hub, ws, external_id="event-1"):
    ticket_id, result = dispatched(conn, hub, ws, external_id)
    hub._on_ack({"t": "ack"}, worker_row(conn, result["worker_id"]))
    return ticket_id, result


def apply_result(conn, hub, worker_id, result):
    asyncio.run(
        hub._on_result(
            {"t": "result", "worker_id": worker_id, "result": result},
            worker_row(conn, worker_id),
        )
    )


def inject_verification_fault(conn):
    """Abort the receipt insert after the dispatch write in the same transaction."""
    conn.execute(
        "CREATE TRIGGER fail_verification BEFORE INSERT ON verifications"
        " BEGIN SELECT RAISE(ABORT, 'injected verification fault'); END"
    )


def clear_verification_fault(conn):
    conn.execute("DROP TRIGGER fail_verification")


def dispatch_row(conn, dispatch_id):
    return conn.execute("SELECT * FROM dispatches WHERE id = ?", (dispatch_id,)).fetchone()


def ticket_row(conn, ticket_id):
    return conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()


def verifications(conn, ticket_id):
    return conn.execute(
        "SELECT * FROM verifications WHERE ticket_id = ? ORDER BY rowid", (ticket_id,)
    ).fetchall()


def acks(ws):
    return [item for item in ws.sent if item.get("t") == "result.ack"]


def write_binding_state(conn, worker_id):
    row = conn.execute(
        "SELECT 1 FROM thread_bindings"
        " WHERE worker_id = ? AND mode = 'write' AND state = 'active' LIMIT 1",
        (worker_id,),
    ).fetchone()
    return {"state": "active" if row is not None else "released"}


@pytest.mark.parametrize("retain", [True, False], ids=["retain", "release"])
def test_initial_success_rolls_back_and_replays_to_one_receipt(rig, retain):
    conn, tokens = rig
    ws = FakeWS()
    pr = FakePR()
    hub = connect(conn, tokens, ws, retain=retain, pr=pr)
    ticket_id, started = start_dispatch(conn, hub, ws)
    worker_id, dispatch_id = started["worker_id"], started["dispatch_id"]

    inject_verification_fault(conn)
    with pytest.raises(sqlite3.IntegrityError):
        apply_result(conn, hub, worker_id, FIRST_RESULT)

    # The dispatch write and the receipt insert were in one transaction: neither survives,
    # the ticket is not stranded, and the node was not told or asked for a PR.
    dispatch = dispatch_row(conn, dispatch_id)
    assert (dispatch["state"], dispatch["result"], dispatch["pr_url"]) == (
        "dispatched",
        "{}",
        "",
    )
    assert ticket_row(conn, ticket_id)["status"] == "running"
    worker = worker_row(conn, worker_id)
    assert (worker["state"], worker["branch"], worker["head_sha"]) == ("busy", "", "")
    assert write_binding_state(conn, worker_id)["state"] == "active"
    assert verifications(conn, ticket_id) == []
    assert acks(ws) == []
    assert pr.calls == []

    clear_verification_fault(conn)
    apply_result(conn, hub, worker_id, FIRST_RESULT)

    dispatch = dispatch_row(conn, dispatch_id)
    assert dispatch["state"] == "done"
    assert (dispatch["head_sha"], dispatch["pushed"]) == ("abc1234", 1)
    assert json.loads(dispatch["result"])["head_sha"] == "abc1234"
    assert ticket_row(conn, ticket_id)["status"] == "review"
    receipts = verifications(conn, ticket_id)
    assert [row["state"] for row in receipts] == ["passed"]
    assert [item["dispatch_id"] for item in acks(ws)] == [dispatch_id]
    assert pr.calls == ["abc1234"]
    if retain:
        assert worker_row(conn, worker_id)["state"] == "idle"
        assert worker_row(conn, worker_id)["head_sha"] == "abc1234"
        assert write_binding_state(conn, worker_id)["state"] == "active"
    else:
        assert worker_row(conn, worker_id)["state"] == "released"
        assert write_binding_state(conn, worker_id)["state"] == "released"

    # A terminal duplicate is ACKed but changes nothing and opens no second PR.
    apply_result(conn, hub, worker_id, FIRST_RESULT)
    assert len(verifications(conn, ticket_id)) == 1
    assert [item["dispatch_id"] for item in acks(ws)] == [dispatch_id, dispatch_id]
    assert pr.calls == ["abc1234"]


@pytest.mark.parametrize("retain", [True, False], ids=["retain", "release"])
def test_initial_failure_rolls_back_and_replays_to_one_receipt(rig, retain):
    conn, tokens = rig
    ws = FakeWS()
    pr = FakePR()
    hub = connect(conn, tokens, ws, retain=retain, pr=pr)
    ticket_id, started = start_dispatch(conn, hub, ws)
    worker_id, dispatch_id = started["worker_id"], started["dispatch_id"]

    inject_verification_fault(conn)
    with pytest.raises(sqlite3.IntegrityError):
        apply_result(conn, hub, worker_id, FAILURE)

    dispatch = dispatch_row(conn, dispatch_id)
    assert (dispatch["state"], dispatch["result"], dispatch["detail"]) == (
        "dispatched",
        "{}",
        "",
    )
    assert ticket_row(conn, ticket_id)["status"] == "running"
    worker = worker_row(conn, worker_id)
    assert (worker["state"], worker["branch"], worker["head_sha"]) == ("busy", "", "")
    assert write_binding_state(conn, worker_id)["state"] == "active"
    assert verifications(conn, ticket_id) == []
    assert acks(ws) == []
    assert pr.calls == []

    clear_verification_fault(conn)
    apply_result(conn, hub, worker_id, FAILURE)

    dispatch = dispatch_row(conn, dispatch_id)
    assert dispatch["state"] == "failed"
    assert dispatch["detail"] == "agent failed"
    assert json.loads(dispatch["result"])["ok"] is False
    assert ticket_row(conn, ticket_id)["status"] == "staged"
    receipts = verifications(conn, ticket_id)
    assert [row["state"] for row in receipts] == ["error"]
    assert [item["dispatch_id"] for item in acks(ws)] == [dispatch_id]
    assert pr.calls == []
    if retain:
        assert worker_row(conn, worker_id)["state"] == "idle"
        assert write_binding_state(conn, worker_id)["state"] == "active"
    else:
        assert worker_row(conn, worker_id)["state"] == "released"
        assert write_binding_state(conn, worker_id)["state"] == "released"

    # A terminal duplicate is ACKed but changes nothing and adds no receipt.
    apply_result(conn, hub, worker_id, FAILURE)
    assert len(verifications(conn, ticket_id)) == 1
    assert [item["dispatch_id"] for item in acks(ws)] == [dispatch_id, dispatch_id]
    assert pr.calls == []


def test_a_result_for_an_ignored_ticket_state_acks_without_a_pr(rig):
    conn, tokens = rig
    ws = FakeWS()
    pr = FakePR()
    hub = connect(conn, tokens, ws, retain=True, pr=pr)
    ticket_id, started = start_dispatch(conn, hub, ws)
    worker_id, dispatch_id = started["worker_id"], started["dispatch_id"]
    # The ticket left the dispatcher's care before the result landed.
    conn.execute("UPDATE tickets SET status = 'done' WHERE id = ?", (ticket_id,))

    apply_result(conn, hub, worker_id, FIRST_RESULT)

    assert dispatch_row(conn, dispatch_id)["state"] == "done"
    assert ticket_row(conn, ticket_id)["status"] == "done"
    assert conn.execute(
        "SELECT 1 FROM audit WHERE action = 'result.ignored_ticket_state'"
    ).fetchone()
    assert pr.calls == []
    assert [item["dispatch_id"] for item in acks(ws)] == [dispatch_id]


def test_result_for_a_different_dispatch_cannot_complete_the_active_attempt(rig):
    conn, tokens = rig
    ws = FakeWS()
    hub = connect(conn, tokens, ws)
    ticket_id, started = start_dispatch(conn, hub, ws)
    worker = worker_row(conn, started["worker_id"])
    asyncio.run(hub._on_result(
        {"t": "result", "dispatch_id": "other", "worker_id": worker["id"], "result": FIRST_RESULT},
        worker,
    ))
    assert [frame["dispatch_id"] for frame in acks(ws)] == ["other"]
    assert dispatch_row(conn, started["dispatch_id"])["state"] == "dispatched"
    assert ticket_row(conn, ticket_id)["status"] == "running"
    assert verifications(conn, ticket_id) == []


def test_pr_recovery_skips_a_result_ignored_by_ticket_state(rig):
    """An ignored result is terminal bookkeeping, not a delivery waiting for a person.

    Startup recovery must not turn it into a draft PR later.
    """
    conn, tokens = rig
    ws = FakeWS()
    pr = FakePR()
    hub = connect(conn, tokens, ws, retain=True, pr=pr)
    ticket_id, started = start_dispatch(conn, hub, ws)
    conn.execute("UPDATE tickets SET status = 'done' WHERE id = ?", (ticket_id,))

    apply_result(conn, hub, started["worker_id"], FIRST_RESULT)

    assert dispatch_row(conn, started["dispatch_id"])["state"] == "done"
    assert dispatch_row(conn, started["dispatch_id"])["pr_url"] == ""
    assert asyncio.run(hub.recover_pending_prs()) == 0
    assert pr.calls == []
