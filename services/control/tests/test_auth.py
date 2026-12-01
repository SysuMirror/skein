"""Auth middleware and the external authenticators. No built-in login remains."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest
from helpers import machine, make_app, signed_in

from skein.auth import AuthRejected
from skein.auth_providers import build
from skein.auth_providers.headers import HeaderAuthenticator
from skein.auth_providers.http import HTTPAuthenticator
from skein.config import Config


def http_config(**overrides) -> Config:
    env = {
        "SKEIN_AUTH_PROVIDER": "http",
        "SKEIN_AUTH_VERIFY_URL": "https://auth.example.com/session/verify",
        "SKEIN_AUTH_REVOKE_URL": "https://auth.example.com/session/revoke",
        "SKEIN_AUTH_SESSION_COOKIE": "ext_sid",
        "SKEIN_AUTH_LOGIN_URL": "https://auth.example.com/login",
        "SKEIN_AUTH_LOGOUT_URL": "https://auth.example.com/logout",
        "SKEIN_AUTH_DEFAULT_ROLE": "member",
        **overrides,
    }
    return Config.from_env(env)


def mock_auth(handler):
    return HTTPAuthenticator(
        http_config(),
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def test_middleware_requires_identity_and_accepts_machine_tokens(tmp_path):
    rig = make_app(tmp_path)
    assert rig.client.get("/internal/summary").status_code == 401
    assert rig.client.get("/internal/summary", headers=machine()).status_code == 200
    assert (
        rig.client.get(
            "/internal/summary", headers={"Authorization": "Bearer skein_ct_bad"}
        ).status_code
        == 403
    )
    assert rig.client.get("/health/live").status_code == 200


def test_no_authenticator_closes_human_routes_but_not_machines(tmp_path):
    rig = make_app(tmp_path, authenticator=None)
    refused = rig.client.get("/internal/summary")
    assert (refused.status_code, refused.json()["detail"]) == (503, "auth_not_configured")
    assert rig.client.get("/internal/summary", headers=machine()).status_code == 200
    assert rig.client.get("/api/session").json()["provider"] == ""


def test_session_probe_and_logout_use_the_external_provider(tmp_path):
    rig = make_app(tmp_path)
    assert rig.client.get("/api/session").json()["provider"] == "headers"
    session = rig.client.get("/api/session", headers=signed_in("u1", "admin")).json()
    assert session["user"]["sub"] == "u1"
    assert session["user"]["role"] == "admin"
    assert rig.client.post("/api/session/logout").json() == {
        "ok": True,
        "logout_url": "",
    }


def header_principal(auth: HeaderAuthenticator, headers: dict[str, str]):
    request = SimpleNamespace(headers=headers, cookies={})
    return asyncio.run(auth.authenticate(request))


def test_header_provider_requires_the_proxy_secret():
    config = Config.from_env(
        {
            "SKEIN_AUTH_PROVIDER": "headers",
            "SKEIN_AUTH_PROXY_SECRET": "proxy-secret",
            "SKEIN_AUTH_DEFAULT_ROLE": "member",
        }
    )
    auth = HeaderAuthenticator(config)
    assert header_principal(auth, {"X-Forwarded-User": "u1"}) is None
    principal = header_principal(
        auth,
        {"X-Forwarded-User": "u1", "X-Skein-Auth-Secret": "proxy-secret"},
    )
    assert principal is not None and principal.role == "member"


def test_header_mapping_roles():
    config = Config.from_env(
        {
            "SKEIN_AUTH_PROVIDER": "headers",
            "SKEIN_AUTH_OWNER_GROUPS": "owners",
            "SKEIN_AUTH_ADMIN_GROUPS": "admins",
            "SKEIN_AUTH_DEFAULT_ROLE": "",
        }
    )
    auth = HeaderAuthenticator(config)

    assert (
        header_principal(
            auth, {"X-Forwarded-User": "u1", "X-Forwarded-Groups": "owners"}
        ).role
        == "owner"
    )
    assert (
        header_principal(
            auth, {"X-Forwarded-User": "u2", "X-Forwarded-Groups": "admins"}
        ).role
        == "admin"
    )
    assert (
        header_principal(
            auth, {"X-Forwarded-User": "u3", "X-Forwarded-Role": "member"}
        ).role
        == "member"
    )
    with pytest.raises(AuthRejected) as rejected:
        header_principal(auth, {"X-Forwarded-User": "u4"})
    assert rejected.value.code == "not_authorized"


def test_http_provider_verifies_a_session_and_caches_it(tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        body = json.loads(request.content or b"{}")
        if body.get("session") == "good":
            return httpx.Response(
                200,
                json={"user": {"sub": "u1", "name": "Ada", "email": "ada@example.com",
                                "is_admin": True, "internal": True}},
            )
        return httpx.Response(401)

    auth = mock_auth(handler)
    rig = make_app(tmp_path, authenticator=auth)
    rig.client.cookies.set("ext_sid", "good")
    assert rig.client.get("/internal/summary").status_code == 200
    assert rig.client.get("/internal/summary").status_code == 200
    assert len(calls) == 1
    session = rig.client.get("/api/session").json()
    assert session["user"]["role"] == "admin"
    assert session["login_url"] == "https://auth.example.com/login"


def test_http_provider_rejects_invalid_and_unavailable_sessions(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        if body.get("session") == "down":
            return httpx.Response(503)
        return httpx.Response(401)

    auth = mock_auth(handler)
    rig = make_app(tmp_path, authenticator=auth)
    rig.client.cookies.set("ext_sid", "bad")
    assert rig.client.get("/internal/summary").status_code == 401
    rig.client.cookies.set("ext_sid", "down")
    response = rig.client.get("/internal/summary")
    assert (response.status_code, response.json()["detail"]) == (503, "auth_unavailable")


def test_http_provider_can_require_internal_and_revoke_on_logout(tmp_path):
    revoked = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/revoke"):
            revoked.append(request)
            return httpx.Response(204)
        body = (
            parse_qs(request.content.decode())
            if request.url.path.endswith("/verify")
            else json.loads(request.content or b"{}")
        )
        if body.get("session") == ["outsider"]:
            return httpx.Response(200, json={"user": {"sub": "u3", "internal": False}})
        return httpx.Response(200, json={"user": {"sub": "u1", "internal": True}})

    auth = HTTPAuthenticator(
        http_config(SKEIN_AUTH_REQUIRE_INTERNAL="1", SKEIN_AUTH_VERIFY_FORMAT="form"),
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    rig = make_app(tmp_path, authenticator=auth)
    rig.client.cookies.set("ext_sid", "outsider")
    response = rig.client.get("/internal/summary")
    assert (response.status_code, response.json()["detail"]) == (403, "not_internal")
    rig.client.cookies.set("ext_sid", "good")
    assert rig.client.get("/internal/summary").status_code == 200
    logout = rig.client.post("/api/session/logout").json()
    assert logout["logout_url"] == "https://auth.example.com/logout"
    assert revoked


def test_build_selects_builtins_and_rejects_unknown_providers(tmp_path, monkeypatch):
    assert build(Config.from_env({})) is None
    assert isinstance(
        build(Config.from_env({"SKEIN_AUTH_PROVIDER": "headers"})), HeaderAuthenticator
    )
    assert isinstance(build(http_config()), HTTPAuthenticator)
    with pytest.raises(ValueError, match="SKEIN_AUTH_PROVIDER"):
        Config.from_env({"SKEIN_AUTH_PROVIDER": "nope"})


def test_module_plugin_is_loaded(tmp_path, monkeypatch):
    (tmp_path / "my_auth.py").write_text(
        "from skein.auth import Principal\n"
        "class Auth:\n"
        "    name = 'custom'\n"
        "    async def authenticate(self, request):\n"
        "        return Principal(sub='p1', role='member', provider='custom')\n"
        "def build(config):\n"
        "    return Auth()\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    authenticator = build(
        Config.from_env({"SKEIN_AUTH_PROVIDER": "module:my_auth:build"})
    )
    assert authenticator is not None and authenticator.name == "custom"
