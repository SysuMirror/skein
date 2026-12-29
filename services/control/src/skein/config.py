"""Runtime configuration. Read from the environment, in one place.

Every key is documented in ``.env.example`` and ``docs/configuration.md``. There are no
compatibility aliases for old keys: a key that is not listed here is ignored.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field

from skein.access import ROLES

_TRUE = ("1", "true", "yes")
_AGENT_WORKERS = ("off", "local", "container", "daemon")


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


def parse_case_runners(raw: str) -> dict[str, dict]:
    error = "SKEIN_AGENT_CASE_RUNNERS must map names to paths, argv and contract"
    try:
        runners = json.loads(raw.strip() or "{}")
    except ValueError as exc:
        raise ValueError(error) from exc
    if not isinstance(runners, dict) or len(runners) > 8:
        raise ValueError(error)
    for name, entry in runners.items():
        if not (
            name.strip() and name.isprintable() and len(name) <= 64
            and isinstance(entry, dict) and set(entry) - {"fields", "reference_argv", "expand_argv", "vary"} == {"paths", "argv", "contract"}
            and ("fields" not in entry or (
                isinstance(entry["fields"], list) and 0 < len(entry["fields"]) <= 32
                and all(isinstance(v, str) and v.isidentifier() for v in entry["fields"])
                and len(set(entry["fields"])) == len(entry["fields"])
            ))
            and ("expand_argv" not in entry or "reference_argv" in entry)
            and ("vary" not in entry or (
                "reference_argv" in entry and isinstance(entry["vary"], list)
                and all(isinstance(v, str) and v in entry.get("fields", []) for v in entry["vary"])
                and 0 < len(entry["vary"]) <= 8 and len(set(entry["vary"])) == len(entry["vary"])
            ))
            and isinstance(entry["contract"], str) and 0 < len(entry["contract"].strip()) <= 4000
            and all(
                isinstance(entry[k], list) and entry[k]
                and all(isinstance(v, str) and v.strip() and "\x00" not in v for v in entry[k])
                for k in ("paths", "argv", "reference_argv", "expand_argv") if k in entry
            )
        ):
            raise ValueError(error)
    return runners


def parse_verify_rules(raw: str) -> dict[str, dict]:
    """Only the operator can supply commands. Reject typos instead of skipping a check."""
    error = "SKEIN_AGENT_VERIFY_RULES must map names to {paths: [glob, ...], command: string}"
    try:
        rules = json.loads(raw.strip() or "{}")
    except ValueError as exc:
        raise ValueError(error) from exc
    if not isinstance(rules, dict) or len(rules) > 32:
        raise ValueError(error)
    for name, rule in rules.items():
        if not (
            0 < len(name) <= 64 and name.isprintable() and name.strip() == name
            and name != "baseline"
            and isinstance(rule, dict) and set(rule) == {"paths", "command"}
            and isinstance(rule["command"], str) and rule["command"].strip()
            and isinstance(rule["paths"], list) and rule["paths"]
            and all(isinstance(p, str) and p.strip() for p in rule["paths"])
        ):
            raise ValueError(error)
    return rules


def _csv(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in (value or "").split(",") if item.strip())


def _number(source: dict[str, str], key: str, default: float) -> float:
    raw = source.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{key} must be a number") from exc


def _integer(source: dict[str, str], key: str, default: int) -> int:
    raw = source.get(key)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{key} must be an integer") from exc


@dataclass(frozen=True)
class Config:
    # Core
    db_path: str = "data/skein.db"
    mysql_host: str = ""
    mysql_port: int = 3306
    mysql_database: str = ""
    mysql_user: str = ""
    mysql_password: str = ""
    db_table_prefix: str = ""
    host: str = "127.0.0.1"
    port: int = 7800
    token: str = ""
    feedback_token: str = field(default="", repr=False)
    console_dir: str = ""
    project_hub: str = ""
    api_docs: bool = False
    log_format: str = "text"

    # Unified model access (control plane + worker coding agents)
    model_protocol: str = "openai"
    llm_base: str = ""
    llm_key: str = ""
    llm_max_tokens: int = 1200
    llm_context_tokens: int = 0
    llm_extra_body: dict = field(default_factory=dict)
    agent_model: str = ""

    # Worker execution plane
    agent_worker: str = "off"
    agent_repo: str = ""
    agent_worktrees: str = ""
    agent_command: list[str] = field(default_factory=list)
    agent_verify: str = ""
    agent_verify_rules: dict[str, dict] = field(default_factory=dict)
    agent_stall_timeout_s: float = 0.0
    agent_delivery: list[str] = field(default_factory=list)
    agent_acceptance: str = "off"
    agent_reviewer_model: str = ""
    agent_case_runners: dict[str, dict] = field(default_factory=dict)
    agent_env: tuple[str, ...] = ()
    agent_timeout_s: float = 900.0
    agent_verify_timeout_s: float = 300.0
    agent_max_concurrent: int = 2
    agent_container_image: str = ""
    agent_container_runtime: str = "docker"
    agent_container_network: str = "none"
    agent_container_workdir: str = "/workspace"
    agent_container_options: list[str] = field(default_factory=list)
    agent_daemon_url: str = ""
    agent_daemon_token: str = ""
    agent_daemon_timeout_s: float = 900.0

    # Conversation / context / feedback
    chat_wait_s: float = 30.0
    thread_messages: int = 12
    thread_summary_after: int = 30
    memory_inline: int = 12
    pulse_interval_s: float = 30.0
    feedback_cooldown_s: float = 300.0
    waiting_remind_after_s: float = 600.0
    intake_rules: dict = field(default_factory=dict)
    intake_rate_limit: int = 0
    watchdog: str = "off"
    watchdog_interval_s: float = 60.0
    watchdog_model: str = ""

    # Human authentication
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

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        source = os.environ if env is None else env
        base = cls()

        worker = (source.get("SKEIN_AGENT_WORKER", base.agent_worker) or "off").strip().lower()
        if worker not in _AGENT_WORKERS:
            raise ValueError(f"SKEIN_AGENT_WORKER must be one of {', '.join(_AGENT_WORKERS)}")
        repo = (source.get("SKEIN_AGENT_REPO", "") or "").strip()
        try:
            command = json.loads(source.get("SKEIN_AGENT_COMMAND", "") or "[]")
        except json.JSONDecodeError:
            command = None
        if not (isinstance(command, list) and all(isinstance(part, str) and part.strip() for part in command)):
            raise ValueError("SKEIN_AGENT_COMMAND must be a JSON array of non-empty strings")
        if worker in ("local", "container") and not (repo and command):
            raise ValueError(
                f"SKEIN_AGENT_WORKER={worker} requires SKEIN_AGENT_REPO and SKEIN_AGENT_COMMAND"
            )
        container_image = (
            source.get("SKEIN_AGENT_CONTAINER_IMAGE", base.agent_container_image) or ""
        ).strip()
        if worker == "container" and not container_image:
            raise ValueError("SKEIN_AGENT_WORKER=container requires SKEIN_AGENT_CONTAINER_IMAGE")
        container_runtime = (
            source.get("SKEIN_AGENT_CONTAINER_RUNTIME", base.agent_container_runtime) or "docker"
        ).strip()
        if not container_runtime:
            raise ValueError("SKEIN_AGENT_CONTAINER_RUNTIME must not be empty")
        container_network = (
            source.get("SKEIN_AGENT_CONTAINER_NETWORK", base.agent_container_network) or "none"
        ).strip() or "none"
        container_workdir = (
            source.get("SKEIN_AGENT_CONTAINER_WORKDIR", base.agent_container_workdir) or "/workspace"
        ).strip()
        if not container_workdir.startswith("/"):
            raise ValueError("SKEIN_AGENT_CONTAINER_WORKDIR must be an absolute container path")
        try:
            container_options = json.loads(
                source.get("SKEIN_AGENT_CONTAINER_OPTIONS", "") or "[]"
            )
        except json.JSONDecodeError:
            container_options = None
        if not (
            isinstance(container_options, list)
            and all(isinstance(item, str) and item.strip() for item in container_options)
        ):
            raise ValueError("SKEIN_AGENT_CONTAINER_OPTIONS must be a JSON array of strings")
        daemon_url = str(source.get("SKEIN_AGENT_DAEMON_URL", base.agent_daemon_url) or "").strip()
        daemon_token = str(
            source.get("SKEIN_AGENT_DAEMON_TOKEN", base.agent_daemon_token) or ""
        ).strip()
        daemon_timeout = _number(source, "SKEIN_AGENT_DAEMON_TIMEOUT", base.agent_daemon_timeout_s)
        if daemon_timeout <= 0:
            raise ValueError("SKEIN_AGENT_DAEMON_TIMEOUT must be greater than zero")
        if worker == "daemon":
            if not daemon_url:
                raise ValueError("SKEIN_AGENT_WORKER=daemon requires SKEIN_AGENT_DAEMON_URL")
            if not daemon_token:
                raise ValueError("SKEIN_AGENT_WORKER=daemon requires SKEIN_AGENT_DAEMON_TOKEN")
            if not daemon_url.lower().startswith(("http://", "https://")):
                raise ValueError("SKEIN_AGENT_DAEMON_URL must be an http:// or https:// URL")
        timeout = _number(source, "SKEIN_AGENT_TIMEOUT", base.agent_timeout_s)
        if timeout <= 0:
            raise ValueError("SKEIN_AGENT_TIMEOUT must be greater than zero")
        stall = _number(source, "SKEIN_AGENT_STALL_TIMEOUT", base.agent_stall_timeout_s)
        if not math.isfinite(stall) or stall < 0 or (stall and stall >= timeout):
            raise ValueError("SKEIN_AGENT_STALL_TIMEOUT must be zero or below SKEIN_AGENT_TIMEOUT")
        acceptance = (source.get("SKEIN_AGENT_ACCEPTANCE") or "off").strip().lower()
        if acceptance not in ("off", "review", "repair"):
            raise ValueError("SKEIN_AGENT_ACCEPTANCE must be off, review or repair")
        if acceptance != "off" and worker not in ("local", "container"):
            raise ValueError("SKEIN_AGENT_ACCEPTANCE requires a local or container worker")
        try:
            delivery = json.loads(source.get("SKEIN_AGENT_DELIVERY", "") or "[]")
        except ValueError:
            delivery = None
        if not isinstance(delivery, list) or not all(
            isinstance(arg, str) and arg.strip() and "\x00" not in arg for arg in delivery
        ):
            raise ValueError("SKEIN_AGENT_DELIVERY must be a JSON command array")
        if delivery and acceptance == "off":
            raise ValueError("SKEIN_AGENT_DELIVERY requires SKEIN_AGENT_ACCEPTANCE")
        runners = parse_case_runners(source.get("SKEIN_AGENT_CASE_RUNNERS", ""))
        if runners and acceptance == "off":
            raise ValueError("SKEIN_AGENT_CASE_RUNNERS requires SKEIN_AGENT_ACCEPTANCE")
        rules = parse_verify_rules(source.get("SKEIN_AGENT_VERIFY_RULES", ""))
        if worker == "daemon" and (stall or rules):
            raise ValueError("Set --stall-timeout and --verify-rules on the worker daemon")
        verify_timeout = _number(source, "SKEIN_AGENT_VERIFY_TIMEOUT", base.agent_verify_timeout_s)
        if verify_timeout <= 0:
            raise ValueError("SKEIN_AGENT_VERIFY_TIMEOUT must be greater than zero")
        max_concurrent = _integer(source, "SKEIN_AGENT_MAX_CONCURRENT", base.agent_max_concurrent)
        if max_concurrent < 1:
            raise ValueError("SKEIN_AGENT_MAX_CONCURRENT must be at least 1")

        chat_wait = _number(source, "SKEIN_CHAT_WAIT", base.chat_wait_s)
        if chat_wait < 0:
            raise ValueError("SKEIN_CHAT_WAIT must not be negative")
        thread_messages = _integer(source, "SKEIN_THREAD_MESSAGES", base.thread_messages)
        if thread_messages < 1:
            raise ValueError("SKEIN_THREAD_MESSAGES must be at least 1")
        summary_after = _integer(source, "SKEIN_THREAD_SUMMARY_AFTER", base.thread_summary_after)
        if summary_after < 0:
            raise ValueError("SKEIN_THREAD_SUMMARY_AFTER must not be negative")
        memory_inline = _integer(source, "SKEIN_MEMORY_INLINE", base.memory_inline)
        if memory_inline < 1:
            raise ValueError("SKEIN_MEMORY_INLINE must be at least 1")
        pulse_interval = _number(source, "SKEIN_PULSE_INTERVAL", base.pulse_interval_s)
        if pulse_interval < 0:
            raise ValueError("SKEIN_PULSE_INTERVAL must not be negative")
        cooldown = _number(source, "SKEIN_FEEDBACK_COOLDOWN", base.feedback_cooldown_s)
        if cooldown < 0:
            raise ValueError("SKEIN_FEEDBACK_COOLDOWN must not be negative")
        remind_after = _number(source, "SKEIN_WAITING_REMIND_AFTER", base.waiting_remind_after_s)
        if remind_after < 0:
            raise ValueError("SKEIN_WAITING_REMIND_AFTER must not be negative")
        intake_rate_limit = _integer(source, "SKEIN_INTAKE_RATE_LIMIT", base.intake_rate_limit)
        if intake_rate_limit < 0:
            raise ValueError("SKEIN_INTAKE_RATE_LIMIT must not be negative")
        watchdog = (source.get("SKEIN_WATCHDOG", base.watchdog) or "off").strip().lower()
        if watchdog not in ("off", "on"):
            raise ValueError("SKEIN_WATCHDOG must be 'off' or 'on'")
        watchdog_interval = _number(
            source, "SKEIN_WATCHDOG_INTERVAL", base.watchdog_interval_s
        )
        if watchdog_interval <= 0:
            raise ValueError("SKEIN_WATCHDOG_INTERVAL must be greater than zero")

        raw_require = source.get("SKEIN_REQUIRE_AUTH")
        if raw_require is not None and not raw_require.strip():
            raise ValueError("SKEIN_REQUIRE_AUTH must be 1 or 0")
        require_auth = _strict_flag(source, "SKEIN_REQUIRE_AUTH", False)
        provider = (source.get("SKEIN_AUTH_PROVIDER", "") or "").strip()
        if provider.lower() == "none":
            if require_auth:
                raise ValueError("SKEIN_AUTH_PROVIDER=none is not allowed when SKEIN_REQUIRE_AUTH=1")
            provider = ""
        if require_auth and not provider:
            raise ValueError("SKEIN_AUTH_PROVIDER is required when SKEIN_REQUIRE_AUTH=1")
        if provider and provider not in ("http", "headers") and not provider.startswith("module:"):
            raise ValueError(
                "SKEIN_AUTH_PROVIDER must be 'http', 'headers', 'module:<module>:<factory>' or 'none'"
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
        session_cookie = source.get("SKEIN_AUTH_SESSION_COOKIE", base.auth_session_cookie).strip()
        if provider == "http":
            if not verify_url:
                raise ValueError("SKEIN_AUTH_VERIFY_URL is required for the http provider")
            if not session_cookie:
                raise ValueError("SKEIN_AUTH_SESSION_COOKIE is required for the http provider")
        auth_timeout = _number(source, "SKEIN_AUTH_TIMEOUT", base.auth_timeout_s)
        cache_ttl = _number(source, "SKEIN_AUTH_CACHE_TTL", base.auth_cache_ttl_s)
        model_protocol = (
            source.get("SKEIN_MODEL_PROTOCOL", base.model_protocol) or "openai"
        ).strip().lower()
        if model_protocol not in ("openai", "anthropic"):
            raise ValueError("SKEIN_MODEL_PROTOCOL must be 'openai' or 'anthropic'")
        llm_max_tokens = _integer(source, "SKEIN_LLM_MAX_TOKENS", base.llm_max_tokens)
        if llm_max_tokens < 1:
            raise ValueError("SKEIN_LLM_MAX_TOKENS must be at least 1")
        llm_context_tokens = _integer(
            source, "SKEIN_MODEL_CONTEXT_TOKENS", base.llm_context_tokens
        )
        if llm_context_tokens < 0:
            raise ValueError("SKEIN_MODEL_CONTEXT_TOKENS must be zero or positive")
        port = _integer(source, "SKEIN_PORT", base.port)
        mysql_host = (source.get("SKEIN_MYSQL_HOST", base.mysql_host) or "").strip()
        mysql_port = _integer(source, "SKEIN_MYSQL_PORT", base.mysql_port)
        if not 1 <= mysql_port <= 65535:
            raise ValueError("SKEIN_MYSQL_PORT must be between 1 and 65535")
        mysql_database = (source.get("SKEIN_MYSQL_DATABASE", base.mysql_database) or "").strip()
        mysql_user = (source.get("SKEIN_MYSQL_USER", base.mysql_user) or "").strip()
        mysql_password = source.get("SKEIN_MYSQL_PASSWORD", base.mysql_password) or ""
        if mysql_host and not mysql_database:
            raise ValueError("SKEIN_MYSQL_DATABASE is required when SKEIN_MYSQL_HOST is set")
        if mysql_host and not mysql_user:
            raise ValueError("SKEIN_MYSQL_USER is required when SKEIN_MYSQL_HOST is set")

        return cls(
            db_path=source.get("SKEIN_DB", base.db_path),
            mysql_host=mysql_host,
            mysql_port=mysql_port,
            mysql_database=mysql_database,
            mysql_user=mysql_user,
            mysql_password=mysql_password,
            host=source.get("SKEIN_HOST", base.host),
            port=port,
            token=source.get("SKEIN_TOKEN", base.token),
            feedback_token=source.get("SKEIN_FEEDBACK_TOKEN", "").strip(),
            console_dir=source.get("SKEIN_CONSOLE_DIR", base.console_dir),
            project_hub=source.get("SKEIN_PROJECT_HUB", "").strip(),
            api_docs=_flag(source, "SKEIN_DOCS", False),
            log_format=(source.get("SKEIN_LOG_FORMAT", base.log_format) or "text").strip().lower(),
            model_protocol=model_protocol,
            llm_base=source.get("SKEIN_LLM_BASE", base.llm_base),
            llm_key=source.get("SKEIN_LLM_KEY", base.llm_key),
            llm_max_tokens=llm_max_tokens,
            llm_context_tokens=llm_context_tokens,
            llm_extra_body=_json(source, "SKEIN_LLM_EXTRA_BODY"),
            agent_model=str(source.get("SKEIN_AGENT_MODEL", base.agent_model) or "").strip(),
            agent_worker=worker,
            agent_repo=repo,
            agent_worktrees=(source.get("SKEIN_AGENT_WORKTREES", "") or "").strip(),
            agent_command=list(command),
            agent_verify=(source.get("SKEIN_AGENT_VERIFY", "") or "").strip(),
            agent_env=_csv(source.get("SKEIN_AGENT_ENV", "")),
            agent_timeout_s=timeout,
            agent_stall_timeout_s=stall,
            agent_delivery=delivery,
            agent_acceptance=acceptance,
            agent_case_runners=runners,
            agent_reviewer_model=source.get("SKEIN_AGENT_REVIEWER_MODEL", "").strip(),
            agent_verify_rules=rules,
            agent_verify_timeout_s=verify_timeout,
            agent_max_concurrent=max_concurrent,
            agent_container_image=container_image,
            agent_container_runtime=container_runtime,
            agent_container_network=container_network,
            agent_container_workdir=container_workdir,
            agent_container_options=list(container_options),
            agent_daemon_url=daemon_url,
            agent_daemon_token=daemon_token,
            agent_daemon_timeout_s=daemon_timeout,
            chat_wait_s=chat_wait,
            thread_messages=thread_messages,
            thread_summary_after=summary_after,
            memory_inline=memory_inline,
            pulse_interval_s=pulse_interval,
            feedback_cooldown_s=cooldown,
            waiting_remind_after_s=remind_after,
            intake_rules=_json(source, "SKEIN_INTAKE_RULES"),
            intake_rate_limit=intake_rate_limit,
            watchdog=watchdog,
            watchdog_interval_s=watchdog_interval,
            watchdog_model=str(source.get("SKEIN_WATCHDOG_MODEL", base.watchdog_model) or "").strip(),
            auth_provider=provider,
            auth_login_url=source.get("SKEIN_AUTH_LOGIN_URL", base.auth_login_url),
            auth_logout_url=source.get("SKEIN_AUTH_LOGOUT_URL", base.auth_logout_url),
            auth_session_cookie=session_cookie,
            auth_verify_url=verify_url,
            auth_revoke_url=source.get("SKEIN_AUTH_REVOKE_URL", base.auth_revoke_url),
            auth_verify_format=verify_format,
            auth_client_id=source.get("SKEIN_AUTH_CLIENT_ID", base.auth_client_id),
            auth_client_secret=source.get("SKEIN_AUTH_CLIENT_SECRET", base.auth_client_secret),
            auth_timeout_s=auth_timeout if auth_timeout > 0 else base.auth_timeout_s,
            auth_cache_ttl_s=cache_ttl if cache_ttl > 0 else base.auth_cache_ttl_s,
            auth_default_role=default_role,
            auth_role_field=source.get("SKEIN_AUTH_ROLE_FIELD", base.auth_role_field),
            auth_groups_field=source.get("SKEIN_AUTH_GROUPS_FIELD", base.auth_groups_field),
            auth_owner_groups=_csv(
                source.get("SKEIN_AUTH_OWNER_GROUPS", ",".join(base.auth_owner_groups))
            ),
            auth_admin_groups=_csv(
                source.get("SKEIN_AUTH_ADMIN_GROUPS", ",".join(base.auth_admin_groups))
            ),
            auth_require_internal=_flag(
                source, "SKEIN_AUTH_REQUIRE_INTERNAL", base.auth_require_internal
            ),
            auth_proxy_secret=source.get("SKEIN_AUTH_PROXY_SECRET", base.auth_proxy_secret),
            auth_header_user=source.get("SKEIN_AUTH_HEADER_USER", base.auth_header_user),
            auth_header_email=source.get("SKEIN_AUTH_HEADER_EMAIL", base.auth_header_email),
            auth_header_name=source.get("SKEIN_AUTH_HEADER_NAME", base.auth_header_name),
            auth_header_groups=source.get("SKEIN_AUTH_HEADER_GROUPS", base.auth_header_groups),
            auth_header_role=source.get("SKEIN_AUTH_HEADER_ROLE", base.auth_header_role),
            auth_settings=_json(source, "SKEIN_AUTH_SETTINGS"),
        )
