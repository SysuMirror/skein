"""Route-level tests for WP-4: the decision ledger endpoint and idempotent chat."""

from __future__ import annotations

import time

from helpers import machine, make_app, signed_in

from skein import routing, store


def seed(conn) -> str:
    thread_id = store.ensure_thread(conn, "community", "thread-1")
    return store.create_ticket(
        conn,
        title="Fix the router",
        thread_id=thread_id,
        source="community",
        external_id="event-1",
    )


def test_decisions_route_is_human_only(tmp_path):
    rig = make_app(tmp_path)
    assert (
        rig.client.get("/internal/routing/decisions", headers=machine()).status_code == 403
    )
    assert (
        rig.client.get(
            "/internal/routing/decisions", headers=signed_in("u2", "member")
        ).status_code
        == 403
    )
    ok = rig.client.get("/internal/routing/decisions", headers=signed_in("u1", "admin"))
    assert ok.status_code == 200
    assert ok.json() == {"decisions": [], "pending": 0}


def test_decisions_route_filters_by_state(tmp_path):
    rig = make_app(tmp_path)
    ticket_id = seed(rig.conn)
    routing.record_decision(
        rig.conn,
        action="dispatch",
        scope="tick",
        state="pending_human",
        reason="below_min_confidence",
        ticket_id=ticket_id,
    )
    routing.record_decision(
        rig.conn, action="ask_human", scope="tick", state="done", reason="no_repo_target"
    )

    listing = rig.client.get(
        "/internal/routing/decisions", params={"state": "pending_human"},
        headers=signed_in("u1", "admin"),
    )
    body = listing.json()
    assert body["pending"] == 1
    assert len(body["decisions"]) == 1
    row = body["decisions"][0]
    assert row["action"] == "dispatch" and row["state"] == "pending_human"
    assert str(row["ticket_id"]) == ticket_id

    everything = rig.client.get(
        "/internal/routing/decisions", headers=signed_in("u1", "admin")
    ).json()
    assert len(everything["decisions"]) == 2  # newest first
    assert everything["decisions"][0]["action"] == "ask_human"

    by_ticket = rig.client.get(
        "/internal/routing/decisions", params={"ticket_id": ticket_id},
        headers=signed_in("u1", "admin"),
    ).json()
    assert [row["action"] for row in by_ticket["decisions"]] == ["dispatch"]


def test_chat_route_replays_a_client_message_id(tmp_path):
    rig = make_app(tmp_path)
    admin = signed_in("u1", "admin")

    first = rig.client.post(
        "/internal/router/chat",
        json={"message": "/status", "client_message_id": "cm-42"},
        headers=admin,
    )
    assert first.status_code == 200
    body = first.json()
    assert body["replayed"] is False and "Tickets" in body["reply"]

    second = rig.client.post(
        "/internal/router/chat",
        json={"message": "/status", "client_message_id": "cm-42"},
        headers=admin,
    )
    assert second.status_code == 200
    replayed = second.json()
    assert replayed["replayed"] is True
    assert replayed["reply"] == body["reply"]

    turns = rig.conn.execute(
        "SELECT COUNT(*) FROM router_turns WHERE client_message_id = 'cm-42'"
    ).fetchone()[0]
    assert turns == 1


def test_router_state_reports_the_new_fields(tmp_path):
    rig = make_app(tmp_path)
    state = rig.client.get("/internal/router/state", headers=machine()).json()
    assert state["mode"] == "off"
    assert state["effective_mode"] == "off"
    assert state["degraded_reason"] == ""
    assert state["pending_decisions"] == 0
    assert "last_model_error" in state and "recorded_triggers" in state


def test_startup_sweeps_a_stale_running_turn(tmp_path):
    rig = make_app(tmp_path, router_decision_stale=60)
    rig.conn.execute(
        "INSERT INTO router_sessions (id, summary, created_at, updated_at)"
        " VALUES ('primary', '', 1.0, 1.0)"
    )
    # A turn a crash left running: one per session is the law, so this row is
    # exactly what blocks every future chat turn until it is swept.
    rig.conn.execute(
        "INSERT INTO router_turns (id, session_id, state, started_at)"
        " VALUES ('t-stale', 'primary', 'running', ?)",
        (time.time() - 3600,),
    )
    rig.conn.commit()

    with rig.client as client:  # entering runs the startup hooks
        assert client.get("/health/live").status_code == 200

    states = {
        str(row["id"]): str(row["state"])
        for row in rig.conn.execute("SELECT id, state FROM router_turns")
    }
    assert states == {"t-stale": "failed"}
    swept = rig.conn.execute(
        "SELECT error FROM router_turns WHERE id = 't-stale'"
    ).fetchone()
    assert swept["error"] == "stale"
