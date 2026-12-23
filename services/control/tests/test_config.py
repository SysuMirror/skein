"""Runtime configuration: defaults, validation and derived fields."""

from __future__ import annotations

import pytest

from skein.config import Config


def test_defaults_reproduce_a_closed_zero_config_install():
    cfg = Config.from_env({})
    assert cfg.db_path == "data/skein.db"
    assert (cfg.host, cfg.port) == ("127.0.0.1", 7800)
    assert cfg.token == "" and cfg.auth_provider == ""
    assert cfg.agent_worker == "off" and cfg.agent_command == []
    assert cfg.agent_max_concurrent == 2
    assert cfg.chat_wait_s == 30.0
    assert cfg.thread_messages == 12
    assert cfg.thread_summary_after == 30
    assert cfg.memory_inline == 12
    assert cfg.pulse_interval_s == 30.0
    assert cfg.feedback_cooldown_s == 300.0
    assert cfg.waiting_remind_after_s == 600.0
    assert cfg.intake_rules == {}
    assert cfg.watchdog == "off" and cfg.watchdog_interval_s == 60.0 and cfg.watchdog_model == ""
    assert cfg.auth_default_role == "member"


def test_worker_configuration_is_validated():
    with pytest.raises(ValueError, match="SKEIN_AGENT_WORKER"):
        Config.from_env({"SKEIN_AGENT_WORKER": "remote"})
    with pytest.raises(ValueError, match="SKEIN_AGENT_COMMAND"):
        Config.from_env({"SKEIN_AGENT_WORKER": "local", "SKEIN_AGENT_REPO": "/repo"})
    with pytest.raises(ValueError, match="requires SKEIN_AGENT_REPO"):
        Config.from_env({"SKEIN_AGENT_WORKER": "local", "SKEIN_AGENT_COMMAND": '["agent"]'})
    with pytest.raises(ValueError, match="SKEIN_AGENT_COMMAND"):
        Config.from_env({"SKEIN_AGENT_COMMAND": '["", "x"]'})
    with pytest.raises(ValueError, match="SKEIN_AGENT_TIMEOUT"):
        Config.from_env({"SKEIN_AGENT_TIMEOUT": "0"})
    with pytest.raises(ValueError, match="SKEIN_AGENT_VERIFY_TIMEOUT"):
        Config.from_env({"SKEIN_AGENT_VERIFY_TIMEOUT": "-1"})
    with pytest.raises(ValueError, match="SKEIN_AGENT_MAX_CONCURRENT"):
        Config.from_env({"SKEIN_AGENT_MAX_CONCURRENT": "0"})


def test_local_worker_configuration_parses():
    cfg = Config.from_env(
        {
            "SKEIN_AGENT_WORKER": "local",
            "SKEIN_AGENT_REPO": "/srv/repo",
            "SKEIN_AGENT_COMMAND": '["agent", "-p", "{prompt}"]',
            "SKEIN_AGENT_ENV": "A,B , C",
            "SKEIN_AGENT_VERIFY": "pytest -q",
            "SKEIN_AGENT_MAX_CONCURRENT": "4",
            "SKEIN_AGENT_WORKTREES": "/srv/wt",
            "SKEIN_AGENT_TIMEOUT": "60",
        }
    )
    assert cfg.agent_worker == "local"
    assert cfg.agent_command == ["agent", "-p", "{prompt}"]
    assert cfg.agent_env == ("A", "B", "C")
    assert cfg.agent_max_concurrent == 4
    assert cfg.agent_worktrees == "/srv/wt"
    assert cfg.agent_timeout_s == 60.0


def test_proactive_context_and_watchdog_keys_are_validated():
    with pytest.raises(ValueError, match="SKEIN_CHAT_WAIT"):
        Config.from_env({"SKEIN_CHAT_WAIT": "-1"})
    with pytest.raises(ValueError, match="SKEIN_THREAD_MESSAGES"):
        Config.from_env({"SKEIN_THREAD_MESSAGES": "0"})
    with pytest.raises(ValueError, match="SKEIN_THREAD_SUMMARY_AFTER"):
        Config.from_env({"SKEIN_THREAD_SUMMARY_AFTER": "-1"})
    with pytest.raises(ValueError, match="SKEIN_MEMORY_INLINE"):
        Config.from_env({"SKEIN_MEMORY_INLINE": "0"})
    with pytest.raises(ValueError, match="SKEIN_PULSE_INTERVAL"):
        Config.from_env({"SKEIN_PULSE_INTERVAL": "-1"})
    with pytest.raises(ValueError, match="SKEIN_FEEDBACK_COOLDOWN"):
        Config.from_env({"SKEIN_FEEDBACK_COOLDOWN": "-1"})
    with pytest.raises(ValueError, match="SKEIN_WAITING_REMIND_AFTER"):
        Config.from_env({"SKEIN_WAITING_REMIND_AFTER": "-1"})
    with pytest.raises(ValueError, match="SKEIN_LLM_MAX_TOKENS"):
        Config.from_env({"SKEIN_LLM_MAX_TOKENS": "0"})
    with pytest.raises(ValueError, match="SKEIN_WATCHDOG"):
        Config.from_env({"SKEIN_WATCHDOG": "maybe"})
    with pytest.raises(ValueError, match="SKEIN_WATCHDOG_INTERVAL"):
        Config.from_env({"SKEIN_WATCHDOG_INTERVAL": "0"})
    cfg = Config.from_env(
        {
            "SKEIN_CHAT_WAIT": "5",
            "SKEIN_PULSE_INTERVAL": "0",
            "SKEIN_WATCHDOG": "on",
            "SKEIN_WATCHDOG_MODEL": "wd",
            "SKEIN_INTAKE_RULES": '{"forum": "ignore"}',
            "SKEIN_LLM_EXTRA_BODY": '{"chat_template_kwargs":{"enable_thinking":false}}',
        }
    )
    assert cfg.chat_wait_s == 5.0 and cfg.pulse_interval_s == 0.0
    assert cfg.watchdog == "on" and cfg.watchdog_model == "wd"
    assert cfg.intake_rules == {"forum": "ignore"}
    assert cfg.llm_extra_body == {"chat_template_kwargs": {"enable_thinking": False}}


def test_authentication_requirements_fail_closed():
    with pytest.raises(ValueError, match="SKEIN_REQUIRE_AUTH"):
        Config.from_env({"SKEIN_REQUIRE_AUTH": "maybe"})
    with pytest.raises(ValueError, match="SKEIN_REQUIRE_AUTH"):
        Config.from_env({"SKEIN_REQUIRE_AUTH": " "})
    with pytest.raises(ValueError, match="SKEIN_AUTH_PROVIDER is required"):
        Config.from_env({"SKEIN_REQUIRE_AUTH": "1"})
    with pytest.raises(ValueError, match="none is not allowed"):
        Config.from_env({"SKEIN_REQUIRE_AUTH": "1", "SKEIN_AUTH_PROVIDER": "none"})
    assert Config.from_env({"SKEIN_AUTH_PROVIDER": "none"}).auth_provider == ""
    with pytest.raises(ValueError, match="SKEIN_AUTH_PROVIDER must be"):
        Config.from_env({"SKEIN_AUTH_PROVIDER": "magic"})
    with pytest.raises(ValueError, match="SKEIN_AUTH_VERIFY_URL"):
        Config.from_env({"SKEIN_AUTH_PROVIDER": "http", "SKEIN_AUTH_SESSION_COOKIE": "sid"})
    with pytest.raises(ValueError, match="SKEIN_AUTH_SESSION_COOKIE"):
        Config.from_env(
            {"SKEIN_AUTH_PROVIDER": "http", "SKEIN_AUTH_VERIFY_URL": "https://sso.example.com/v"}
        )
    with pytest.raises(ValueError, match="SKEIN_AUTH_VERIFY_FORMAT"):
        Config.from_env({"SKEIN_AUTH_VERIFY_FORMAT": "xml"})
    with pytest.raises(ValueError, match="SKEIN_AUTH_DEFAULT_ROLE"):
        Config.from_env({"SKEIN_AUTH_DEFAULT_ROLE": "root"})
    cfg = Config.from_env(
        {
            "SKEIN_REQUIRE_AUTH": "1",
            "SKEIN_AUTH_PROVIDER": "headers",
            "SKEIN_AUTH_OWNER_GROUPS": "owners, admins",
            "SKEIN_AUTH_REQUIRE_INTERNAL": "yes",
        }
    )
    assert cfg.auth_provider == "headers"
    assert cfg.auth_owner_groups == ("owners", "admins")
    assert cfg.auth_require_internal is True
