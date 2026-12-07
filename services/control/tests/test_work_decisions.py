"""Authorization decisions (WP-5): the ledger, review integration and its route."""

from __future__ import annotations

import pytest
from helpers import NODE_ID, NODE_TOKEN, machine, signed_in

from skein import db, store


@pytest.fixture()
def conn(tmp_path):
    conn = db.connect(tmp_path / "d.db")
    db.migrate(conn)
    yield conn
    conn.close()


def ticket(conn, n: int = 1) -> str:
    thread_id = store.ensure_thread(conn, "community", f"thread-{n}")
    return store.create_ticket(
        conn,
        title="Fix the thing",
        thread_id=thread_id,
        source="community",
        external_id=f"event-{n}",
    )


# --- the ledger -----------------------------------------------------------------


def test_versions_are_per_work_record_and_idempotent_ids_replay(conn):
    first = ticket(conn, 1)
    second = ticket(conn, 2)

    one = store.record_authorization(
        conn, work_kind="ticket", work_id=first, kind="review", decision="reject",
        actor="alice", head_sha="a" * 40,
    )
    two = store.record_authorization(
        conn, work_kind="ticket", work_id=first, kind="review", decision="approve",
        actor="bob", head_sha="b" * 40,
    )
    other = store.record_authorization(
        conn, work_kind="ticket", work_id=second, kind="review", decision="approve",
        actor="bob", head_sha="c" * 40,
    )
    assert (one["version"], two["version"], other["version"]) == (1, 2, 1)

    replay = store.record_authorization(
        conn, work_kind="ticket", work_id=first, kind="review", decision="approve",
        actor="someone else", head_sha="z" * 40, decision_id=str(two["id"]),
    )
    assert replay["id"] == two["id"]
    assert replay["actor"] == "bob"  # the original row, untouched
    assert store.decisions_for_work(conn, "ticket", first, limit=10)[0]["id"] == two["id"]
    assert len(store.decisions_for_work(conn, "ticket", first)) == 2


def test_latest_authorization_checks_the_head_at_query_time(conn):
    ticket_id = ticket(conn)
    store.record_authorization(
        conn, work_kind="ticket", work_id=ticket_id, kind="review", decision="reject",
        head_sha="a" * 40,
    )
    store.record_authorization(
        conn, work_kind="ticket", work_id=ticket_id, kind="review", decision="approve",
        head_sha="b" * 40,
    )

    latest = store.latest_authorization(conn, "ticket", ticket_id)
    assert latest["decision"] == "approve"
    at_old_head = store.latest_authorization(conn, "ticket", ticket_id, head_sha="a" * 40)
    assert at_old_head["decision"] == "reject"
    assert store.latest_authorization(conn, "ticket", ticket_id, head_sha="z" * 40) is None


def test_evidence_is_json_and_decisions_for_work_orders_newest_first(conn):
    ticket_id = ticket(conn)
    store.record_authorization(
        conn, work_kind="ticket", work_id=ticket_id, kind="review", decision="reject",
        evidence={"state": "failed"},
    )
    store.record_authorization(
        conn, work_kind="ticket", work_id=ticket_id, kind="review", decision="approve",
        evidence={"state": "passed"},
    )
    import json

    rows = store.decisions_for_work(conn, "ticket", ticket_id)
    assert [row["decision"] for row in rows] == ["approve", "reject"]
    assert json.loads(rows[0]["evidence"]) == {"state": "passed"}


# --- review integration -----------------------------------------------------------


def node_result(head: str) -> dict:
    return {
        "ok": True,
        "head_sha": head,
        "branch": "fix/sk-x",
        "pushed": True,
        "verification": {"state": "passed", "head_sha": head, "command": "check", "exit_code": 0},
    }


@pytest.fixture()
def rigs(tmp_path):
    from helpers import make_app

    made = []

    def factory(**kwargs):
        made.append(kwargs)
        return make_app(tmp_path, name=f"app{len(made)}.db", **kwargs)

    yield factory


def review_ready_ticket(client, node, reviewer, external_id="wp5"):
    created = client.post(
        "/internal/triggers",
        headers=reviewer,
        json={
            "source": "community",
            "thread_key": "thread-wp5",
            "external_id": external_id,
            "text": "Update the label",
            "mentioned": True,
        },
    )
    ticket_id = created.json()["ticket_id"]
    url = f"/internal/tickets/{ticket_id}"
    assert client.post(f"{url}/dispatch?repo_target=app", headers=reviewer).json()["ok"]
    worker = node.receive_json()
    ids = {"worker_id": worker["worker_id"], "dispatch_id": worker["dispatch_id"]}
    node.send_json({"t": "worker.created", **ids, "session_id": "s1"})
    assert node.receive_json()["t"] == "dispatch"
    node.send_json({"t": "result", **ids, "result": node_result("a" * 40)})
    assert node.receive_json()["t"] == "result.ack"
    return ticket_id, url, ids


def test_a_successful_review_appends_one_decision_row(rigs):
    rig = rigs(review_require_verification=False)
    reviewer = signed_in("reviewer", "admin")
    with rig.client as client, client.websocket_connect("/api/agent/channel") as node:
        node.send_json({
            "t": "node.register", "node_id": NODE_ID, "token": NODE_TOKEN,
            "repo_targets": ["app"], "capabilities": ["steer"],
        })
        assert node.receive_json()["t"] == "node.registered"
        ticket_id, url, ids = review_ready_ticket(client, node, reviewer)

        decided = client.post(
            f"{url}/review",
            headers=reviewer,
            json={"decision": "approve", "decision_id": "dec-4711"},
        )
        assert decided.status_code == 200
        rows = store.decisions_for_work(rig.conn, "ticket", ticket_id)
        assert len(rows) == 1
        row = rows[0]
        assert (row["id"], row["decision"]) == ("dec-4711", "approve")
        assert row["head_sha"] == "a" * 40
        assert str(row["dispatch_id"]) == ids["dispatch_id"]
        assert row["actor"]

        # The decision timeline is exposed on the ticket detail and its route.
        detail = client.get(url, headers=reviewer).json()
        assert [item["id"] for item in detail["decisions"]] == ["dec-4711"]
        listing = client.get(f"{url}/decisions", headers=machine()).json()
        assert listing["decisions"][0]["decision"] == "approve"

        # A replay of the same decision_id is a no-op success that changes nothing.
        status = rig.conn.execute(
            "SELECT status FROM tickets WHERE id = ?", (ticket_id,)
        ).fetchone()["status"]
        replay = client.post(
            f"{url}/review",
            headers=reviewer,
            json={"decision": "reject", "decision_id": "dec-4711"},
        )
        assert replay.status_code == 200
        assert (
            rig.conn.execute(
                "SELECT status FROM tickets WHERE id = ?", (ticket_id,)
            ).fetchone()["status"]
            == status
        )
        assert len(store.decisions_for_work(rig.conn, "ticket", ticket_id)) == 1


def test_decisions_route_404_for_unknown_ticket(rigs):
    rig = rigs()
    assert (
        rig.client.get("/internal/tickets/nope/decisions", headers=machine()).status_code
        == 404
    )
