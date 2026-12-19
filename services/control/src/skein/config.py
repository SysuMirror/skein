"""Runtime configuration. Read from the environment, in one place.

Every key is documented in ``.env.example`` and ``docs/configuration.md``. This release does
not keep compatibility aliases for old keys: a key that is not listed here is ignored.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from skein.access import ROLES

_TRUE = ("1", "true", "yes")
AUTH_BUILTINS = ("http", "headers")
AGENT_WORKERS = ("off", "local")


def _flag(source: dict[str, str], key: str, default: bool) -> bool:
    return source.get(key, "1" if default else "0").strip().lower() in _TRUE


def _strict_flag(source: dict[str, str], key: str, default: bool) -> bool:
    """A security gate must not fail open on an empty or misspelled value."""
    raw = source.get(key)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in ("0", "false", "no"):
        return False
    raise ValueError(f"{key} must be one of 1, 0, true, false, yes, no")


def _json(source: dict[str, str], key: str) -> dict:
    try:
        parsed = json.loads(source.get(key, "") or "{}")
    except json.JSONDecodeError:
        parsed = {}
    return parsed if isinstance(parsed, dict) else {}


def _csv(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in (value or "").split(",") if item.strip())


@dataclass(frozen=True)
class Config:
    # The Super Agent core's SQLite database (fresh-only) and its worker worktrees.
    db_path: str = "data/skein.db"
    host: str = "127.0.0.1"
    port: int = 7800
    # The master token: machines use it for /internal/*. It is not a human login.
    token: str = ""
    # Router model gateway (OpenAI-compatible).
    llm_base: str = ""
    llm_key: str = ""
    # Shared by a reasoning model's thinking and its answer; extra fields go in the request
    # body (for example a gateway's "disable thinking" switch).
    llm_max_tokens: int = 1200
    llm_extra_body: dict = field(default_factory=dict)
    agent_model: str = ""
    # Worker execution plane: off, or local (a coding agent in an isolated git worktree on
    # the control host).
    agent_worker: str = "off"
    agent_repo: str = ""
    # Where worker worktrees and their session homes are created; empty = worktrees/ next
    # to the database.
    agent_worktrees: str = ""
    # JSON argv of the coding-agent command; "{prompt}" receives the task.
    agent_command: list[str] = field(default_factory=list)
    # Command run in the worktree before a submission is offered for review.
    agent_verify: str = ""
    # Environment variables forwarded by name from the control plane to the worker.
    agent_env: tuple[str, ...] = ()
    agent_timeout_s: float = 900.0
    agent_verify_timeout_s: float = 300.0

    # Human authentication. Empty means no human login is configured; the console and
    # internal API stay closed while machine credentials keep working. A deployment that
    # sets SKEIN_REQUIRE_AUTH=1 refuses to start without a configured provider; the
    # explicit value "none" is accepted only when that requirement is off.
    auth_provider: str = ""
    auth_login_url: str = ""
    auth_logout_url: str = ""
    auth_session_cookie: str = ""
    auth_verify_url: str = ""
    auth_revoke_url: str = ""
    auth_verify_format: str = "json"
    auth_client_id: str = ""
    auth_client_secret: str = ""
    auth_timeout_s: float = 5.0
    auth_cache_ttl_s: float = 60.0
    auth_default_role: str = "member"
    auth_role_field: str = "role"
    auth_groups_field: str = "groups"
    auth_owner_groups: tuple[str, ...] = ()
    auth_admin_groups: tuple[str, ...] = ()
    auth_require_internal: bool = False
    auth_proxy_secret: str = ""
    auth_header_user: str = "X-Forwarded-User"
    auth_header_email: str = "X-Forwarded-Email"
    auth_header_name: str = "X-Forwarded-Name"
    auth_header_groups: str = "X-Forwarded-Groups"
    auth_header_role: str = "X-Forwarded-Role"
    auth_settings: dict = field(default_factory=dict)

    # Deployment
    log_format: str = "text"
    console_dir: str = ""
    # Serve /docs and /openapi.json.
    api_docs: bool = False

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        source = os.environ if env is None else env
        base = cls()
        agent_worker = (
            source.get("SKEIN_AGENT_WORKER", base.agent_worker) or "off"
        ).strip().lower()
        if agent_worker not in AGENT_WORKERS:
            raise ValueError(f"SKEIN_AGENT_WORKER must be one of {', '.join(AGENT_WORKERS)}")
        agent_repo = (source.get("SKEIN_AGENT_REPO", "") or "").strip()
        try:
            agent_command = json.loads(source.get("SKEIN_AGENT_COMMAND", "") or "[]")
        except json.JSONDecodeError:
            agent_command = None
        if not (
            isinstance(agent_command, list)
            and all(isinstance(part, str) and part.strip() for part in agent_command)
        ):
            raise ValueError("SKEIN_AGENT_COMMAND must be a JSON array of non-empty strings")
        if agent_worker == "local" and not (agent_repo and agent_command):
            raise ValueError(
                "SKEIN_AGENT_WORKER=local requires SKEIN_AGENT_REPO and SKEIN_AGENT_COMMAND"
            )
        agent_timeout = float(source.get("SKEIN_AGENT_TIMEOUT", base.agent_timeout_s) or 0)
        if agent_timeout <= 0:
            raise ValueError("SKEIN_AGENT_TIMEOUT must be greater than zero")
        agent_verify_timeout = float(
            source.get("SKEIN_AGENT_VERIFY_TIMEOUT", base.agent_verify_timeout_s) or 0
        )
        if agent_verify_timeout <= 0:
            raise ValueError("SKEIN_AGENT_VERIFY_TIMEOUT must be greater than zero")
        raw_require_auth = source.get("SKEIN_REQUIRE_AUTH")
        if raw_require_auth is not None and not raw_require_auth.strip():
            raise ValueError("SKEIN_REQUIRE_AUTH must be 1 or 0")
        require_auth = _strict_flag(source, "SKEIN_REQUIRE_AUTH", False)
        provider = (source.get("SKEIN_AUTH_PROVIDER", "") or "").strip()
        if provider.lower() == "none":
            if require_auth:
                raise ValueError(
                    "SKEIN_AUTH_PROVIDER=none is not allowed when SKEIN_REQUIRE_AUTH=1"
                )
            provider = ""
        if require_auth and not provider:
            raise ValueError("SKEIN_AUTH_PROVIDER is required when SKEIN_REQUIRE_AUTH=1")
        if provider and provider not in AUTH_BUILTINS and not provider.startswith("module:"):
            raise ValueError(
                "SKEIN_AUTH_PROVIDER must be 'http', 'headers', 'module:<module>:<factory>'"
                " or 'none'"
            )
        verify_format = (
            source.get("SKEIN_AUTH_VERIFY_FORMAT", base.auth_verify_format) or "json"
        ).strip().lower()
        if verify_format not in ("json", "form"):
            raise ValueError("SKEIN_AUTH_VERIFY_FORMAT must be 'json' or 'form'")
        default_role = (
            source.get("SKEIN_AUTH_DEFAULT_ROLE", base.auth_default_role) or ""
        ).strip().lower()
        if default_role and default_role not in ROLES:
            raise ValueError("SKEIN_AUTH_DEFAULT_ROLE must be empty or owner, admin, member")
        verify_url = source.get("SKEIN_AUTH_VERIFY_URL", base.auth_verify_url).strip()
        session_cookie = source.get(
            "SKEIN_AUTH_SESSION_COOKIE", base.auth_session_cookie
        ).strip()
        if provider == "http":
            if not verify_url:
                raise ValueError("SKEIN_AUTH_VERIFY_URL is required for the http provider")
            if not session_cookie:
                raise ValueError(
                    "SKEIN_AUTH_SESSION_COOKIE is required for the http provider"
                )
        timeout = float(source.get("SKEIN_AUTH_TIMEOUT", base.auth_timeout_s) or 0)
        cache_ttl = float(source.get("SKEIN_AUTH_CACHE_TTL", base.auth_cache_ttl_s) or 0)
        return cls(
            db_path=source.get("SKEIN_DB", base.db_path),
            host=source.get("SKEIN_HOST", base.host),
            port=int(source.get("SKEIN_PORT", base.port)),
            token=source.get("SKEIN_TOKEN", base.token),
            llm_base=source.get("SKEIN_LLM_BASE", base.llm_base),
            llm_key=source.get("SKEIN_LLM_KEY", base.llm_key),
            llm_max_tokens=max(
                1, int(source.get("SKEIN_LLM_MAX_TOKENS", base.llm_max_tokens) or 0)
            ),
            llm_extra_body=_json(source, "SKEIN_LLM_EXTRA_BODY"),
            agent_model=str(source.get("SKEIN_AGENT_MODEL", base.agent_model) or "").strip(),
            agent_worker=agent_worker,
            agent_repo=agent_repo,
            agent_worktrees=(source.get("SKEIN_AGENT_WORKTREES", "") or "").strip(),
            agent_command=[part for part in agent_command],
            agent_verify=(source.get("SKEIN_AGENT_VERIFY", "") or "").strip(),
            agent_env=_csv(source.get("SKEIN_AGENT_ENV", "")),
            agent_timeout_s=agent_timeout,
            agent_verify_timeout_s=agent_verify_timeout,
            auth_provider=provider,
            auth_login_url=source.get("SKEIN_AUTH_LOGIN_URL", base.auth_login_url),
            auth_logout_url=source.get("SKEIN_AUTH_LOGOUT_URL", base.auth_logout_url),
            auth_session_cookie=session_cookie,
            auth_verify_url=verify_url,
            auth_revoke_url=source.get("SKEIN_AUTH_REVOKE_URL", base.auth_revoke_url),
            auth_verify_format=verify_format,
            auth_client_id=source.get("SKEIN_AUTH_CLIENT_ID", base.auth_client_id),
            auth_client_secret=source.get(
                "SKEIN_AUTH_CLIENT_SECRET", base.auth_client_secret
            ),
            auth_timeout_s=timeout if timeout > 0 else base.auth_timeout_s,
            auth_cache_ttl_s=cache_ttl if cache_ttl > 0 else base.auth_cache_ttl_s,
            auth_default_role=default_role,
            auth_role_field=source.get("SKEIN_AUTH_ROLE_FIELD", base.auth_role_field),
            auth_groups_field=source.get(
                "SKEIN_AUTH_GROUPS_FIELD", base.auth_groups_field
            ),
            auth_owner_groups=_csv(
                source.get("SKEIN_AUTH_OWNER_GROUPS", ",".join(base.auth_owner_groups))
            ),
            auth_admin_groups=_csv(
                source.get("SKEIN_AUTH_ADMIN_GROUPS", ",".join(base.auth_admin_groups))
            ),
            auth_require_internal=_flag(
                source, "SKEIN_AUTH_REQUIRE_INTERNAL", base.auth_require_internal
            ),
            auth_proxy_secret=source.get(
                "SKEIN_AUTH_PROXY_SECRET", base.auth_proxy_secret
            ),
            auth_header_user=source.get("SKEIN_AUTH_HEADER_USER", base.auth_header_user),
            auth_header_email=source.get(
                "SKEIN_AUTH_HEADER_EMAIL", base.auth_header_email
            ),
            auth_header_name=source.get("SKEIN_AUTH_HEADER_NAME", base.auth_header_name),
            auth_header_groups=source.get(
                "SKEIN_AUTH_HEADER_GROUPS", base.auth_header_groups
            ),
            auth_header_role=source.get("SKEIN_AUTH_HEADER_ROLE", base.auth_header_role),
            auth_settings=_json(source, "SKEIN_AUTH_SETTINGS"),
            log_format=(source.get("SKEIN_LOG_FORMAT", base.log_format) or "text")
            .strip()
            .lower(),
            console_dir=source.get("SKEIN_CONSOLE_DIR", base.console_dir),
            api_docs=_flag(source, "SKEIN_DOCS", False),
        )
