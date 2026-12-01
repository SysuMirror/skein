import json

import pytest

from skein.config import Config


def test_zero_config_defaults():
    cfg = Config.from_env({})
    assert cfg.token == ""
    assert cfg.node_token == ""
    assert cfg.router_mode == "off"
    assert cfg.retain_workers is True
    assert cfg.connectors == []
    assert cfg.github_repos == {}
    assert cfg.local_login is False


def test_node_token_and_router_mode():
    cfg = Config.from_env(
        {"SKEIN_NODE_TOKEN": "node", "SKEIN_ROUTER": "rules", "SKEIN_WORKER_RETAIN": "0"}
    )
    assert cfg.node_token == "node"
    assert cfg.router_mode == "rules"
    assert cfg.retain_workers is False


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


def test_cookie_domain_host_means_host_only():
    assert Config.from_env({"SKEIN_COOKIE_DOMAIN": "host"}).sso_cookie_domain == ""
    assert Config.from_env({"SKEIN_COOKIE_DOMAIN": ".example.com"}).sso_cookie_domain == ".example.com"


def test_rate_limit_and_log_format():
    cfg = Config.from_env({"SKEIN_API_RATE_LIMIT": "7", "SKEIN_LOG_FORMAT": "json"})
    assert cfg.api_rate_limit == 7
    assert cfg.log_format == "json"
