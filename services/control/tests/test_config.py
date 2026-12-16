import json

import pytest

from skein.__main__ import build_verifier
from skein.auth_providers import build as build_login
from skein.config import Config
from skein.verifier import LocalVerifier


def test_zero_config_defaults():
    cfg = Config.from_env({})
    assert cfg.token == ""
    assert cfg.node_tokens == {}
    assert cfg.router_mode == "off"
    assert cfg.retain_workers is True
    assert cfg.connectors == []
    assert cfg.github_repos == {}
    assert cfg.auth_provider == ""


def test_node_token_and_router_mode():
    cfg = Config.from_env(
        {
            "SKEIN_NODE_TOKENS": '{"n1":"snt_token"}',
            "SKEIN_ROUTER": "rules",
            "SKEIN_WORKER_RETAIN": "0",
            "SKEIN_ROUTER_MAX_PER_SOURCE_PER_DAY": "3",
            "SKEIN_ROUTER_MAX_ACTIVE": "4",
            "SKEIN_REVIEW_REQUIRE_VERIFICATION": "0",
        }
    )
    assert cfg.node_tokens == {"n1": "snt_token"}
    assert cfg.router_mode == "rules"
    assert cfg.retain_workers is False
    assert cfg.router_max_per_source_per_day == 3
    assert cfg.router_max_active == 4
    assert cfg.review_require_verification is False


def test_node_tokens_must_be_a_string_map():
    with pytest.raises(ValueError, match="SKEIN_NODE_TOKENS"):
        Config.from_env({"SKEIN_NODE_TOKENS": '{"n1": 2}'})


def test_invalid_router_mode_is_rejected():
    with pytest.raises(ValueError, match="SKEIN_ROUTER"):
        Config.from_env({"SKEIN_ROUTER": "sometimes"})


def test_connectors_are_parsed():
    cfg = Config.from_env(
        {
            "SKEIN_CONNECTORS": json.dumps(
                [{"name": "inbox", "purpose": "webhook", "key": "skein_ct_x"}]
            )
        }
    )
    assert cfg.connectors == [{"name": "inbox", "purpose": "webhook", "key": "skein_ct_x"}]


def test_github_repos_are_parsed():
    cfg = Config.from_env(
        {
            "SKEIN_GITHUB_REPOS": json.dumps(
                {"web": {"slug": "acme/web", "base": "develop"}, "api": "acme/api"}
            )
        }
    )
    assert cfg.github_repos["web"].slug == "acme/web"
    assert cfg.github_repos["web"].base == "develop"
    assert cfg.github_repos["api"].slug == "acme/api"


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


def test_rate_limit_and_log_format():
    cfg = Config.from_env({"SKEIN_API_RATE_LIMIT": "7", "SKEIN_LOG_FORMAT": "json"})
    assert cfg.api_rate_limit == 7
    assert cfg.log_format == "json"


def test_local_verifier_defaults_to_requiring_independent_evidence():
    cfg = Config.from_env(
        {
            "SKEIN_VERIFIER": "local",
            "SKEIN_VERIFIER_REPOS": json.dumps({"app": "/srv/app"}),
            "SKEIN_VERIFIER_COMMAND": "python -m pytest -q",
        }
    )
    assert cfg.verifier_mode == "local"
    assert cfg.verifier_repos == {"app": "/srv/app"}
    assert cfg.verifier_timeout_s == 300
    assert cfg.review_require_control_verification is True


def test_local_verifier_requires_a_repo_and_command():
    with pytest.raises(ValueError, match="SKEIN_VERIFIER_COMMAND"):
        Config.from_env(
            {
                "SKEIN_VERIFIER": "local",
                "SKEIN_VERIFIER_REPOS": json.dumps({"app": "/srv/app"}),
            }
        )
    with pytest.raises(ValueError, match="SKEIN_VERIFIER_REPOS"):
        Config.from_env(
            {
                "SKEIN_VERIFIER": "local",
                "SKEIN_VERIFIER_COMMAND": "python -m pytest -q",
            }
        )
    with pytest.raises(ValueError, match="SKEIN_VERIFIER"):
        Config.from_env({"SKEIN_VERIFIER": "sometimes"})
    with pytest.raises(ValueError, match="requires a configured verifier"):
        Config.from_env({"SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION": "1"})


def test_independent_evidence_can_be_explicitly_waived():
    cfg = Config.from_env(
        {
            "SKEIN_VERIFIER": "local",
            "SKEIN_VERIFIER_REPOS": json.dumps({"app": "/srv/app"}),
            "SKEIN_VERIFIER_COMMAND": "true",
            "SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION": "0",
        }
    )
    assert cfg.review_require_control_verification is False


def test_control_gate_does_not_fail_open_on_an_empty_or_unknown_value():
    base = {
        "SKEIN_VERIFIER": "local",
        "SKEIN_VERIFIER_REPOS": json.dumps({"app": "/srv/app"}),
        "SKEIN_VERIFIER_COMMAND": "true",
    }
    empty = Config.from_env(
        {**base, "SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION": ""}
    )
    assert empty.review_require_control_verification is True
    with pytest.raises(
        ValueError, match="SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION"
    ):
        Config.from_env(
            {**base, "SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION": "on"}
        )


def test_build_verifier_follows_the_configured_mode():
    assert build_verifier(Config.from_env({})) is None
    cfg = Config.from_env(
        {
            "SKEIN_VERIFIER": "local",
            "SKEIN_VERIFIER_REPOS": json.dumps({"app": "/srv/app"}),
            "SKEIN_VERIFIER_COMMAND": "true",
        }
    )
    assert isinstance(build_verifier(cfg), LocalVerifier)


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
