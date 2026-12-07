"""Incidents: merge, ambiguity, transitions, forum status, and the HTTP surface."""

from __future__ import annotations

import time

import pytest
from domain import seed
from helpers import machine, signed_in

from skein import db, store
from skein.incidents import (
    INCIDENT_STATES,
    forum_status,
    get_incident,
    list_incidents,
    open_incident,
    record_event,
    set_incident_ticket,
    transition,
)
from skein.services import upsert_service

ADMIN = signed_in("u1", "admin")
MEMBER = signed_in("u2", "member")

LEGAL = {
    ("open", "recovering"),
    ("open", "escalated"),
    ("open", "closed"),
    ("recovering", "recovered"),
    ("recovering", "escalated"),
    ("recovering", "closed"),
    ("escalated", "escalated"),
    ("escalated", "closed"),
    ("recovered", "closed"),
}


@pytest.fixture()
def conn(tmp_path):
    connection = db.connect(tmp_path / "incidents.db")
    db.migrate(connection)
    upsert_service(connection, name="api", owner="sre")
    yield connection
    connection.close()


def _event(conn, **overrides):
    payload = {
        "service_ref": "api",
        "kind": "alert",
        "source": "mon",
        "external_id": "",
        "fingerprint": "fp",
        "environment": "prod",
        "title": "down",
    }
    payload.update(overrides)
    return record_event(conn, **payload)


def _ambiguous_ids(incident: dict) -> set[str]:
    found = set()
    for event in incident["events"]:
        if event["kind"] != "ambiguous":
            continue
        found.update(event["detail"]["incidents"])
    return found


def test_record_event_opens_one_incident(conn):
    missing = record_event(conn, service_ref="missing", kind="alert", source="mon")
    assert missing == {"ok": False, "reason": "service_not_found"}
    opened = _event(conn, title="", external_id="e1", payload={"page": "/login"})
    assert opened["ok"] is True
    assert opened["created"] is True
    assert opened["merged"] is False
    assert opened["ambiguous"] is False
    incident = get_incident(conn, opened["incident_id"])
    assert incident["state"] == "open"
    assert incident["title"] == "alert"
    assert incident["fingerprint"] == "fp"
    assert incident["environment"] == "prod"
    assert len(incident["events"]) == 1
    assert incident["events"][0]["kind"] == "alert"
    assert incident["events"][0]["external_id"] == "e1"
    assert incident["events"][0]["detail"]["payload"] == {"page": "/login"}
    assert conn.execute("SELECT COUNT(*) FROM service_events").fetchone()[0] == 1


def test_same_fingerprint_merges_and_a_repeat_is_idempotent(conn):
    first = _event(conn, external_id="e1")
    second = _event(conn, external_id="e2", kind="page")
    assert second["merged"] is True
    assert second["created"] is False
    assert second["incident_id"] == first["incident_id"]
    assert len(list_incidents(conn)) == 1
    again = _event(conn, external_id="e1")
    assert again["ok"] is True
    assert again["duplicate"] is True
    assert again["merged"] is False
    incident = get_incident(conn, first["incident_id"])
    kinds = [event["kind"] for event in incident["events"]]
    assert kinds.count("alert") == 1
    assert kinds.count("page") == 1
    # The raw inbox still records the duplicate delivery.
    assert conn.execute("SELECT COUNT(*) FROM service_events").fetchone()[0] == 3


def test_conflicting_external_id_opens_a_separate_incident(conn):
    first = _event(conn, fingerprint="fa", external_id="e1")
    second = _event(conn, fingerprint="fb", external_id="e2")
    conflict = _event(conn, fingerprint="fa", external_id="e2", kind="page")
    assert conflict["created"] is True
    assert conflict["merged"] is False
    assert conflict["ambiguous"] is True
    assert conflict["incident_id"] not in {first["incident_id"], second["incident_id"]}
    old = get_incident(conn, first["incident_id"])
    new = get_incident(conn, conflict["incident_id"])
    other = get_incident(conn, second["incident_id"])
    assert [event["kind"] for event in old["events"]] == ["alert", "ambiguous"]
    assert [event["kind"] for event in new["events"]] == ["ambiguous"]
    assert [event["kind"] for event in other["events"]] == ["alert"]
    assert _ambiguous_ids(old) == {first["incident_id"], conflict["incident_id"]}
    assert _ambiguous_ids(new) == {first["incident_id"], conflict["incident_id"]}
    # The active unique index already holds (service, prod, fa), so the separate
    # record keeps a blank fingerprint and the requested one lives on the detail.
    assert new["fingerprint"] == ""
    assert new["events"][0]["detail"]["fingerprint"] == "fa"
    replay = _event(conn, fingerprint="fa", external_id="e2", kind="page")
    assert replay["duplicate"] is True
    assert replay["ambiguous"] is True
    assert len(list_incidents(conn)) == 3


def test_empty_fingerprint_and_other_environments_do_not_merge(conn):
    first = _event(conn, fingerprint="")
    second = _event(conn, fingerprint="")
    assert first["created"] is True
    assert second["created"] is True
    assert second["ambiguous"] is False
    assert first["incident_id"] != second["incident_id"]
    prod = _event(conn, fingerprint="shared", environment="prod", external_id="p")
    staging = _event(conn, fingerprint="shared", environment="staging", external_id="s")
    assert staging["created"] is True
    assert staging["incident_id"] != prod["incident_id"]
    listed = list_incidents(conn, service_ref="api", state="open")
    assert {row["id"] for row in listed} == {
        first["incident_id"],
        second["incident_id"],
        prod["incident_id"],
        staging["incident_id"],
    }
    assert list_incidents(conn, service_ref="missing") == []
    assert list_incidents(conn, state="closed") == []


def test_manual_open_reuses_an_active_fingerprint(conn):
    opened = open_incident(
        conn, service_ref="api", environment="prod", fingerprint="fp", title="down"
    )
    assert opened["ok"] is True
    assert opened["created"] is True
    again = open_incident(
        conn, service_ref="api", environment="prod", fingerprint="fp", title="other"
    )
    assert again["created"] is False
    assert again["incident"]["id"] == opened["incident"]["id"]
    assert again["incident"]["title"] == "down"
    joined = _event(conn, external_id="e1")
    assert joined["merged"] is True
    assert joined["incident_id"] == opened["incident"]["id"]
    assert open_incident(conn, service_ref="missing") == {
        "ok": False,
        "reason": "service_not_found",
    }


def _in_state(conn, state: str, fingerprint: str) -> str:
    opened = _event(conn, fingerprint=fingerprint, title="down")
    incident_id = opened["incident_id"]
    if state == "open":
        return incident_id
    if state == "recovering":
        assert transition(conn, incident_id, "recovering", actor="setup") == ""
    elif state == "escalated":
        assert transition(conn, incident_id, "escalated", actor="setup") == ""
    elif state == "recovered":
        assert transition(conn, incident_id, "recovering", actor="setup") == ""
        assert transition(conn, incident_id, "recovered", actor="setup") == ""
    elif state == "closed":
        assert transition(conn, incident_id, "closed", actor="setup") == ""
    else:
        raise AssertionError(state)
    return incident_id


def test_transition_matrix_and_ticket_pointer(conn):
    seen = 0
    for start in INCIDENT_STATES:
        for target in INCIDENT_STATES:
            seen += 1
            incident_id = _in_state(conn, start, f"fp-{start}-{target}")
            code = transition(conn, incident_id, target, actor="ada", note="n")
            incident = get_incident(conn, incident_id)
            if (start, target) in LEGAL:
                assert code == "", (start, target, code)
                assert incident["state"] == target
                matched = [
                    event for event in incident["events"] if event["kind"] == f"incident.{target}"
                ]
                assert matched[-1]["detail"] == {"actor": "ada", "note": "n"}
                if target == "recovered" or start == "recovered":
                    assert incident["recovered_at"] is not None
                else:
                    assert incident["recovered_at"] is None
                if target == "closed":
                    assert incident["closed_at"] is not None
                else:
                    assert incident["closed_at"] is None
            else:
                assert code == "invalid_transition", (start, target, code)
                assert incident["state"] == start
    assert seen == len(INCIDENT_STATES) ** 2
    assert transition(conn, "missing", "closed", actor="ada") == "incident_not_found"
    incident_id = _in_state(conn, "open", "fp-ticket")
    assert set_incident_ticket(conn, incident_id, "tkt-1") == ""
    assert get_incident(conn, incident_id)["ticket_id"] == "tkt-1"
    assert set_incident_ticket(conn, "missing", "tkt-1") == "incident_not_found"


def test_a_terminal_incident_can_recur_with_the_same_fingerprint(conn):
    for terminal in ("recovered", "closed"):
        incident_id = _in_state(conn, terminal, f"fp-{terminal}")
        again = _event(conn, fingerprint=f"fp-{terminal}", external_id=f"new-{terminal}")
        assert again["created"] is True
        assert again["merged"] is False
        assert again["ambiguous"] is False
        assert again["incident_id"] != incident_id
        assert get_incident(conn, incident_id)["state"] == terminal
        assert get_incident(conn, again["incident_id"])["state"] == "open"
        assert get_incident(conn, again["incident_id"])["fingerprint"] == f"fp-{terminal}"


def test_forum_status_four_states_and_priority(conn):
    thread_id = store.ensure_thread(conn, "manual", "forum-1")
    ticket_id = store.create_ticket(
        conn,
        title="Login",
        thread_id=thread_id,
        source="manual",
        external_id="forum-1",
    )
    assert forum_status(conn, ticket_id) == ""
    now = time.time()
    conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, head_sha, pushed,"
        "  created_at, updated_at)"
        " VALUES ('d-head', ?, 'n1', 'w1', 'app', 'abc', 0, ?, ?)",
        (ticket_id, now, now),
    )
    assert forum_status(conn, ticket_id) == "proposed_fix"
    service = upsert_service(conn, name="api")
    incident = open_incident(conn, service_ref="api", fingerprint="fp", title="down")
    conn.execute(
        "INSERT INTO incident_events"
        " (id, incident_id, kind, source, external_id, detail, created_at)"
        " VALUES ('ev-merge', ?, 'pr.merged', 'github', ?, '{}', ?)",
        (incident["incident"]["id"], ticket_id, now),
    )
    assert forum_status(conn, ticket_id) == "merged"
    conn.execute(
        "INSERT INTO service_events"
        " (id, service_id, kind, source, external_id, payload, occurred_at, created_at)"
        " VALUES ('sev-rel', ?, 'release', 'deploy', ?, '{}', ?, ?)",
        (service["id"], ticket_id, now, now),
    )
    assert forum_status(conn, ticket_id) == "release_confirmed"


def test_incident_routes_are_404_while_the_flag_is_off(rigs):
    rig = rigs()
    assert rig.client.get("/internal/incidents", headers=machine()).status_code == 404
    assert rig.client.post(
        "/internal/incidents",
        headers=ADMIN,
        json={"service_id": "api", "fingerprint": "fp", "title": "down"},
    ).status_code == 404
    assert rig.client.patch(
        "/internal/incidents/x", headers=ADMIN, json={"state": "closed"}
    ).status_code == 404
    assert rig.client.post(
        "/internal/incidents/x/events",
        headers=ADMIN,
        json={"kind": "alert", "source": "mon"},
    ).status_code == 404


def test_incident_routes_permissions_merge_and_transitions(rigs):
    rig = rigs(incidents_enabled=True)
    denied = rig.client.post(
        "/internal/services", headers=MEMBER, json={"name": "api"}
    )
    assert denied.status_code == 403
    assert denied.json()["detail"] == "forbidden"
    created = rig.client.post(
        "/internal/services", headers=machine(), json={"name": "api", "owner": "sre"}
    )
    assert created.status_code == 200
    service_id = created.json()["id"]
    listed = rig.client.get("/internal/services", headers=machine())
    assert listed.status_code == 200
    assert listed.json()["services"][0]["id"] == service_id

    missing = rig.client.post(
        "/internal/incidents",
        headers=ADMIN,
        json={"service_id": "missing", "title": "down"},
    )
    assert missing.status_code == 404
    assert missing.json()["reason"] == "service_not_found"
    opened = rig.client.post(
        "/internal/incidents",
        headers=machine(),
        json={
            "service_id": "api",
            "environment": "prod",
            "fingerprint": "fp",
            "title": "down",
        },
    )
    assert opened.status_code == 200
    incident_id = opened.json()["incident"]["id"]
    member = rig.client.patch(
        f"/internal/incidents/{incident_id}",
        headers=MEMBER,
        json={"state": "recovering"},
    )
    assert member.status_code == 403
    assert member.json()["detail"] == "forbidden"

    recorded = rig.client.post(
        f"/internal/incidents/{incident_id}/events",
        headers=ADMIN,
        json={"kind": "alert", "source": "mon", "external_id": "e1"},
    )
    assert recorded.status_code == 200
    assert recorded.json()["merged"] is True
    assert recorded.json()["incident_id"] == incident_id
    assert rig.client.post(
        "/internal/incidents/missing/events",
        headers=ADMIN,
        json={"kind": "alert", "source": "mon"},
    ).status_code == 404

    empty = rig.client.patch(f"/internal/incidents/{incident_id}", headers=ADMIN, json={})
    assert empty.status_code == 422
    assert empty.json()["reason"] == "nothing_to_update"
    moved = rig.client.patch(
        f"/internal/incidents/{incident_id}",
        headers=ADMIN,
        json={"state": "recovering", "note": "mitigating", "ticket_id": "tkt-1"},
    )
    assert moved.status_code == 200
    assert moved.json()["state"] == "recovering"
    assert moved.json()["ticket_id"] == "tkt-1"
    assert moved.json()["events"][-1]["kind"] == "incident.recovering"
    illegal = rig.client.patch(
        f"/internal/incidents/{incident_id}", headers=ADMIN, json={"state": "open"}
    )
    assert illegal.status_code == 409
    assert illegal.json()["reason"] == "invalid_transition"
    assert rig.client.patch(
        "/internal/incidents/missing", headers=ADMIN, json={"state": "closed"}
    ).status_code == 404
    filtered = rig.client.get(
        "/internal/incidents", headers=machine(), params={"service": "api", "state": "recovering"}
    )
    assert filtered.status_code == 200
    assert [row["id"] for row in filtered.json()["incidents"]] == [incident_id]


def test_ticket_patch_and_forum_status_on_the_dossier(rigs):
    off = rigs()
    ids = seed(off.conn)
    detail = off.client.get(f"/internal/tickets/{ids['ticket_id']}", headers=machine())
    assert detail.status_code == 200
    assert detail.json()["forum_status"] == "proposed_fix"
    assert detail.json()["ticket"]["service_id"] == ""
    assert detail.json()["ticket"]["reproduction"] == ""
    assert detail.json()["ticket"]["acceptance"] == []
    # The ticket patch stays registered while the catalogue routes are dark.
    assert off.client.get("/internal/services", headers=machine()).status_code == 404
    patched = off.client.patch(
        f"/internal/tickets/{ids['ticket_id']}",
        headers=ADMIN,
        json={"reproduction": "click login", "acceptance": ["button visible"]},
    )
    assert patched.status_code == 200
    assert patched.json()["ticket"]["reproduction"] == "click login"
    assert patched.json()["ticket"]["acceptance"] == ["button visible"]
    assert patched.json()["forum_status"] == "proposed_fix"

    on = rigs(name="on.db", incidents_enabled=True)
    on_ids = seed(on.conn)
    ticket_id = on_ids["ticket_id"]
    assert on.client.patch(
        f"/internal/tickets/{ticket_id}", headers=ADMIN, json={}
    ).status_code == 422
    assert on.client.patch(
        f"/internal/tickets/{ticket_id}", headers=ADMIN, json={}
    ).json()["detail"] == "nothing_to_update"
    missing = on.client.patch(
        "/internal/tickets/missing", headers=ADMIN, json={"reproduction": "x"}
    )
    assert missing.status_code == 404
    assert missing.json()["detail"] == "ticket_not_found"
    unknown = on.client.patch(
        f"/internal/tickets/{ticket_id}", headers=ADMIN, json={"service_id": "nope"}
    )
    assert unknown.status_code == 422
    assert unknown.json()["detail"] == "service_not_found"
    service = on.client.post(
        "/internal/services", headers=ADMIN, json={"name": "api"}
    ).json()
    linked = on.client.patch(
        f"/internal/tickets/{ticket_id}",
        headers=ADMIN,
        json={"service_id": "api", "acceptance": ["fixed"]},
    )
    assert linked.status_code == 200
    assert linked.json()["ticket"]["service_id"] == service["id"]
    assert linked.json()["ticket"]["acceptance"] == ["fixed"]
    # seed() already recorded a pushed dispatch, so a release event outranks it.
    now = time.time()
    on.conn.execute(
        "INSERT INTO service_events"
        " (id, service_id, kind, source, external_id, payload, occurred_at, created_at)"
        " VALUES ('rel', ?, 'release', 'deploy', ?, '{}', ?, ?)",
        (service["id"], ticket_id, now, now),
    )
    released = on.client.get(f"/internal/tickets/{ticket_id}", headers=machine())
    assert released.status_code == 200
    assert released.json()["forum_status"] == "release_confirmed"
    assert on.client.patch(
        f"/internal/tickets/{ticket_id}", headers=MEMBER, json={"reproduction": "no"}
    ).status_code == 403
