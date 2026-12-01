import pytest
from domain import seed
from helpers import machine, make_app


@pytest.fixture()
def rig(tmp_path):
    rig = make_app(tmp_path)
    seed(rig.conn)
    return rig


def test_missing_token_is_unauthorized(rig):
    assert rig.client.get("/internal/tickets/anything").status_code == 401


def test_ticket_detail_includes_thread_triggers_workers_and_receipt(rig):
    detail = rig.client.get(
        "/internal/tickets/{}".format(
            rig.conn.execute("SELECT id FROM tickets").fetchone()["id"]
        ),
        headers=machine(),
    ).json()
    assert detail["ticket"]["source"] == "community"
    assert detail["thread"]["thread_key"] == "thread-1"
    assert len(detail["triggers"]) == 1
    assert len(detail["dispatches"]) == 1
    assert detail["workers"][0]["id"] == "w-1"
    assert detail["receipt"]["state"] == "passed"
    assert detail["receipt"]["command"] == "python -m pytest -q"


def test_trigger_and_thread_queries(rig):
    triggers = rig.client.get("/internal/triggers", headers=machine()).json()["triggers"]
    assert triggers[0]["external_id"] == "event-1"
    thread_id = rig.conn.execute("SELECT id FROM threads").fetchone()["id"]
    thread = rig.client.get(f"/internal/threads/{thread_id}", headers=machine()).json()
    assert len(thread["tickets"]) == 1
    assert len(thread["triggers"]) == 1


def test_worker_detail(rig):
    worker = rig.client.get("/internal/workers/w-1", headers=machine()).json()
    assert worker["worker"]["state"] == "idle"
    assert worker["dispatch"]["id"] == "d-1"
    assert worker["turns"] == []


def test_topology(rig):
    topo = rig.client.get("/internal/topology", headers=machine()).json()
    assert set(topo) == {"nodes", "tickets", "dispatches", "workers"}
    assert topo["nodes"][0]["id"] == "n1"
