"""Shared test utilities: build the app around a scripted agent core and trusted identities."""

from __future__ import annotations

from dataclasses import dataclass

from agent_helpers import PlanFirstWorker, ScriptedModel
from fastapi.testclient import TestClient

from skein.agent import AgentStore, SuperAgent
from skein.api import create_app
from skein.auth import Authenticator, Principal
from skein.auth_providers.headers import HeaderAuthenticator
from skein.config import Config

TOKEN = "unit-token"
DEFAULT = object()

ADMIN = Principal(sub="u1", name="张三", email="a@example.com", role="admin")
MEMBER = Principal(sub="u2", name="李四", email="b@example.com", role="member")
OUTSIDER = Principal(sub="u3", name="王五", email="x@example.com", role="member")
OWNER = Principal(sub="u9", name="老板", email="root@example.com", role="owner")


def header_config(**overrides) -> Config:
    env = {
        "SKEIN_AUTH_PROVIDER": "headers",
        "SKEIN_AUTH_DEFAULT_ROLE": "member",
        **overrides,
    }
    return Config.from_env(env)


def default_authenticator() -> HeaderAuthenticator:
    return HeaderAuthenticator(header_config())


@dataclass
class Rig:
    client: TestClient
    agent: SuperAgent
    authenticator: Authenticator | None
    config: Config


def make_app(
    tmp_path,
    authenticator=DEFAULT,
    *,
    name: str = "agent.db",
    agent: SuperAgent | None = None,
    driver=None,
    model_client=None,
    config: Config | None = None,
    **kwargs,
) -> Rig:
    if agent is None:
        driver = driver or PlanFirstWorker()
        agent = SuperAgent(
            AgentStore.open(tmp_path / name),
            model_client=model_client or ScriptedModel([]),
            driver=driver,
        )
        driver.core = agent
    if authenticator is DEFAULT:
        authenticator = default_authenticator()
    app = create_app(
        agent,
        token=kwargs.pop("token", TOKEN),
        authenticator=authenticator,
        **kwargs,
    )
    return Rig(TestClient(app), agent, authenticator, config or header_config())


def machine(token: str = TOKEN) -> dict[str, str]:
    return {"X-Skein-Token": token}


def signed_in(sub: str, role: str = "member", groups: str = "") -> dict[str, str]:
    """Headers understood by HeaderAuthenticator."""
    headers = {
        "X-Forwarded-User": sub,
        "X-Forwarded-Role": role,
    }
    if groups:
        headers["X-Forwarded-Groups"] = groups
    return headers
