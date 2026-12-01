"""Runtime configuration. Read from the environment, in one place.

Every key is documented in ``.env.example`` and ``docs/configuration.md``. This release does
not keep compatibility aliases for old keys: an older environment file is migrated, not
silently reinterpreted.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from skein.forge import RepoTarget, normalize_repos

_TRUE = ("1", "true", "yes")
ROUTER_MODES = ("off", "rules", "model")


def _flag(source: dict[str, str], key: str, default: bool) -> bool:
    return source.get(key, "1" if default else "0").strip().lower() in _TRUE


def _json(source: dict[str, str], key: str) -> dict:
    try:
        parsed = json.loads(source.get(key, "") or "{}")
    except json.JSONDecodeError:
        parsed = {}
    return parsed if isinstance(parsed, dict) else {}


@dataclass(frozen=True)
class Config:
    db_path: str = "data/skein.db"
    blob_root: str = "data/blobs"
    token: str = ""
    node_token: str = ""
    host: str = "127.0.0.1"
    port: int = 7800
    control_url: str = ""

    # Router: off / rules / model
    router_mode: str = "off"
    router_model: str = ""
    llm_base: str = ""
    llm_key: str = ""

    # Worker sessions are retained through review by default; set 0 to release on result.
    retain_workers: bool = True

    # Code hosting
    forge: str = "github"
    github_token: str = ""
    github_repos: dict[str, RepoTarget] = field(default_factory=dict)
    github_base: str = ""
    github_api: str = "https://api.github.com"
    github_pr_draft: bool = True

    # Public connector API
    public_url: str = ""
    api_rate_limit: int = 60
    api_trace: bool = False
    api_docs: bool = False
    connectors: list[dict] = field(default_factory=list)

    # Human login
    sso_provider: str = ""
    sso_base: str = ""
    sso_client_id: str = ""
    sso_client_secret: str = ""
    sso_cookie_name: str = ""
    sso_cookie_domain: str | None = None
    sso_require_internal: bool = True
    local_login: bool = False
    auth_auto_role: str = ""
    session_ttl_hours: float = 168.0
    session_cookie_name: str = ""
    session_cookie_secure: bool = True

    # Deployment
    log_format: str = "text"
    console_dir: str = ""
    watchdog: bool = False
    watchdog_interval: int = 300
    watchdog_tickets: bool = False

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        source = os.environ if env is None else env
        base = cls()
        github_repos = normalize_repos(_json(source, "SKEIN_GITHUB_REPOS"))
        try:
            connectors_raw = json.loads(source.get("SKEIN_CONNECTORS", "") or "[]")
        except json.JSONDecodeError:
            connectors_raw = []
        connectors = (
            [item for item in connectors_raw if isinstance(item, dict)]
            if isinstance(connectors_raw, list)
            else []
        )
        mode = (source.get("SKEIN_ROUTER", base.router_mode) or "off").strip().lower()
        if mode not in ROUTER_MODES:
            raise ValueError(f"SKEIN_ROUTER must be one of {', '.join(ROUTER_MODES)}")
        hours = float(source.get("SKEIN_SESSION_TTL_HOURS", base.session_ttl_hours) or 0)
        rate = int(source.get("SKEIN_API_RATE_LIMIT", base.api_rate_limit) or 0)
        return cls(
            db_path=source.get("SKEIN_DB", base.db_path),
            blob_root=source.get("SKEIN_BLOB_ROOT", base.blob_root),
            token=source.get("SKEIN_TOKEN", base.token),
            node_token=source.get("SKEIN_NODE_TOKEN", base.node_token),
            host=source.get("SKEIN_HOST", base.host),
            port=int(source.get("SKEIN_PORT", base.port)),
            control_url=source.get("SKEIN_CONTROL_URL", base.control_url),
            router_mode=mode,
            router_model=source.get("SKEIN_ROUTER_MODEL", base.router_model),
            llm_base=source.get("SKEIN_LLM_BASE", base.llm_base),
            llm_key=source.get("SKEIN_LLM_KEY", base.llm_key),
            retain_workers=_flag(source, "SKEIN_WORKER_RETAIN", True),
            forge=source.get("SKEIN_FORGE", base.forge),
            github_token=source.get("SKEIN_GITHUB_TOKEN", base.github_token),
            github_repos=github_repos,
            github_base=source.get("SKEIN_GITHUB_BASE", base.github_base),
            github_api=source.get("SKEIN_GITHUB_API", base.github_api),
            github_pr_draft=_flag(source, "SKEIN_GITHUB_PR_DRAFT", True),
            public_url=source.get("SKEIN_PUBLIC_URL", base.public_url),
            api_rate_limit=rate if rate > 0 else base.api_rate_limit,
            api_trace=_flag(source, "SKEIN_API_TRACE", False),
            api_docs=_flag(source, "SKEIN_API_DOCS", False),
            connectors=connectors,
            sso_provider=source.get("SKEIN_SSO_PROVIDER", base.sso_provider),
            sso_base=source.get("SKEIN_SSO_BASE", base.sso_base),
            sso_client_id=source.get("SKEIN_SSO_CLIENT_ID", base.sso_client_id),
            sso_client_secret=source.get("SKEIN_SSO_CLIENT_SECRET", base.sso_client_secret),
            sso_cookie_name=source.get("SKEIN_SSO_COOKIE_NAME", base.sso_cookie_name),
            sso_cookie_domain=cls._cookie_domain(
                source.get("SKEIN_COOKIE_DOMAIN", base.sso_cookie_domain)
            ),
            sso_require_internal=_flag(source, "SKEIN_SSO_REQUIRE_INTERNAL", True),
            local_login=_flag(source, "SKEIN_LOCAL_LOGIN", False),
            auth_auto_role=source.get("SKEIN_AUTH_AUTO_ROLE", base.auth_auto_role)
            .strip()
            .lower(),
            session_ttl_hours=hours if hours > 0 else base.session_ttl_hours,
            session_cookie_name=source.get(
                "SKEIN_SESSION_COOKIE_NAME", base.session_cookie_name
            ),
            session_cookie_secure=_flag(source, "SKEIN_SESSION_COOKIE_SECURE", True),
            log_format=(source.get("SKEIN_LOG_FORMAT", base.log_format) or "text")
            .strip()
            .lower(),
            console_dir=source.get("SKEIN_CONSOLE_DIR", base.console_dir),
            watchdog=_flag(source, "SKEIN_WATCHDOG", False),
            watchdog_interval=int(
                source.get("SKEIN_WATCHDOG_INTERVAL", base.watchdog_interval)
            ),
            watchdog_tickets=_flag(source, "SKEIN_WATCHDOG_TICKETS", False),
        )

    @staticmethod
    def _cookie_domain(value: str | None) -> str | None:
        if value is None:
            return None
        if value.strip().lower() in ("", "host"):
            return ""
        return value
