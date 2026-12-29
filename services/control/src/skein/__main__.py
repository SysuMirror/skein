"""Process entry point: ``python -m skein``.

- no arguments / ``serve``: run the control plane;
- ``version``: print the version.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import uvicorn

from skein import __version__, architecture, logbuf
from skein.agent import AgentStore, SuperAgent
from skein.api import create_app
from skein.auth_providers import build as build_authenticator
from skein.config import Config
from skein.llm import build_model_client, profile_from_config
from skein.project_hub import Hub
from skein.projects import build_driver, register_project_runtime

USAGE = """usage: python -m skein [COMMAND]

  serve            run the control plane (default when no command is given)
  version          print the version
"""


def build_agent(cfg: Config) -> SuperAgent:
    """The Super Agent core from the environment: its database, model client and worker."""
    db_path = Path(cfg.db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    model_profile = profile_from_config(cfg)
    driver = build_driver(cfg)
    mysql = (
        {
            "host": cfg.mysql_host,
            "port": cfg.mysql_port,
            "user": cfg.mysql_user,
            "password": cfg.mysql_password,
            "database": cfg.mysql_database,
        }
        if cfg.mysql_host
        else None
    )
    store = AgentStore.open(
        db_path,
        mysql=mysql,
        table_prefix=cfg.db_table_prefix or ("agent_" if mysql else ""),
    )
    logging.getLogger("skein").info(
        "super agent core: db=%s worker=%s model=%s protocol=%s",
        (
            f"mysql://{cfg.mysql_user}@{cfg.mysql_host}:{cfg.mysql_port}/{cfg.mysql_database}"
            f" prefix={cfg.db_table_prefix or 'agent_'}"
            if mysql
            else db_path
        ),
        cfg.agent_worker,
        model_profile.model or "-",
        model_profile.protocol,
    )
    return SuperAgent(
        store,
        model_client=build_model_client(model_profile),
        model=model_profile.model or "router",
        driver=driver,
        delivery_command=cfg.agent_delivery,
        acceptance_mode=cfg.agent_acceptance,
        reviewer_model=model_profile.reviewer_model,
        case_runners=cfg.agent_case_runners,
        chat_wait_s=cfg.chat_wait_s,
        thread_messages=cfg.thread_messages,
        thread_summary_after=cfg.thread_summary_after,
        memory_inline=cfg.memory_inline,
        pulse_interval_s=cfg.pulse_interval_s,
        feedback_cooldown_s=cfg.feedback_cooldown_s,
        waiting_remind_after_s=cfg.waiting_remind_after_s,
        max_concurrent=cfg.agent_max_concurrent,
        intake_rules=cfg.intake_rules,
        intake_rate_limit=cfg.intake_rate_limit,
        watchdog=cfg.watchdog,
        watchdog_interval_s=cfg.watchdog_interval_s,
        watchdog_model=model_profile.watchdog_model,
    )


def build(cfg: Config | None = None) -> tuple:
    """Assemble the control plane without starting HTTP."""
    try:
        cfg = cfg if cfg is not None else Config.from_env()
        authenticator = build_authenticator(cfg)
        hub = Hub(cfg) if cfg.project_hub else None
        agent = build_agent(cfg)
        agent.architecture_provider = architecture.make_provider(
            repo=cfg.agent_repo,
            resolver=(lambda: hub.architecture_context("")) if hub else None,
        )
        if cfg.agent_repo:
            agent.workspace = {"project": "", "repository": str(cfg.agent_repo)}
        if hub:
            for item in hub.all():
                if not hub.execution_ready(item):
                    continue
                key = str(item["id"])
                try:
                    profile = hub.profile(item)
                    register_project_runtime(agent, hub, item, profile)
                except Exception as exc:  # noqa: BLE001 - one broken project must not stop others
                    logging.getLogger("skein").warning(
                        "project %s unavailable: %s", key, exc
                    )
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(f"invalid configuration: {exc}") from exc

    logging.getLogger("skein").info("human auth: %s", getattr(authenticator, "name", "none"))
    app = create_app(
        agent,
        token=cfg.token,
        feedback_token=cfg.feedback_token,
        authenticator=authenticator,
        docs=cfg.api_docs,
        console_dir=cfg.console_dir or None,
        hub=hub,
    )
    return app, cfg


def serve() -> None:
    try:
        cfg = Config.from_env()
    except ValueError as exc:
        raise SystemExit(f"invalid configuration: {exc}") from exc
    logbuf.install(fmt=cfg.log_format)
    log = logging.getLogger("skein")
    app, cfg = build(cfg)
    log.info("control plane started db=%s port=%s", cfg.db_path, cfg.port)
    if not cfg.token:
        log.warning("SKEIN_TOKEN is empty: machines cannot authenticate to /internal/*")
    if not cfg.auth_provider:
        log.warning(
            "SKEIN_AUTH_PROVIDER is empty: no human can sign in; configure an external"
            " authenticator to open the console"
        )
    if not (cfg.llm_base and cfg.llm_key and cfg.agent_model):
        log.warning(
            "model gateway is not configured: set SKEIN_LLM_BASE, SKEIN_LLM_KEY and"
            " SKEIN_AGENT_MODEL, otherwise Router turns report errors"
        )
    if not app.state.agent._any_driver():
        log.warning(
            "no worker driver configured (SKEIN_AGENT_WORKER=off): work can be filed and"
            " planned but not executed"
        )
    uvicorn.run(app, host=cfg.host, port=cfg.port)


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else list(argv)
    if not args or args[0] == "serve":
        serve()
    elif args[0] in ("version", "--version", "-V"):
        print(f"skein {__version__}")
    elif args[0] in ("-h", "--help", "help"):
        print(USAGE, end="")
    else:
        print(f"unknown command: {args[0]}\n\n{USAGE}", end="", file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
