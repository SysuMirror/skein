import base64
import json
import time

import pytest
from channel_helpers import steer_frames, subscribed_worker
from helpers import header_config, machine, make_app, signed_in

from skein import routing, store
from skein.auth_providers.headers import HeaderAuthenticator
from skein.verifier import VerificationResult


@pytest.fixture()
def rig(tmp_path):
    return make_app(tmp_path)


def test_health_and_session_probe(rig):
    assert rig.client.get("/health/live").json() == {"status": "ok"}
    session = rig.client.get("/api/session").json()
    assert session["provider"] == "headers"
    assert "user" not in session
    # Feature flags travel with the session; the external-PR page is off by default.
    assert session["features"] == {"pr_review": False}


def test_session_carries_the_pr_review_feature_flag(tmp_path):
    rig = make_app(tmp_path, pr_review_mode="read")
    session = rig.client.get("/api/session").json()
    assert session["features"] == {"pr_review": True}


def test_header_identity_is_resolved(rig):
    session = rig.client.get("/api/session", headers=signed_in("u9", "owner")).json()
    assert session["user"]["sub"] == "u9"
    assert session["permissions"]
    assert rig.client.post("/api/session/logout").status_code == 200


def test_cross_site_write_with_the_session_cookie_is_rejected(tmp_path):
    auth = HeaderAuthenticator(header_config(SKEIN_AUTH_SESSION_COOKIE="dev_sid"))
    rig = make_app(tmp_path, authenticator=auth)
    base = {**signed_in("u9", "owner"), "Cookie": "dev_sid=abc"}
    assert (
        rig.client.post(
            "/api/session/logout", headers={**base, "Sec-Fetch-Site": "cross-site"}
        ).status_code
        == 403
    )
    assert (
        rig.client.post(
            "/api/session/logout", headers={**base, "Sec-Fetch-Site": "same-origin"}
        ).status_code
        == 200
    )


def test_internal_routes_require_a_credential(rig):
    assert rig.client.get("/internal/summary").status_code == 401
    assert rig.client.get("/internal/summary", headers=machine()).status_code == 200
    assert rig.client.get("/internal/summary", headers=signed_in("u2")).status_code == 200


def test_create_trigger_and_read_the_ticket(rig):
    body = {
        "source": "community",
        "external_id": "event-1",
        "title": "Fix the login button",
        "text": "The button is off screen.",
        "mentioned": True,
    }
    created = rig.client.post("/internal/triggers", json=body, headers=machine())
    assert created.status_code == 200, created.text
    payload = created.json()
    assert payload["ticket_id"]
    ticket = rig.client.get(
        f"/internal/tickets/{payload['ticket_id']}", headers=machine()
    ).json()["ticket"]
    assert ticket["status"] == "staged"
    assert ticket["source"] == "community"


def test_internal_trigger_requires_ingest_permission(rig):
    """A member may file a manual ticket but may not forge an arbitrary source event."""
    body = {
        "source": "community",
        "external_id": "event-member",
        "title": "Forged",
        "text": "not allowed",
        "mentioned": True,
    }
    assert (
        rig.client.post("/internal/triggers", json=body, headers=signed_in("u2", "member"))
    ).status_code == 403
    manual = rig.client.post(
        "/internal/tickets",
        json={"title": "手工建的票", "text": "从控制台提交"},
        headers=signed_in("u2", "member"),
    )
    assert manual.status_code == 200, manual.text
    ticket = rig.client.get(
        f"/internal/tickets/{manual.json()['ticket_id']}", headers=machine()
    ).json()["ticket"]
    assert ticket["source"] == "manual"
    assert (
        rig.client.post("/internal/triggers", json=body, headers=signed_in("u1", "admin"))
    ).status_code == 200


def _policies_body() -> dict:
    return {
        "default": {
            "accept": True,
            "require_mention": True,
            "record_unmentioned": True,
            "allowlist": True,
            "min_text_chars": 2,
        },
        "sources": {},
    }


def test_admission_policies_round_trip(rig):
    body = _policies_body()
    body["sources"] = {"community": {"allowlist": False}}
    saved = rig.client.post("/internal/admission/policies", json=body, headers=machine())
    assert saved.status_code == 200, saved.text
    assert saved.json()["default"]["allowlist"] is True
    assert saved.json()["sources"]["community"]["allowlist"] is False
    loaded = rig.client.get("/internal/admission/policies", headers=machine()).json()
    assert loaded == saved.json()
    audits = rig.audit("admission.update")
    assert len(audits) == 1
    assert audits[0]["actor"] == "machine"
    assert audits[0]["detail"]["after"] == saved.json()


def test_admission_policies_require_permission(rig):
    body = _policies_body()
    assert rig.client.get("/internal/admission/policies").status_code == 401
    assert (
        rig.client.get(
            "/internal/admission/policies", headers=signed_in("u2", "member")
        ).status_code
        == 200
    )
    assert (
        rig.client.post(
            "/internal/admission/policies",
            json=body,
            headers=signed_in("u2", "member"),
        ).status_code
        == 403
    )
    saved = rig.client.post(
        "/internal/admission/policies", json=body, headers=signed_in("u1", "admin")
    )
    assert saved.status_code == 200, saved.text
    loaded = rig.client.get(
        "/internal/admission/policies", headers=signed_in("u2", "member")
    ).json()
    assert loaded == saved.json()
    assert rig.audit("admission.update")[0]["actor"] == "u1"


def test_admission_policies_reject_a_bad_body(rig):
    mistyped = rig.client.post(
        "/internal/admission/policies",
        json={"default": {"allowlist": "yes"}, "sources": {}},
        headers=machine(),
    )
    assert mistyped.status_code == 422
    missing = rig.client.post(
        "/internal/admission/policies", json={"default": {}}, headers=machine()
    )
    assert missing.status_code == 422
    assert rig.audit("admission.update") == []


def test_duplicate_followup_after_acceptance_is_not_sent_again(rig):
    ws = subscribed_worker(rig.client, rig.conn)
    body = {
        "source": "community",
        "external_id": "follow-1",
        "thread_key": "thread-1",
        "text": "Please also cover logout.",
        "mentioned": True,
    }
    first = rig.client.post("/internal/triggers", json=body, headers=machine())
    assert first.status_code == 200, first.text
    created = first.json()
    assert created["direct"] is True
    assert len(steer_frames(ws)) == 1

    # The node persisted the frame and said so; the same trigger must not be sent again.
    rig.client.app.state.hub._mark_steer_accepted(steer_frames(ws)[0]["worker_id"], created["trigger_id"])
    second = rig.client.post("/internal/triggers", json=body, headers=machine())
    assert second.status_code == 200, second.text
    duplicate = second.json()
    assert duplicate["created"] is False
    assert duplicate["direct"] is True
    assert (duplicate["state"], duplicate["reason"]) == ("delivering", "steer_accepted")
    assert len(steer_frames(ws)) == 1


def test_followup_without_a_socket_is_retryable(rig):
    ws = subscribed_worker(rig.client, rig.conn)
    hub = rig.client.app.state.hub
    hub._sockets.pop("n1")
    body = {
        "source": "community",
        "external_id": "follow-2",
        "thread_key": "thread-1",
        "text": "Please also cover logout.",
        "mentioned": True,
    }
    blocked = rig.client.post("/internal/triggers", json=body, headers=machine())
    assert blocked.status_code == 503
    row = rig.conn.execute(
        "SELECT state FROM triggers WHERE source = 'community' AND external_id = 'follow-2'"
    ).fetchone()
    assert row["state"] == "delivering"

    hub._sockets["n1"] = ws
    retried = rig.client.post("/internal/triggers", json=body, headers=machine())
    assert retried.status_code == 200, retried.text
    assert retried.json()["direct"] is True
    assert retried.json()["created"] is False
    assert len(steer_frames(ws)) == 1


def test_manual_dispatch_takes_the_target_from_a_body_or_query(rig):
    subscribed_worker(rig.client, rig.conn)
    admin = signed_in("u1", "admin")
    first = rig.client.post(
        "/internal/triggers",
        json={
            "source": "community",
            "external_id": "body-1",
            "title": "One",
            "text": "Fix one.",
            "mentioned": True,
        },
        headers=machine(),
    ).json()
    in_body = rig.client.post(
        f"/internal/tickets/{first['ticket_id']}/dispatch",
        json={"repo_target": "app"},
        headers=admin,
    ).json()
    assert in_body["ok"] is True, in_body
    # A live ticket reports already_dispatched even without a target in the request.
    again = rig.client.post(
        f"/internal/tickets/{first['ticket_id']}/dispatch", headers=admin
    ).json()
    assert (again["ok"], again["reason"]) == (False, "already_dispatched")
    # An unknown ticket is not hidden by a missing target either.
    missing = rig.client.post("/internal/tickets/no-such-ticket/dispatch", headers=admin).json()
    assert (missing["ok"], missing["reason"]) == (False, "ticket_not_found")
    # The query parameter still works.
    second = rig.client.post(
        "/internal/triggers",
        json={
            "source": "community",
            "external_id": "body-2",
            "title": "Two",
            "text": "Fix two.",
            "mentioned": True,
        },
        headers=machine(),
    ).json()
    in_query = rig.client.post(
        f"/internal/tickets/{second['ticket_id']}/dispatch?repo_target=app",
        headers=admin,
    ).json()
    assert in_query["ok"] is True, in_query


def test_ticket_patch_sets_scope_rules_and_rejects_a_bad_shape(rig):
    created = rig.client.post(
        "/internal/triggers",
        json={
            "source": "community",
            "external_id": "scope-patch",
            "title": "Fix it",
            "text": "Fix it.",
            "mentioned": True,
        },
        headers=machine(),
    ).json()
    ticket_id = created["ticket_id"]
    admin = signed_in("u1", "admin")
    bad = rig.client.patch(
        f"/internal/tickets/{ticket_id}",
        json={"scope": {"allow": "frontend"}},
        headers=admin,
    )
    assert bad.status_code == 422
    saved = rig.client.patch(
        f"/internal/tickets/{ticket_id}",
        json={"scope": {"deny": ["frontend/"]}},
        headers=admin,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["ticket"]["scope"] == {"allow": [], "deny": ["frontend"]}


def test_request_changes_requires_a_comment_and_moves_the_ticket_to_revising(rig):
    ticket_id = _ticket_in_review(rig, "event-changes")
    _add_dispatch(rig, ticket_id, "d-chg", "sha-chg", created_at=1)
    _add_verification(rig, ticket_id, "v-chg", "d-chg", "sha-chg", "passed", created_at=1)
    missing = _review(rig, ticket_id, "request_changes")
    assert missing.status_code == 422
    assert missing.json()["detail"] == "comment_required"

    asked = _review(
        rig, ticket_id, "request_changes", comment="Use the shared component"
    )
    assert asked.status_code == 200, asked.text
    body = asked.json()
    assert body["status"] == "revising"
    assert body["followup"]["trigger_id"]
    row = rig.conn.execute(
        "SELECT decision, reason, head_sha, actor FROM authorization_decisions"
        " WHERE work_kind = 'ticket' AND work_id = ? ORDER BY version DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    assert (row["decision"], row["reason"], row["head_sha"], row["actor"]) == (
        "request_changes",
        "Use the shared component",
        "sha-chg",
        "u1",
    )
    # A revising ticket cannot be approved until a new candidate lands.
    blocked = _review(rig, ticket_id, "approve")
    assert (blocked.status_code, blocked.json()["detail"]) == (409, "followup_pending")
    inbox = rig.client.get("/internal/inbox", headers=signed_in("u1", "admin")).json()
    assert [card["ticket_id"] for card in inbox["changes"]["cards"]] == [ticket_id]
    assert inbox["changes"]["cards"][0]["reason"] == "Use the shared component"


def test_followup_verdict_is_a_human_review_decision(rig):
    ticket_id = _ticket_in_review(rig, "event-verdict")
    thread_id = rig.conn.execute(
        "SELECT thread_id FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()["thread_id"]
    now = time.time()
    rig.conn.execute(
        "INSERT INTO triggers (id, source, external_id, thread_id, text, state,"
        " ticket_id, outcome, created_at, updated_at)"
        " VALUES ('tr-done', 'console', 'follow-1', ?, 'Use the shared component', 'done',"
        " ?, 'unchanged', ?, ?)",
        (thread_id, ticket_id, now, now),
    )
    admin = signed_in("u1", "admin")
    detail = rig.client.get(f"/internal/tickets/{ticket_id}", headers=admin).json()
    listed = next(item for item in detail["triggers"] if item["id"] == "tr-done")
    assert listed["outcome"] == "unchanged"

    url = f"/internal/tickets/{ticket_id}/followups/tr-done/verdict"
    assert (
        rig.client.post(url, json={"decision": "accepted"}, headers=machine()).status_code
        == 403
    )
    assert (
        rig.client.post(
            url, json={"decision": "accepted"}, headers=signed_in("u2", "member")
        ).status_code
        == 403
    )
    assert rig.client.post(url, json={"decision": "maybe"}, headers=admin).status_code == 400
    unknown = rig.client.post(
        f"/internal/tickets/{ticket_id}/followups/nope/verdict",
        json={"decision": "accepted"},
        headers=admin,
    )
    assert unknown.status_code == 404
    accepted = rig.client.post(
        url, json={"decision": "accepted", "note": "Looks right now"}, headers=admin
    )
    assert accepted.status_code == 200, accepted.text
    row = rig.conn.execute(
        "SELECT kind, decision, source_trigger_id, actor, reason FROM authorization_decisions"
        " WHERE work_kind = 'ticket' AND work_id = ? AND kind = 'followup'",
        (ticket_id,),
    ).fetchone()
    assert tuple(row) == ("followup", "accepted", "tr-done", "u1", "Looks right now")

    # A follow-up that never reached the worker cannot be judged.
    rig.conn.execute("UPDATE triggers SET state = 'routed' WHERE id = 'tr-done'")
    not_applied = rig.client.post(url, json={"decision": "rejected"}, headers=admin)
    assert (not_applied.status_code, not_applied.json()["detail"]) == (
        409,
        "followup_not_applied",
    )


def test_ticket_patch_sets_execution_overrides_and_rejects_a_bad_shape(rig):
    created = rig.client.post(
        "/internal/triggers",
        json={
            "source": "community",
            "external_id": "exec-patch",
            "title": "Fix it",
            "text": "Fix it.",
            "mentioned": True,
        },
        headers=machine(),
    ).json()
    ticket_id = created["ticket_id"]
    admin = signed_in("u1", "admin")
    bad = rig.client.patch(
        f"/internal/tickets/{ticket_id}",
        json={"execution": {"task_timeout_ms": 5}},
        headers=admin,
    )
    assert bad.status_code == 422
    unknown = rig.client.patch(
        f"/internal/tickets/{ticket_id}",
        json={"execution": {"verify": "pytest"}},
        headers=admin,
    )
    assert unknown.status_code == 422
    saved = rig.client.patch(
        f"/internal/tickets/{ticket_id}",
        json={
            "execution": {
                "verify_command": "python -m pytest -q tests/test_ui.py",
                "task_timeout_ms": 480000,
                "strict_tools": True,
            }
        },
        headers=admin,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["ticket"]["execution"] == {
        "verify_command": "python -m pytest -q tests/test_ui.py",
        "task_timeout_ms": 480000,
        "strict_tools": True,
    }


def test_repo_baseline_routes(rig):
    rig.conn.execute(
        "INSERT INTO repo_baselines (repo_target, node_id, base_commit, probed_at,"
        " created_at, updated_at) VALUES ('app', 'n1', 'abc1234', 1, 1, 1)"
    )
    listed = rig.client.get("/internal/repos/baselines", headers=machine())
    assert listed.status_code == 200
    assert [row["repo_target"] for row in listed.json()["baselines"]] == ["app"]
    assert rig.client.get("/internal/repos/baselines").status_code == 401
    assert (
        rig.client.post("/internal/repos/app/probe", headers=machine()).json()["reason"]
        == "no_node"
    )
    assert (
        rig.client.post(
            "/internal/repos/app/probe", headers=signed_in("u2", "member")
        ).status_code
        == 403
    )


def test_internal_trigger_accepts_the_shared_field_aliases_and_rejects_unknown(rig):
    created = rig.client.post(
        "/internal/triggers",
        json={
            "source": "community",
            "external_id": "alias-1",
            "title": "Alias",
            "description": "Sent with the public API field names.",
            "mentioned": True,
            "requester": "user:7",
        },
        headers=machine(),
    )
    assert created.status_code == 200, created.text
    ticket = rig.client.get(
        f"/internal/tickets/{created.json()['ticket_id']}", headers=machine()
    ).json()["ticket"]
    assert ticket["summary"] == "Sent with the public API field names."
    assert ticket["requester"] == "user:7"
    unknown = rig.client.post(
        "/internal/triggers",
        json={"source": "community", "external_id": "alias-2", "text": "ok", "typo": 1},
        headers=machine(),
    )
    assert unknown.status_code == 422


def test_a_manual_ticket_records_the_signed_in_person_as_requester(rig):
    manual = rig.client.post(
        "/internal/tickets",
        json={"title": "Manual", "text": "From the console."},
        headers=signed_in("u2", "member"),
    )
    assert manual.status_code == 200, manual.text
    ticket = rig.client.get(
        f"/internal/tickets/{manual.json()['ticket_id']}", headers=machine()
    ).json()["ticket"]
    assert ticket["requester"] == "u2"


def test_unknown_fields_on_ticket_patch_are_rejected(rig):
    created = rig.client.post(
        "/internal/triggers",
        json={
            "source": "community",
            "external_id": "unknown-patch",
            "title": "Fix",
            "text": "Fix it.",
            "mentioned": True,
        },
        headers=machine(),
    ).json()
    response = rig.client.patch(
        f"/internal/tickets/{created['ticket_id']}",
        json={"acceptance": ["a"], "unknown_field": 1},
        headers=signed_in("u1", "admin"),
    )
    assert response.status_code == 422


def test_reject_closes_a_staged_ticket_without_a_candidate(rig):
    manual = rig.client.post(
        "/internal/tickets",
        json={"title": "Duplicate request", "text": "Already handled."},
        headers=signed_in("u2", "member"),
    )
    assert manual.status_code == 200, manual.text
    ticket_id = manual.json()["ticket_id"]
    rig.conn.execute(
        "INSERT INTO routing_decisions (id, action, state, replay_key, ticket_id, created_at)"
        " VALUES ('hold-close', 'dispatch', 'pending_human', ?, ?, ?)",
        (f"dispatch_confirm:{ticket_id}", ticket_id, time.time()),
    )

    closed = _review(rig, ticket_id, "reject")
    assert closed.status_code == 200, closed.text
    assert closed.json()["status"] == "rejected"
    hold = rig.conn.execute(
        "SELECT state, result FROM routing_decisions WHERE id = 'hold-close'"
    ).fetchone()
    assert hold["state"] == "done" and "cleared" in hold["result"]
    ticket = rig.client.get(
        f"/internal/tickets/{ticket_id}", headers=machine()
    ).json()["ticket"]
    assert ticket["status"] == "rejected"
    decisions = rig.client.get(
        f"/internal/tickets/{ticket_id}/decisions", headers=machine()
    ).json()["decisions"]
    assert decisions and decisions[-1]["decision"] == "reject"
    assert _review(rig, ticket_id, "approve").status_code == 409
    assert _review(rig, ticket_id, "request_changes", comment="x").status_code == 409


def test_cancel_route_closes_a_staged_ticket_without_a_live_dispatch(rig):
    manual = rig.client.post(
        "/internal/tickets",
        json={"title": "Stale request", "text": "No longer needed."},
        headers=signed_in("u2", "member"),
    )
    ticket_id = manual.json()["ticket_id"]

    closed = rig.client.post(
        f"/internal/tickets/{ticket_id}/cancel", headers=signed_in("u1", "admin")
    )
    assert closed.status_code == 200, closed.text
    assert closed.json() == {"cancelled": True, "closed": True}
    ticket = rig.client.get(
        f"/internal/tickets/{ticket_id}", headers=machine()
    ).json()["ticket"]
    assert ticket["status"] == "rejected"
    again = rig.client.post(
        f"/internal/tickets/{ticket_id}/cancel", headers=signed_in("u1", "admin")
    )
    assert (again.status_code, again.json()["detail"]) == (409, "no_live_dispatch")
    unknown = rig.client.post(
        "/internal/tickets/no-such-ticket/cancel", headers=signed_in("u1", "admin")
    )
    assert (unknown.status_code, unknown.json()["detail"]) == (404, "ticket_not_found")


def test_ticket_patch_is_rejected_on_a_closed_ticket(rig):
    manual = rig.client.post(
        "/internal/tickets",
        json={"title": "Closed request", "text": "Rejected already."},
        headers=signed_in("u2", "member"),
    )
    ticket_id = manual.json()["ticket_id"]
    assert _review(rig, ticket_id, "reject").status_code == 200

    response = rig.client.patch(
        f"/internal/tickets/{ticket_id}",
        json={"acceptance": ["rewrite history"]},
        headers=signed_in("u1", "admin"),
    )
    assert (response.status_code, response.json()["detail"]) == (409, "ticket_closed")


def test_review_is_human_only(rig):
    created = rig.client.post(
        "/internal/triggers",
        json={
            "source": "community",
            "external_id": "event-1",
            "title": "Fix it",
            "text": "Fix it.",
            "mentioned": True,
        },
        headers=machine(),
    ).json()
    ticket_id = created["ticket_id"]
    rig.conn.execute("UPDATE tickets SET status = 'review' WHERE id = ?", (ticket_id,))
    assert (
        rig.client.post(
            f"/internal/tickets/{ticket_id}/review",
            json={"decision": "approve"},
            headers=machine(),
        ).status_code
        == 403
    )
    blocked = rig.client.post(
        f"/internal/tickets/{ticket_id}/review",
        json={"decision": "approve"},
        headers=signed_in("u1", "admin"),
    )
    assert (blocked.status_code, blocked.json()["detail"]) == (409, "verification_required")
    now = time.time()
    rig.conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, head_sha, created_at, updated_at)"
        " VALUES ('d-review', ?, 'n1', 'w-review', 'app', 'done', 'sha-review', ?, ?)",
        (ticket_id, now, now),
    )
    rig.conn.execute(
        "INSERT INTO verifications"
        " (id, ticket_id, dispatch_id, head_sha, state, command, exit_code, log_tail, created_at)"
        " VALUES ('v-review', ?, 'd-review', 'sha-review', 'passed', 'make test', 0, 'ok', ?)",
        (ticket_id, now),
    )
    store.create_candidate(
        rig.conn,
        ticket_id=ticket_id,
        dispatch_id="d-review",
        worker_id="w-review",
        repo_target="app",
        base_sha="",
        head_sha="sha-review",
        branch="fix/review",
    )
    approved = rig.client.post(
        f"/internal/tickets/{ticket_id}/review",
        json={"decision": "approve"},
        headers=signed_in("u1", "admin"),
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "done"


def _ticket_in_review(rig, external_id: str = "event-review") -> str:
    created = rig.client.post(
        "/internal/triggers",
        json={
            "source": "community",
            "external_id": external_id,
            "title": "Fix it",
            "text": "Fix it.",
            "mentioned": True,
        },
        headers=machine(),
    ).json()
    ticket_id = created["ticket_id"]
    rig.conn.execute("UPDATE tickets SET status = 'review' WHERE id = ?", (ticket_id,))
    return ticket_id


def _add_dispatch(
    rig, ticket_id, dispatch_id, head_sha, *, created_at=None, pushed=0, pr_url=""
):
    now = time.time() if created_at is None else created_at
    rig.conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, head_sha, pushed,"
        "  pr_url, created_at, updated_at)"
        " VALUES (?, ?, 'n1', ?, 'app', 'done', ?, ?, ?, ?, ?)",
        (
            dispatch_id,
            ticket_id,
            f"w-{dispatch_id}",
            head_sha,
            pushed,
            pr_url,
            now,
            now,
        ),
    )
    if head_sha:
        store.create_candidate(
            rig.conn,
            ticket_id=ticket_id,
            dispatch_id=dispatch_id,
            worker_id=f"w-{dispatch_id}",
            repo_target="app",
            base_sha="",
            head_sha=head_sha,
            branch=f"fix/{dispatch_id}",
        )


def _add_verification(
    rig, ticket_id, verification_id, dispatch_id, head_sha, state, *, created_at=None
):
    now = time.time() if created_at is None else created_at
    rig.conn.execute(
        "INSERT INTO verifications"
        " (id, ticket_id, dispatch_id, head_sha, state, command, exit_code, log_tail, created_at)"
        " VALUES (?, ?, ?, ?, ?, 'make test', 0, 'ok', ?)",
        (verification_id, ticket_id, dispatch_id, head_sha, state, now),
    )


def _review(rig, ticket_id, decision, **extra):
    return rig.client.post(
        f"/internal/tickets/{ticket_id}/review",
        json={"decision": decision, **extra},
        headers=signed_in("u1", "admin"),
    )


@pytest.mark.parametrize("verification_state", [None, "failed", "passed"])
def test_review_policy_gates_approve_but_not_reject(rig, verification_state):
    ticket_id = _ticket_in_review(rig)
    if verification_state is not None:
        _add_dispatch(rig, ticket_id, "d-1", "sha-1", created_at=1)
        _add_verification(rig, ticket_id, "v-1", "d-1", "sha-1", verification_state, created_at=1)
    approved = _review(rig, ticket_id, "approve")
    if verification_state == "passed":
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "done"
    else:
        assert (approved.status_code, approved.json()["detail"]) == (
            409,
            "verification_required",
        )
        rejected = _review(rig, ticket_id, "reject")
        assert rejected.status_code == 200, rejected.text
        assert rejected.json()["status"] == "rejected"


def test_approval_requires_delivery_when_configured(tmp_path):
    rig = make_app(tmp_path, review_require_delivery=True)
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "sha-1", pushed=0)
    _add_verification(rig, ticket_id, "v-1", "d-1", "sha-1", "passed")

    blocked = _review(rig, ticket_id, "approve")
    assert (blocked.status_code, blocked.json()["detail"]) == (409, "delivery_required")

    rig.conn.execute("UPDATE dispatches SET pushed = 1 WHERE id = 'd-1'")
    approved = _review(rig, ticket_id, "approve")
    assert approved.status_code == 200, approved.text


def test_approval_requires_independent_verification_when_configured(tmp_path):
    rig = make_app(tmp_path, review_require_control_verification=True)
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "sha-1")
    _add_verification(rig, ticket_id, "v-1", "d-1", "sha-1", "passed")

    blocked = _review(rig, ticket_id, "approve")
    assert (blocked.status_code, blocked.json()["detail"]) == (
        409,
        "control_verification_required",
    )

    rig.conn.execute(
        "INSERT INTO control_verifications"
        " (id, ticket_id, dispatch_id, head_sha, node_state, state, command, exit_code,"
        "  log_tail, mismatch, created_at)"
        " VALUES ('cv-1', ?, 'd-1', 'sha-1', 'passed', 'passed', 'make test', 0, 'ok', 0, ?)",
        (ticket_id, time.time()),
    )
    approved = _review(rig, ticket_id, "approve")
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "done"


class _PassVerifier:
    name = "fake"

    def verify(self, *, repo_target, head_sha, command=""):
        return VerificationResult(state="passed", head_sha=head_sha)


def test_a_configured_verifier_turns_the_gate_on(tmp_path):
    rig = make_app(tmp_path, verifier=_PassVerifier())
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "sha-1")
    _add_verification(rig, ticket_id, "v-1", "d-1", "sha-1", "passed")

    blocked = _review(rig, ticket_id, "approve")
    assert (blocked.status_code, blocked.json()["detail"]) == (
        409,
        "control_verification_required",
    )


def test_approval_requires_a_recorded_pr_when_a_forge_is_configured(tmp_path):
    from channel_helpers import FakePR

    rig = make_app(tmp_path, pr_service=FakePR())
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "sha-1", pushed=1, pr_url="")
    _add_verification(rig, ticket_id, "v-1", "d-1", "sha-1", "passed")

    blocked = _review(rig, ticket_id, "approve")
    assert (blocked.status_code, blocked.json()["detail"]) == (409, "pr_required")

    rig.conn.execute(
        "UPDATE dispatches SET pr_url = 'https://example.com/pull/1' WHERE id = 'd-1'"
    )
    approved = _review(rig, ticket_id, "approve")
    assert approved.status_code == 200, approved.text


def test_review_never_inherits_an_older_attempts_verification(rig):
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-old", "sha-old", created_at=1)
    _add_verification(rig, ticket_id, "v-old", "d-old", "sha-old", "passed", created_at=1)
    _add_dispatch(rig, ticket_id, "d-new", "sha-new", created_at=2)

    blocked = _review(rig, ticket_id, "approve")
    assert (blocked.status_code, blocked.json()["detail"]) == (409, "verification_required")
    stale = _review(rig, ticket_id, "approve", dispatch_id="d-old", head_sha="sha-old")
    assert (stale.status_code, stale.json()["detail"]) == (409, "review_changed")

    _add_verification(rig, ticket_id, "v-new", "d-new", "sha-new", "passed", created_at=2)
    approved = _review(rig, ticket_id, "approve", dispatch_id="d-new", head_sha="sha-new")
    assert approved.status_code == 200, approved.text


def test_review_requires_the_verification_to_match_the_head(rig):
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "sha-new", created_at=1)
    _add_verification(rig, ticket_id, "v-1", "d-1", "sha-old", "passed", created_at=1)

    blocked = _review(rig, ticket_id, "approve")
    assert (blocked.status_code, blocked.json()["detail"]) == (409, "verification_required")


@pytest.mark.parametrize("current_state", ["passed", "missing"])
def test_late_failure_on_previous_head_does_not_replace_current_receipt(rig, current_state):
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "head-b")
    if current_state == "passed":
        _add_verification(rig, ticket_id, "v-b", "d-1", "head-b", "passed", created_at=1)
    _add_verification(rig, ticket_id, "v-a", "d-1", "head-a", "failed", created_at=2)

    detail = rig.client.get(f"/internal/tickets/{ticket_id}", headers=machine()).json()
    assert detail["receipt"]["state"] == detail["review"]["verification_state"] == current_state
    approve = _review(rig, ticket_id, "approve", dispatch_id="d-1", head_sha="head-b")
    assert approve.status_code == (200 if current_state == "passed" else 409)


def test_review_does_not_mask_a_failed_latest_verification(rig):
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "sha-1", created_at=1)
    _add_verification(rig, ticket_id, "v-pass", "d-1", "sha-1", "passed", created_at=1)
    _add_verification(rig, ticket_id, "v-fail", "d-1", "sha-1", "failed", created_at=2)

    blocked = _review(rig, ticket_id, "approve")
    assert (blocked.status_code, blocked.json()["detail"]) == (409, "verification_required")

    _add_verification(rig, ticket_id, "v-pass-2", "d-1", "sha-1", "passed", created_at=3)
    approved = _review(rig, ticket_id, "approve")
    assert approved.status_code == 200, approved.text


def test_review_from_a_stale_page_requires_a_refresh(rig):
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "sha-1", created_at=1)
    _add_verification(rig, ticket_id, "v-1", "d-1", "sha-1", "passed", created_at=1)

    stale_dispatch = _review(rig, ticket_id, "approve", dispatch_id="d-other", head_sha="sha-1")
    assert (stale_dispatch.status_code, stale_dispatch.json()["detail"]) == (
        409,
        "review_changed",
    )
    stale_head = _review(rig, ticket_id, "approve", dispatch_id="d-1", head_sha="sha-other")
    assert (stale_head.status_code, stale_head.json()["detail"]) == (409, "review_changed")

    approved = _review(rig, ticket_id, "approve", dispatch_id="d-1", head_sha="sha-1")
    assert approved.status_code == 200, approved.text


def test_reject_from_an_old_confirmation_does_not_reject_the_new_candidate(rig):
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "head-a")
    url = f"/internal/tickets/{ticket_id}"
    candidate = rig.client.get(url, headers=machine()).json()["review"]["candidate"]
    rig.conn.execute("UPDATE dispatches SET head_sha = 'head-b' WHERE id = 'd-1'")
    rig.conn.execute("UPDATE candidates SET head_sha = 'head-b' WHERE dispatch_id = 'd-1'")

    stale = _review(
        rig, ticket_id, "reject", dispatch_id=candidate["dispatch_id"], head_sha=candidate["head_sha"]
    )
    assert (stale.status_code, stale.json().get("detail")) == (409, "review_changed")
    assert rig.audit("review") == []
    current = rig.client.get(url, headers=machine()).json()
    assert current["ticket"]["status"] == "review"
    assert current["review"]["verification_state"] == "missing"
    # Legacy clients can still reject without a candidate or a passed check.
    assert _review(rig, ticket_id, "reject").status_code == 200


def test_review_blocks_approve_while_a_followup_is_in_flight(rig):
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "sha-1", created_at=1)
    _add_verification(rig, ticket_id, "v-1", "d-1", "sha-1", "passed", created_at=1)
    thread_id = rig.conn.execute(
        "SELECT thread_id FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()["thread_id"]
    now = time.time()
    rig.conn.execute(
        "INSERT INTO workers"
        " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen, created_at, updated_at)"
        " VALUES ('w-follow', 'n1', 'app', ?, ?, 'busy', ?, ?, ?)",
        (ticket_id, thread_id, now, now, now),
    )
    rig.conn.execute(
        "UPDATE thread_bindings SET worker_id = 'w-follow'"
        " WHERE thread_id = ? AND work_kind = 'ticket' AND work_id = ?"
        " AND state = 'active' AND mode = 'write'",
        (thread_id, ticket_id),
    )
    rig.conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, thread_id, state, ticket_id, worker_id, created_at, updated_at)"
        " VALUES ('trg-follow', 'community', 'follow-1', ?, 'delivering', ?, 'w-follow', ?, ?)",
        (thread_id, ticket_id, now, now),
    )

    blocked = _review(rig, ticket_id, "approve")
    assert (blocked.status_code, blocked.json()["detail"]) == (409, "followup_pending")
    rejected = _review(rig, ticket_id, "reject")
    assert rejected.status_code == 200, rejected.text


def test_review_does_not_invent_an_accepted_followup_state(rig):
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "sha-1", created_at=1)
    _add_verification(rig, ticket_id, "v-1", "d-1", "sha-1", "passed", created_at=1)
    thread_id = rig.conn.execute(
        "SELECT thread_id FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()["thread_id"]
    now = time.time()
    rig.conn.execute(
        "INSERT INTO workers"
        " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen, created_at, updated_at)"
        " VALUES ('w-follow', 'n1', 'app', ?, ?, 'busy', ?, ?, ?)",
        (ticket_id, thread_id, now, now, now),
    )
    rig.conn.execute(
        "UPDATE thread_bindings SET worker_id = 'w-follow'"
        " WHERE thread_id = ? AND work_kind = 'ticket' AND work_id = ?"
        " AND state = 'active' AND mode = 'write'",
        (thread_id, ticket_id),
    )
    rig.conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, thread_id, state, ticket_id, worker_id, created_at, updated_at)"
        " VALUES ('trg-accepted', 'community', 'follow-2', ?, 'accepted', ?, 'w-follow', ?, ?)",
        (thread_id, ticket_id, now, now),
    )

    approved = _review(rig, ticket_id, "approve")
    assert approved.status_code == 200, approved.text


def test_foreign_followup_on_the_same_thread_does_not_block(rig):
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "sha-1", created_at=1)
    _add_verification(rig, ticket_id, "v-1", "d-1", "sha-1", "passed", created_at=1)
    thread_id = rig.conn.execute(
        "SELECT thread_id FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()["thread_id"]
    now = time.time()
    rig.conn.execute(
        "INSERT INTO tickets"
        " (id, code, thread_id, title, source, external_id, status, created_at, updated_at)"
        " VALUES ('t-foreign', 'SK-FOREIGN', ?, 'Another ticket', 'community',"
        " 'event-foreign', 'running', ?, ?)",
        (thread_id, now, now),
    )
    rig.conn.execute(
        "INSERT INTO workers"
        " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen, created_at, updated_at)"
        " VALUES ('w-foreign', 'n1', 'app', 't-foreign', ?, 'busy', ?, ?, ?)",
        (thread_id, now, now, now),
    )
    rig.conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, thread_id, state, ticket_id, worker_id, created_at, updated_at)"
        " VALUES ('trg-foreign', 'community', 'follow-foreign', ?, 'delivering',"
        " 't-foreign', 'w-foreign', ?, ?)",
        (thread_id, now, now),
    )

    approved = _review(rig, ticket_id, "approve")
    assert approved.status_code == 200, approved.text


def test_review_distinguishes_an_empty_candidate_from_an_omitted_one(rig):
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "sha-1", created_at=1)
    _add_verification(rig, ticket_id, "v-1", "d-1", "sha-1", "passed", created_at=1)

    empty = _review(rig, ticket_id, "approve", dispatch_id="", head_sha="")
    assert (empty.status_code, empty.json()["detail"]) == (409, "review_changed")

    omitted = _review(rig, ticket_id, "approve")
    assert omitted.status_code == 200, omitted.text


def test_review_accepts_an_explicit_empty_candidate_when_policy_allows(tmp_path):
    rig = make_app(tmp_path, review_require_verification=False)
    ticket_id = _ticket_in_review(rig)

    approved = _review(rig, ticket_id, "approve", dispatch_id="", head_sha="")
    assert approved.status_code == 200, approved.text


def test_review_audits_the_actual_candidate_and_policy_once(rig):
    ticket_id = _ticket_in_review(rig)
    _add_dispatch(rig, ticket_id, "d-1", "sha-1", created_at=1)
    _add_verification(rig, ticket_id, "v-1", "d-1", "sha-1", "passed", created_at=1)

    candidate_id = rig.conn.execute(
        "SELECT current_candidate_id FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()["current_candidate_id"]
    approved = _review(rig, ticket_id, "approve", dispatch_id="d-1", head_sha="sha-1")
    assert approved.status_code == 200, approved.text
    audits = rig.audit("review")
    assert len(audits) == 1
    assert audits[0]["actor"] == "u1"
    assert audits[0]["detail"] == {
        "ticket_id": ticket_id,
        "decision": "approve",
        "candidate_id": candidate_id,
        "dispatch_id": "d-1",
        "head_sha": "sha-1",
        "verification_state": "passed",
        "require_verification": True,
        "control_verification_state": "missing",
        "require_control_verification": False,
        "status": "done",
    }


def test_review_can_approve_without_verification_when_policy_is_disabled(tmp_path):
    rig = make_app(tmp_path, review_require_verification=False)
    ticket_id = _ticket_in_review(rig)

    approved = _review(rig, ticket_id, "approve")
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "done"


def test_router_chat_is_the_human_interface(rig):
    assert (
        rig.client.post(
            "/internal/router/chat", json={"message": "hi"}, headers=machine()
        ).status_code
        == 403
    )
    reply = rig.client.post(
        "/internal/router/chat",
        json={"session_id": "primary", "message": "hi"},
        headers=signed_in("u1", "admin"),
    )
    assert reply.status_code == 200
    assert "No model is configured" in reply.json()["reply"]
    thread = rig.client.get(
        "/internal/router/thread/primary", headers=signed_in("u2", "member")
    ).json()["messages"]
    assert [item["role"] for item in thread] == ["user", "assistant"]


def test_router_sessions_list_titles_and_order(rig):
    now = time.time()
    for index, (session, text, stamp) in enumerate(
        [("s-old", "early question", now - 60), ("s-new", "latest question", now)]
    ):
        rig.conn.execute(
            "INSERT INTO router_sessions (id, summary, created_at, updated_at)"
            " VALUES (?, '', ?, ?)",
            (session, stamp, stamp),
        )
        rig.conn.execute(
            "INSERT INTO router_messages (id, session_id, role, content, created_at)"
            " VALUES (?, ?, 'user', ?, ?)",
            (f"m-u-{index}", session, text, stamp),
        )
        rig.conn.execute(
            "INSERT INTO router_messages (id, session_id, role, content, created_at)"
            " VALUES (?, ?, 'assistant', 'ok', ?)",
            (f"m-a-{index}", session, stamp + 1),
        )
    body = rig.client.get("/internal/router/sessions", headers=machine()).json()
    sessions = body["sessions"]
    assert [item["id"] for item in sessions] == ["s-new", "s-old"]
    assert sessions[0]["first_user"] == "latest question"
    assert sessions[0]["message_count"] == 2


def test_turn_upload_and_conflict(rig):
    client = rig.client
    body = {
        "source": "community",
        "external_id": "event-1",
        "title": "Fix it",
        "text": "Fix it.",
        "mentioned": True,
    }
    trigger = client.post("/internal/triggers", json=body, headers=machine()).json()
    ticket_id = trigger["ticket_id"]
    now = time.time()
    rig.conn.execute(
        "INSERT INTO workers"
        " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen, created_at, updated_at)"
        " SELECT 'w-1', 'n1', 'app', id, thread_id, 'idle', ?, ?, ? FROM tickets WHERE id = ?",
        (now, now, now, ticket_id),
    )
    payload = {
        "worker_id": "w-1",
        "ticket_id": ticket_id,
        "turn_index": 0,
        "data": base64.b64encode(b'{"turn":0}').decode(),
    }
    node_headers = {"X-Skein-Node-Token": "unit-node-token"}
    assert client.post("/internal/worker/turn", json=payload, headers=node_headers).status_code == 200
    assert client.post("/internal/worker/turn", json=payload, headers=node_headers).status_code == 200
    payload["data"] = base64.b64encode(b"other").decode()
    assert client.post("/internal/worker/turn", json=payload, headers=node_headers).status_code == 409
    payload["turn_index"] = 1
    payload["data"] = "not base64!"
    assert client.post("/internal/worker/turn", json=payload, headers=node_headers).status_code == 400


# --- WP-6: the console follow-up route -----------------------------------------


def _review_ticket_id(rig):
    """The ticket the subscribed worker is holding, now in review."""
    return str(
        rig.conn.execute(
            "SELECT work_id FROM thread_bindings"
            " WHERE state = 'active' AND mode = 'write' AND worker_id <> ''"
            " ORDER BY created_at DESC LIMIT 1"
        ).fetchone()[0]
    )


def test_console_followup_is_idempotent_per_client_id(rig):
    subscribed_worker(rig.client, rig.conn)
    ticket_id = _review_ticket_id(rig)
    body = {"text": "Please also cover the empty case.", "client_id": "c1"}

    first = rig.client.post(f"/internal/tickets/{ticket_id}/followup", json=body, headers=machine())
    assert first.status_code == 200, first.text
    created = first.json()
    assert created["created"] is True
    assert created["ticket_id"] == ticket_id

    again = rig.client.post(f"/internal/tickets/{ticket_id}/followup", json=body, headers=machine())
    assert again.status_code == 200, again.text
    assert again.json()["created"] is False
    rows = rig.conn.execute(
        "SELECT COUNT(*) FROM triggers WHERE source = 'console' AND external_id = ?",
        (f"{ticket_id}:c1",),
    ).fetchone()[0]
    assert rows == 1

    other = rig.client.post(
        f"/internal/tickets/{ticket_id}/followup",
        json={"text": "One more thing.", "client_id": "c2"},
        headers=machine(),
    )
    assert other.status_code == 200
    assert other.json()["created"] is True


def test_console_followup_on_a_closed_ticket_is_refused(rig):
    subscribed_worker(rig.client, rig.conn)
    ticket_id = _review_ticket_id(rig)
    rig.conn.execute(
        "UPDATE tickets SET status = 'done' WHERE id = ?", (ticket_id,)
    )
    rig.conn.commit()
    refused = rig.client.post(
        f"/internal/tickets/{ticket_id}/followup",
        json={"text": "hello?", "client_id": "c9"},
        headers=machine(),
    )
    assert refused.status_code == 409
    assert refused.json()["detail"] == "ticket_closed"


def test_console_followup_needs_operate_and_valid_body(rig):
    subscribed_worker(rig.client, rig.conn)
    ticket_id = _review_ticket_id(rig)
    url = f"/internal/tickets/{ticket_id}/followup"
    assert (
        rig.client.post(url, json={"text": "x", "client_id": "c1"},
                        headers=signed_in("u2", "member")).status_code
        == 403
    )
    for bad in ({"text": "", "client_id": "c1"}, {"text": "x", "client_id": ""}):
        assert rig.client.post(url, json=bad, headers=machine()).status_code == 422
    missing = rig.client.post(
        "/internal/tickets/nope/followup",
        json={"text": "x", "client_id": "c1"},
        headers=machine(),
    )
    assert missing.status_code == 404


def test_console_followup_when_transport_is_unavailable_is_503(rig):
    subscribed_worker(rig.client, rig.conn)
    ticket_id = _review_ticket_id(rig)
    rig.client.app.state.hub._sockets.pop("n1")
    blocked = rig.client.post(
        f"/internal/tickets/{ticket_id}/followup",
        json={"text": "Please continue.", "client_id": "c1"},
        headers=machine(),
    )
    assert blocked.status_code == 503
    row = rig.conn.execute(
        "SELECT state FROM triggers WHERE source = 'console' AND external_id = ?",
        (f"{ticket_id}:c1",),
    ).fetchone()
    assert row is not None


def test_node_drain_and_resume_routes(tmp_path):
    from skein import scheduler

    rig = make_app(tmp_path)
    scheduler.upsert_node(
        rig.conn, "n1", repo_targets=["app"], capabilities=["steer", "verify"]
    )
    denied = rig.client.post(
        "/internal/nodes/n1/drain", headers=signed_in("u2", "member")
    )
    assert denied.status_code == 403
    drained = rig.client.post(
        "/internal/nodes/n1/drain", headers=signed_in("u1", "admin")
    )
    assert drained.status_code == 200
    assert drained.json()["status"] == "draining"
    listed = rig.client.get("/internal/nodes", headers=machine())
    assert listed.json()["nodes"][0]["status"] == "draining"
    scheduler.touch(rig.conn, "n1")
    assert (
        rig.conn.execute("SELECT status FROM nodes WHERE id = 'n1'").fetchone()[0]
        == "draining"
    )
    resumed = rig.client.post(
        "/internal/nodes/n1/resume", headers=machine()
    )
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "online"
    assert rig.client.post("/internal/nodes/missing/drain", headers=machine()).status_code == 404
    assert rig.audit("node.drain")[0]["detail"]["node_id"] == "n1"


def test_report_decision_endpoint_resolves_with_reviewer_permission(rig):
    created = rig.client.post(
        "/internal/triggers",
        json={
            "source": "community",
            "external_id": "event-report",
            "title": "Reported ticket",
            "text": "Something needs a decision.",
            "mentioned": True,
        },
        headers=machine(),
    ).json()
    ticket_id = created["ticket_id"]
    recorded = routing.record_worker_report(
        rig.conn,
        ticket_id=ticket_id,
        worker_id="w-report",
        dispatch_id="d-report",
        report={
            "kind": "proposal",
            "severity": "warning",
            "summary": "Scope needs to change",
            "proposal": {"scope": {"allow": ["backend/**"], "deny": []}},
            "needs_decision": True,
        },
    )
    assert recorded is not None
    report_id = recorded["decision"]["id"]
    assert rig.client.post(
        f"/internal/reports/{report_id}/decision",
        json={"decision": "approve"},
        headers=machine(),
    ).status_code == 403
    assert rig.client.post(
        f"/internal/reports/{report_id}/decision",
        json={"decision": "approve"},
        headers=signed_in("u2", "member"),
    ).status_code == 403
    approved = rig.client.post(
        f"/internal/reports/{report_id}/decision",
        json={"decision": "approve", "note": "Approved by owner"},
        headers=signed_in("u1", "admin"),
    )
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["report"]["state"] == "done"
    assert body["report"]["resolution"]["decision"] == "approve"
    assert body["report"]["resolution"]["instruction"] == "Approved by owner"
    assert body["applied"] == {"scope": {"allow": ["backend/**"], "deny": []}}
    ticket = rig.conn.execute(
        "SELECT scope FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()
    assert json.loads(ticket["scope"]) == {"allow": ["backend/**"], "deny": []}
    assert any(item["action"] == "report.apply" for item in rig.audit("report.apply"))
    memory_row = rig.conn.execute(
        "SELECT content, tags FROM memories WHERE key = ?",
        (f"report-decision:{report_id}",),
    ).fetchone()
    assert memory_row is not None
    assert "Report decision" in memory_row["content"]
    assert "approve" in json.loads(memory_row["tags"])
    again = rig.client.post(
        f"/internal/reports/{report_id}/decision",
        json={"decision": "reject"},
        headers=signed_in("u1", "admin"),
    )
    assert (again.status_code, again.json()["detail"]) == (409, "report_already_resolved")


def test_list_worker_reports_route_filters_and_redacts(rig):
    ticket_id = _ticket_in_review(rig)
    _record_report(rig.conn, ticket_id, "proposal", "scope conflict", needs_decision=True)
    _record_report(rig.conn, ticket_id, "concern", "cleanup note", needs_decision=False)
    listed = rig.client.get("/internal/reports", headers=signed_in("u2", "member"))
    assert listed.status_code == 200
    reports = listed.json()["reports"]
    assert len(reports) == 2
    assert reports[0]["ticket_id"] == ticket_id
    assert reports[0]["kind"] == "concern"
    filtered = rig.client.get(
        "/internal/reports?state=pending_human", headers=signed_in("u2", "member")
    ).json()["reports"]
    assert len(filtered) == 1 and filtered[0]["state"] == "pending_human"
    assert rig.client.get("/internal/reports").status_code == 401


def _record_report(conn, ticket_id, kind, summary, *, needs_decision):
    return routing.record_worker_report(
        conn,
        ticket_id=ticket_id,
        worker_id="w-listing",
        dispatch_id="d-listing",
        report={
            "kind": kind,
            "severity": "warning",
            "summary": summary,
            "proposal": {"summary": "next step " + summary},
            "needs_decision": needs_decision,
        },
    )
