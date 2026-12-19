"""Runtime configuration. Read from the environment, in one place.

Every key is documented in ``.env.example`` and ``docs/configuration.md``. This release does
not keep compatibility aliases for old keys: an older environment file is migrated, not
silently reinterpreted.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from skein.access import ROLES
from skein.forge import RepoTarget, normalize_repos

_TRUE = ("1", "true", "yes")
ROUTER_MODES = ("off", "rules", "model")
VERIFIER_MODES = ("off", "local")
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
    db_path: str = "data/skein.db"
    blob_root: str = "data/blobs"
    token: str = ""
    node_tokens: dict[str, str] = field(default_factory=dict)
    host: str = "127.0.0.1"
    port: int = 7800
    control_url: str = ""

    # Router: off / rules / model
    router_mode: str = "off"
    router_model: str = ""
    router_max_per_source_per_day: int = 50
    router_max_active: int = 20
    # Staged tickets considered per tick (1-32).
    router_max_batch: int = 8
    # Model actions below this confidence are parked as pending_human; 0 disables.
    router_min_confidence: float = 0.0
    # A chat turn still running after this many seconds is swept to failed at startup.
    router_decision_stale: float = 600.0
    # Semantic slow path: queue new-thread PROCESS triggers for a Router model batch.
    router_intake: bool = False
    llm_base: str = ""
    llm_key: str = ""
    # Shared by a reasoning model's thinking and its answer; extra fields go in the request
    # body (for example a gateway's "disable thinking" switch).
    llm_max_tokens: int = 1200
    llm_extra_body: dict = field(default_factory=dict)

    # Worker sessions are retained through review by default; set 0 to release on result.
    retain_workers: bool = True
    # How many past authorization decisions travel with a resume (ids + context lines).
    resume_context_items: int = 5
    # A ticket can only be approved after the latest verification passed.
    review_require_verification: bool = True
    # When true, approval also requires a successful push. A configured forge also makes
    # approval require the recorded draft PR, so a failed remote delivery cannot be accepted.
    review_require_delivery: bool = False
    # Independent verification: the control plane re-runs the check on the candidate head.
    # ``off`` keeps the node receipt as the only evidence; ``local`` uses a disposable
    # worktree of a control-side clone.
    verifier_mode: str = "off"
    verifier_repos: dict[str, str] = field(default_factory=dict)
    verifier_command: str = ""
    verifier_timeout_s: float = 300.0
    verifier_fetch: bool = False
    # Approval also requires the control plane's own verification to have passed. Defaults
    # to true whenever a verifier is configured.
    review_require_control_verification: bool = False

    # Code hosting
    forge: str = "github"
    github_token: str = ""
    github_repos: dict[str, RepoTarget] = field(default_factory=dict)
    github_base: str = ""
    github_api: str = "https://api.github.com"
    github_pr_draft: bool = True
    # Signed GitHub ingress. An empty webhook secret keeps the webhook route unregistered.
    github_webhook_secret: str = ""
    github_bot_login: str = ""
    github_trusted_associations: tuple[str, ...] = ("OWNER", "MEMBER", "COLLABORATOR")
    github_webhook_rate_limit: int = 600
    # Post replies back into the GitHub discussion (comments); off by default.
    github_reply: bool = False

    # Public connector API
    public_url: str = ""
    api_rate_limit: int = 60
    api_body_limit: int = 256 * 1024
    upload_body_limit: int = 16 * 1024 * 1024
    api_trace: bool = False
    api_docs: bool = False
    connectors: list[dict] = field(default_factory=list)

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
    # Console inbox: how many cards each group returns (counts stay full).
    console_inbox_limit: int = 50
    watchdog: bool = False
    watchdog_interval: int = 300
    watchdog_tickets: bool = False
    # Ask the Watchdog agent model to review the brief and report durable findings.
    watchdog_agent: bool = False
    watchdog_model: str = ""

    # Super Agent core: mount /internal/agent and run its single Router loop.
    agent: bool = False
    # SQLite file of the agent core; empty = <SKEIN_DB directory>/<SKEIN_DB name>-agent.db.
    agent_db: str = ""
    # Worker execution plane for the agent core: off, or local (a coding agent in an
    # isolated git worktree on the control host).
    agent_worker: str = "off"
    agent_repo: str = ""
    # Where worker worktrees are created; empty = worktrees/ next to the agent database.
    agent_worktrees: str = ""
    # JSON argv of the coding-agent command; "{prompt}" receives the task.
    agent_command: list[str] = field(default_factory=list)
    # Command run in the worktree before a submission is offered for review.
    agent_verify: str = ""
    # Environment variables forwarded by name from the control plane to the worker.
    agent_env: tuple[str, ...] = ()
    agent_timeout_s: float = 900.0
    agent_verify_timeout_s: float = 300.0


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
        node_tokens = _json(source, "SKEIN_NODE_TOKENS")
        if not all(
            isinstance(node_id, str)
            and node_id.strip()
            and isinstance(token, str)
            and token.strip()
            for node_id, token in node_tokens.items()
        ):
            raise ValueError("SKEIN_NODE_TOKENS must map node ids to non-empty token strings")
        mode = (source.get("SKEIN_ROUTER", base.router_mode) or "off").strip().lower()
        if mode not in ROUTER_MODES:
            raise ValueError(f"SKEIN_ROUTER must be one of {', '.join(ROUTER_MODES)}")
        max_batch = int(
            source.get("SKEIN_ROUTER_MAX_BATCH", base.router_max_batch) or 0
        )
        if not 1 <= max_batch <= 32:
            raise ValueError("SKEIN_ROUTER_MAX_BATCH must be between 1 and 32")
        min_confidence = float(
            source.get("SKEIN_ROUTER_MIN_CONFIDENCE", base.router_min_confidence) or 0
        )
        if not 0.0 <= min_confidence <= 1.0:
            raise ValueError("SKEIN_ROUTER_MIN_CONFIDENCE must be between 0 and 1")
        decision_stale = float(
            source.get("SKEIN_ROUTER_DECISION_STALE", base.router_decision_stale) or 0
        )
        if decision_stale <= 0:
            raise ValueError("SKEIN_ROUTER_DECISION_STALE must be greater than zero")
        router_model = source.get("SKEIN_ROUTER_MODEL", base.router_model)
        watchdog_agent = _flag(source, "SKEIN_WATCHDOG_AGENT", base.watchdog_agent)
        watchdog_model = str(
            source.get("SKEIN_WATCHDOG_MODEL", base.watchdog_model) or ""
        ).strip()
        if watchdog_agent:
            if not (watchdog_model or str(router_model or "").strip()):
                raise ValueError(
                    "SKEIN_WATCHDOG_AGENT requires SKEIN_WATCHDOG_MODEL or SKEIN_ROUTER_MODEL"
                )
            if not (
                source.get("SKEIN_LLM_BASE", base.llm_base)
                and source.get("SKEIN_LLM_KEY", base.llm_key)
            ):
                raise ValueError(
                    "SKEIN_WATCHDOG_AGENT requires SKEIN_LLM_BASE and SKEIN_LLM_KEY"
                )
        router_intake = _flag(source, "SKEIN_ROUTER_INTAKE", base.router_intake)
        if router_intake:
            if mode != "model":
                raise ValueError("SKEIN_ROUTER_INTAKE requires SKEIN_ROUTER=model")
            if not str(router_model or "").strip():
                raise ValueError("SKEIN_ROUTER_INTAKE requires SKEIN_ROUTER_MODEL")
            if not (
                source.get("SKEIN_LLM_BASE", base.llm_base)
                and source.get("SKEIN_LLM_KEY", base.llm_key)
            ):
                raise ValueError(
                    "SKEIN_ROUTER_INTAKE requires SKEIN_LLM_BASE and SKEIN_LLM_KEY"
                )
        verifier_mode = (
            source.get("SKEIN_VERIFIER", base.verifier_mode) or "off"
        ).strip().lower()
        if verifier_mode not in VERIFIER_MODES:
            raise ValueError(f"SKEIN_VERIFIER must be one of {', '.join(VERIFIER_MODES)}")
        verifier_repos = _json(source, "SKEIN_VERIFIER_REPOS")
        if not all(
            isinstance(target, str)
            and target.strip()
            and isinstance(path, str)
            and path.strip()
            for target, path in verifier_repos.items()
        ):
            raise ValueError(
                "SKEIN_VERIFIER_REPOS must map repo targets to non-empty paths"
            )
        verifier_command = (source.get("SKEIN_VERIFIER_COMMAND", "") or "").strip()
        verifier_timeout = float(
            source.get("SKEIN_VERIFIER_TIMEOUT", base.verifier_timeout_s) or 0
        )
        if verifier_timeout <= 0:
            raise ValueError("SKEIN_VERIFIER_TIMEOUT must be greater than zero")
        if verifier_mode == "local" and not verifier_command:
            raise ValueError("SKEIN_VERIFIER_COMMAND is required for SKEIN_VERIFIER=local")
        if verifier_mode == "local" and not verifier_repos:
            raise ValueError("SKEIN_VERIFIER_REPOS is required for SKEIN_VERIFIER=local")
        require_control = _strict_flag(
            source,
            "SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION",
            verifier_mode == "local",
        )
        if require_control and verifier_mode == "off":
            raise ValueError(
                "SKEIN_REVIEW_REQUIRE_CONTROL_VERIFICATION requires a configured verifier"
            )
        webhook_secret = (
            source.get("SKEIN_GITHUB_WEBHOOK_SECRET", base.github_webhook_secret) or ""
        )
        if webhook_secret and len(webhook_secret) < 16:
            raise ValueError("SKEIN_GITHUB_WEBHOOK_SECRET must be at least 16 characters")
        trusted_associations = (
            tuple(
                item.strip().upper()
                for item in (
                    source.get(
                        "SKEIN_GITHUB_TRUSTED_ASSOCIATIONS",
                        ",".join(base.github_trusted_associations),
                    )
                    or ""
                ).split(",")
                if item.strip()
            )
            or base.github_trusted_associations
        )
        webhook_rate_limit = max(
            0,
            int(
                source.get(
                    "SKEIN_GITHUB_WEBHOOK_RATE_LIMIT", base.github_webhook_rate_limit
                )
                or 0
            ),
        )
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
            raise ValueError(
                "SKEIN_AUTH_PROVIDER is required when SKEIN_REQUIRE_AUTH=1"
            )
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
                raise ValueError("SKEIN_AUTH_SESSION_COOKIE is required for the http provider")
        timeout = float(source.get("SKEIN_AUTH_TIMEOUT", base.auth_timeout_s) or 0)
        cache_ttl = float(source.get("SKEIN_AUTH_CACHE_TTL", base.auth_cache_ttl_s) or 0)
        rate = int(source.get("SKEIN_API_RATE_LIMIT", base.api_rate_limit) or 0)
        resume_context_items = int(
            source.get("SKEIN_RESUME_CONTEXT_ITEMS", base.resume_context_items) or 0
        )
        if not 1 <= resume_context_items <= 20:
            raise ValueError("SKEIN_RESUME_CONTEXT_ITEMS must be between 1 and 20")
        inbox_limit = int(
            source.get("SKEIN_CONSOLE_INBOX_LIMIT", base.console_inbox_limit) or 0
        )
        if not 1 <= inbox_limit <= 200:
            raise ValueError("SKEIN_CONSOLE_INBOX_LIMIT must be between 1 and 200")
        forge_name = (source.get("SKEIN_FORGE", base.forge) or "").strip()
        github_token = source.get("SKEIN_GITHUB_TOKEN", base.github_token) or ""
        body_limit = int(source.get("SKEIN_API_BODY_LIMIT", base.api_body_limit) or 0)
        upload_limit = int(
            source.get("SKEIN_UPLOAD_BODY_LIMIT", base.upload_body_limit) or 0
        )
        agent = _flag(source, "SKEIN_AGENT", False)
        if agent and not (
            source.get("SKEIN_LLM_BASE", base.llm_base)
            and source.get("SKEIN_LLM_KEY", base.llm_key)
            and str(source.get("SKEIN_ROUTER_MODEL", base.router_model) or "").strip()
        ):
            raise ValueError(
                "SKEIN_AGENT requires SKEIN_LLM_BASE, SKEIN_LLM_KEY and SKEIN_ROUTER_MODEL"
            )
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
        if agent_worker == "local":
            if not agent:
                raise ValueError("SKEIN_AGENT_WORKER requires SKEIN_AGENT=1")
            if not (agent_repo and agent_command):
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
        return cls(
            db_path=source.get("SKEIN_DB", base.db_path),
            blob_root=source.get("SKEIN_BLOB_ROOT", base.blob_root),
            token=source.get("SKEIN_TOKEN", base.token),
            node_tokens={str(k): str(v) for k, v in node_tokens.items()},
            host=source.get("SKEIN_HOST", base.host),
            port=int(source.get("SKEIN_PORT", base.port)),
            control_url=source.get("SKEIN_CONTROL_URL", base.control_url),
            router_mode=mode,
            router_model=router_model,
            router_intake=router_intake,
            router_max_per_source_per_day=max(
                0, int(source.get("SKEIN_ROUTER_MAX_PER_SOURCE_PER_DAY", base.router_max_per_source_per_day) or 0)
            ),
            router_max_active=max(
                0, int(source.get("SKEIN_ROUTER_MAX_ACTIVE", base.router_max_active) or 0)
            ),
            router_max_batch=max_batch,
            router_min_confidence=min_confidence,
            router_decision_stale=decision_stale,
            llm_base=source.get("SKEIN_LLM_BASE", base.llm_base),
            llm_key=source.get("SKEIN_LLM_KEY", base.llm_key),
            llm_max_tokens=max(
                1, int(source.get("SKEIN_LLM_MAX_TOKENS", base.llm_max_tokens) or 0)
            ),
            llm_extra_body=_json(source, "SKEIN_LLM_EXTRA_BODY"),
            retain_workers=_flag(source, "SKEIN_WORKER_RETAIN", True),
            resume_context_items=resume_context_items,
            console_inbox_limit=inbox_limit,
            review_require_verification=_flag(
                source, "SKEIN_REVIEW_REQUIRE_VERIFICATION", True
            ),
            review_require_delivery=_flag(
                source, "SKEIN_REVIEW_REQUIRE_DELIVERY", False
            ),
            verifier_mode=verifier_mode,
            verifier_repos={str(k): str(v) for k, v in verifier_repos.items()},
            verifier_command=verifier_command,
            verifier_timeout_s=verifier_timeout,
            verifier_fetch=_flag(source, "SKEIN_VERIFIER_FETCH", False),
            review_require_control_verification=require_control,
            forge=forge_name,
            github_token=github_token,
            github_repos=github_repos,
            github_base=source.get("SKEIN_GITHUB_BASE", base.github_base),
            github_api=source.get("SKEIN_GITHUB_API", base.github_api),
            github_pr_draft=_flag(source, "SKEIN_GITHUB_PR_DRAFT", True),
            github_webhook_secret=webhook_secret,
            github_bot_login=source.get("SKEIN_GITHUB_BOT_LOGIN", base.github_bot_login),
            github_trusted_associations=trusted_associations,
            github_webhook_rate_limit=webhook_rate_limit,
            github_reply=_flag(source, "SKEIN_GITHUB_REPLY", False),
            public_url=source.get("SKEIN_PUBLIC_URL", base.public_url),
            api_rate_limit=rate if rate > 0 else base.api_rate_limit,
            api_body_limit=body_limit if body_limit > 0 else base.api_body_limit,
            upload_body_limit=(
                upload_limit if upload_limit > 0 else base.upload_body_limit
            ),
            api_trace=_flag(source, "SKEIN_API_TRACE", False),
            api_docs=_flag(source, "SKEIN_API_DOCS", False),
            connectors=connectors,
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
            watchdog=_flag(source, "SKEIN_WATCHDOG", False),
            watchdog_interval=int(
                source.get("SKEIN_WATCHDOG_INTERVAL", base.watchdog_interval)
            ),
            watchdog_tickets=_flag(source, "SKEIN_WATCHDOG_TICKETS", False),
            watchdog_agent=watchdog_agent,
            watchdog_model=watchdog_model,
            agent=agent,
            agent_db=(source.get("SKEIN_AGENT_DB", "") or "").strip(),
            agent_worker=agent_worker,
            agent_repo=agent_repo,
            agent_worktrees=(source.get("SKEIN_AGENT_WORKTREES", "") or "").strip(),
            agent_command=[part for part in agent_command],
            agent_verify=(source.get("SKEIN_AGENT_VERIFY", "") or "").strip(),
            agent_env=_csv(source.get("SKEIN_AGENT_ENV", "")),
            agent_timeout_s=agent_timeout,
            agent_verify_timeout_s=agent_verify_timeout,
        )
