import pytest

from skein.__main__ import build_agent
from skein.agent import SuperAgent
from skein.agent.local_driver import LocalWorktreeWorkerDriver
from skein.auth_providers import build as build_login
from skein.config import Config


def test_zero_config_defaults():
    cfg = Config.from_env({})
    assert cfg.db_path == "data/skein.db"
    assert cfg.token == ""
    assert cfg.agent_worker == "off"
    assert cfg.agent_command == []
    assert cfg.agent_env == ()
    assert cfg.llm_base == "" and cfg.agent_model == ""
    assert cfg.auth_provider == ""
    assert cfg.api_docs is False


def test_agent_worker_requires_repo_and_command():
    local = {
        "SKEIN_AGENT_WORKER": "local",
        "SKEIN_AGENT_REPO": "/srv/repos/app",
        "SKEIN_AGENT_COMMAND": '["agent-cli", "run", "{prompt}"]',
    }
    with pytest.raises(ValueError, match="SKEIN_AGENT_WORKER must be one of"):
        Config.from_env({"SKEIN_AGENT_WORKER": "cloud"})
    with pytest.raises(ValueError, match="requires SKEIN_AGENT_REPO and SKEIN_AGENT_COMMAND"):
        Config.from_env({**local, "SKEIN_AGENT_COMMAND": "[]"})
    with pytest.raises(ValueError, match="requires SKEIN_AGENT_REPO and SKEIN_AGENT_COMMAND"):
        Config.from_env({**local, "SKEIN_AGENT_REPO": ""})
    with pytest.raises(ValueError, match="SKEIN_AGENT_COMMAND must be a JSON array"):
        Config.from_env({**local, "SKEIN_AGENT_COMMAND": '"agent"'})
    with pytest.raises(ValueError, match="SKEIN_AGENT_TIMEOUT"):
        Config.from_env({"SKEIN_AGENT_TIMEOUT": "0"})
    with pytest.raises(ValueError, match="SKEIN_AGENT_VERIFY_TIMEOUT"):
        Config.from_env({"SKEIN_AGENT_VERIFY_TIMEOUT": "0"})
    cfg = Config.from_env(
        {
            **local,
            "SKEIN_AGENT_ENV": "WORKER_MODEL_BASE, WORKER_MODEL_KEY",
            "SKEIN_AGENT_TIMEOUT": "60",
            "SKEIN_AGENT_VERIFY": " pytest -q ",
            "SKEIN_AGENT_MODEL": " qwen ",
            "SKEIN_DB": "/var/lib/skein/skein.db",
        }
    )
    assert cfg.agent_worker == "local"
    assert cfg.agent_command == ["agent-cli", "run", "{prompt}"]
    assert cfg.agent_env == ("WORKER_MODEL_BASE", "WORKER_MODEL_KEY")
    assert cfg.agent_timeout_s == 60.0 and cfg.agent_verify_timeout_s == 300.0
    assert cfg.agent_verify == "pytest -q" and cfg.agent_model == "qwen"
    assert cfg.db_path == "/var/lib/skein/skein.db"


def test_model_budget_and_request_extras_come_from_the_environment():
    cfg = Config.from_env({})
    assert cfg.llm_max_tokens == 1200
    assert cfg.llm_extra_body == {}
    cfg = Config.from_env(
        {
            "SKEIN_LLM_MAX_TOKENS": "3000",
            "SKEIN_LLM_EXTRA_BODY": '{"chat_template_kwargs":{"enable_thinking":false}}',
        }
    )
    assert cfg.llm_max_tokens == 3000
    assert cfg.llm_extra_body == {"chat_template_kwargs": {"enable_thinking": False}}


def test_http_auth_requires_a_verify_url_and_cookie():
    cfg = Config.from_env(
        {
            "SKEIN_AUTH_PROVIDER": "http",
            "SKEIN_AUTH_VERIFY_URL": "https://auth.example.com/verify",
            "SKEIN_AUTH_SESSION_COOKIE": "sid",
            "SKEIN_AUTH_OWNER_GROUPS": "owners, staff",
            "SKEIN_AUTH_DEFAULT_ROLE": "member",
        }
    )
    assert cfg.auth_provider == "http"
    assert cfg.auth_session_cookie == "sid"
    assert cfg.auth_owner_groups == ("owners", "staff")


def test_http_auth_rejects_incomplete_configuration():
    with pytest.raises(ValueError, match="SKEIN_AUTH_VERIFY_URL"):
        Config.from_env(
            {
                "SKEIN_AUTH_PROVIDER": "http",
                "SKEIN_AUTH_SESSION_COOKIE": "sid",
            }
        )
    with pytest.raises(ValueError, match="SKEIN_AUTH_SESSION_COOKIE"):
        Config.from_env(
            {
                "SKEIN_AUTH_PROVIDER": "http",
                "SKEIN_AUTH_VERIFY_URL": "https://auth.example.com/verify",
            }
        )
    with pytest.raises(ValueError, match="SKEIN_AUTH_PROVIDER"):
        Config.from_env({"SKEIN_AUTH_PROVIDER": "magic"})


def test_auth_role_and_format_are_validated():
    with pytest.raises(ValueError, match="SKEIN_AUTH_VERIFY_FORMAT"):
        Config.from_env(
            {
                "SKEIN_AUTH_PROVIDER": "http",
                "SKEIN_AUTH_VERIFY_URL": "https://auth.example.com/verify",
                "SKEIN_AUTH_SESSION_COOKIE": "sid",
                "SKEIN_AUTH_VERIFY_FORMAT": "yaml",
            }
        )
    with pytest.raises(ValueError, match="SKEIN_AUTH_DEFAULT_ROLE"):
        Config.from_env({"SKEIN_AUTH_DEFAULT_ROLE": "root"})


def test_require_auth_rejects_a_closed_human_surface():
    with pytest.raises(ValueError, match="SKEIN_AUTH_PROVIDER is required"):
        Config.from_env({"SKEIN_REQUIRE_AUTH": "1"})
    with pytest.raises(ValueError, match="none is not allowed"):
        Config.from_env({"SKEIN_REQUIRE_AUTH": "1", "SKEIN_AUTH_PROVIDER": "none"})


def test_require_auth_accepts_a_real_provider():
    cfg = Config.from_env(
        {
            "SKEIN_REQUIRE_AUTH": "1",
            "SKEIN_AUTH_PROVIDER": "headers",
            "SKEIN_AUTH_PROXY_SECRET": "proxy-secret",
        }
    )
    assert cfg.auth_provider == "headers"


def test_explicit_none_provider_is_development_only():
    cfg = Config.from_env({"SKEIN_AUTH_PROVIDER": "none"})
    assert cfg.auth_provider == ""
    assert build_login(cfg) is None


def test_require_auth_does_not_fail_open_on_an_unknown_value():
    with pytest.raises(ValueError, match="SKEIN_REQUIRE_AUTH"):
        Config.from_env({"SKEIN_REQUIRE_AUTH": "on"})
    with pytest.raises(ValueError, match="SKEIN_REQUIRE_AUTH"):
        Config.from_env({"SKEIN_REQUIRE_AUTH": ""})


def test_build_agent_follows_the_config(tmp_path):
    gateway = {
        "SKEIN_DB": str(tmp_path / "data" / "skein.db"),
        "SKEIN_LLM_BASE": "https://gateway.example.invalid/v1",
        "SKEIN_LLM_KEY": "k",
        "SKEIN_AGENT_MODEL": "router-model",
    }
    agent = build_agent(Config.from_env(gateway))
    try:
        assert isinstance(agent, SuperAgent)
        assert agent.driver is None and agent.model == "router-model"
        assert (tmp_path / "data" / "skein.db").exists()
    finally:
        agent.close()

    agent = build_agent(
        Config.from_env(
            {
                **gateway,
                "SKEIN_AGENT_WORKER": "local",
                "SKEIN_AGENT_REPO": str(tmp_path / "repo"),
                "SKEIN_AGENT_COMMAND": '["agent-cli", "{prompt}"]',
                "SKEIN_AGENT_VERIFY": "python -m pytest -q",
                "SKEIN_AGENT_ENV": "WORKER_MODEL_KEY",
            }
        )
    )
    try:
        assert isinstance(agent.driver, LocalWorktreeWorkerDriver)
        assert agent.driver.agent_command == ["agent-cli", "{prompt}"]
        assert agent.driver.verify_command == "python -m pytest -q"
        assert agent.driver.pass_through == ("WORKER_MODEL_KEY",)
        assert agent.driver.worktree_root == tmp_path / "data" / "worktrees"
    finally:
        agent.close()
