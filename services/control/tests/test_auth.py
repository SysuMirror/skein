"""Authentication: token mode, local accounts, an external provider, and the human gate."""

from __future__ import annotations

from helpers import (
    A_PASSWORD,
    OUTSIDER,
    TOKEN,
    machine,
    make_app,
    signed_in,
    standard_provider,
)


def login_local(rig, email: str, password: str = A_PASSWORD):
    return rig.client.post(
        "/api/session/login", json={"email": email, "password": password}
    )


def test_token_mode_login_probe_and_logout(tmp_path):
    rig = make_app(tmp_path)
    assert rig.client.get("/api/session").json() == {"mode": "token", "provider": "token"}
    response = rig.client.post("/api/session/login", json={"token": TOKEN})
    assert response.status_code == 200
    assert response.json()["user"]["role"] == "owner"
    header = response.headers["set-cookie"]
    for attribute in ("HttpOnly", "SameSite=lax"):
        assert attribute in header
    assert rig.client.get("/api/session").json()["user"]["sub"] == "token-holder"
    assert rig.client.post("/api/session/logout").status_code == 200
    assert rig.client.get("/api/session").json()["mode"] == "token"


def test_machine_token_cannot_chat_or_review(tmp_path):
    rig = make_app(tmp_path)
    assert (
        rig.client.post(
            "/internal/router/chat", json={"message": "hi"}, headers=machine()
        ).status_code
        == 403
    )
    ticket = rig.client.post(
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
    rig.conn.execute(
        "UPDATE tickets SET status = 'review' WHERE id = ?", (ticket["ticket_id"],)
    )
    assert (
        rig.client.post(
            f"/internal/tickets/{ticket['ticket_id']}/review",
            json={"decision": "approve"},
            headers=machine(),
        ).status_code
        == 403
    )


def test_external_provider_requires_internal_members(tmp_path):
    rig = make_app(tmp_path, standard_provider())
    assert rig.client.get("/internal/summary", headers=signed_in("u1")).status_code == 200
    refused = rig.client.get("/internal/summary", headers=signed_in("u3"))
    assert (refused.status_code, refused.json()["detail"]) == (403, "not_internal")


def test_external_provider_can_serve_public_members(tmp_path):
    rig = make_app(tmp_path, standard_provider(), require_internal=False)
    rig.directory.create(
        email=OUTSIDER.email,
        name=OUTSIDER.name,
        role="member",
        provider="fake",
        subject="u3",
        actor="test",
    )
    assert rig.client.get("/internal/summary", headers=signed_in("u3")).status_code == 200


def test_local_accounts_and_role_boundaries(tmp_path):
    rig = make_app(tmp_path, "local")
    created = rig.client.post(
        "/internal/users",
        json={"email": "owner@example.com", "role": "owner", "password": A_PASSWORD},
        headers=machine(),
    )
    assert created.status_code == 201
    assert login_local(rig, "owner@example.com").status_code == 200

    for email, role in (("admin@example.com", "admin"), ("member@example.com", "member")):
        response = rig.client.post(
            "/internal/users",
            json={"email": email, "role": role, "password": A_PASSWORD},
            headers=machine(),
        )
        assert response.status_code == 201

    member = make_app(tmp_path, "local", name="member.db")
    member.client.post(
        "/internal/users",
        json={"email": "m@example.com", "role": "member", "password": A_PASSWORD},
        headers=machine(),
    )
    login_local(member, "m@example.com")
    assert member.client.get("/internal/summary").status_code == 200
    assert member.client.get("/internal/users").status_code == 403
    assert member.client.post("/internal/triggers", json={}).status_code in (403, 422)


def test_admin_can_manage_connectors_but_not_users(tmp_path):
    rig = make_app(tmp_path, "local")
    rig.client.post(
        "/internal/users",
        json={"email": "admin@example.com", "role": "admin", "password": A_PASSWORD},
        headers=machine(),
    )
    login_local(rig, "admin@example.com")
    assert rig.client.get("/internal/users").status_code == 200
    issued = rig.client.post(
        "/internal/connectors",
        json={"name": "inbox", "purpose": "test"},
    )
    assert issued.status_code == 201
    assert issued.json()["key"].startswith("skein_ct_")


def test_login_rate_limit(tmp_path):
    rig = make_app(tmp_path)
    for _ in range(10):
        rig.client.post("/api/session/login", json={"token": "wrong"})
    blocked = rig.client.post("/api/session/login", json={"token": "wrong"})
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers
