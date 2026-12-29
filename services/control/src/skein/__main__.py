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
from skein.agent.container_driver import ContainerWorkerDriver
from skein.agent.local_driver import LocalWorktreeWorkerDriver
from skein.agent.remote_daemon_driver import RemoteDaemonWorkerDriver
from skein.api import create_app
from skein.auth_providers import build as build_authenticator
from skein.config import Config
from skein.llm import build_model_client, profile_from_config, worker_model_env
from skein.project_hub import Hub

USAGE = """usage: python -m skein [COMMAND]

  serve            run the control plane (default when no command is given)
  version          print the version
"""


def build_agent(cfg: Config) -> SuperAgent:
    """The Super Agent core from the environment: its database, model client and worker."""
    db_path = Path(cfg.db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    model_profile = profile_from_config(cfg)
    worker_env = worker_model_env(model_profile)
    driver = None
    worktree_root = (
        Path(cfg.agent_worktrees) if cfg.agent_worktrees else db_path.parent / "worktrees"
    )
    if cfg.agent_worker == "local":
        driver = LocalWorktreeWorkerDriver(
            repo_path=cfg.agent_repo,
            worktree_root=worktree_root,
            agent_command=cfg.agent_command,
            verify_command=cfg.agent_verify,
            verify_rules=cfg.agent_verify_rules,
            stall_timeout_s=cfg.agent_stall_timeout_s,
            pass_through=cfg.agent_env,
            model_env=worker_env,
            agent_timeout_s=cfg.agent_timeout_s,
            verify_timeout_s=cfg.agent_verify_timeout_s,
        )
    elif cfg.agent_worker == "container":
        driver = ContainerWorkerDriver(
            image=cfg.agent_container_image,
            repo_path=cfg.agent_repo,
            worktree_root=worktree_root,
            agent_command=cfg.agent_command,
            verify_command=cfg.agent_verify,
            verify_rules=cfg.agent_verify_rules,
            stall_timeout_s=cfg.agent_stall_timeout_s,
            pass_through=cfg.agent_env,
            model_env=worker_env,
            agent_timeout_s=cfg.agent_timeout_s,
            verify_timeout_s=cfg.agent_verify_timeout_s,
            runtime=cfg.agent_container_runtime,
            network=cfg.agent_container_network,
            workdir=cfg.agent_container_workdir,
            container_options=cfg.agent_container_options,
        )
    elif cfg.agent_worker == "daemon":
        driver = RemoteDaemonWorkerDriver(
            base_url=cfg.agent_daemon_url,
            token=cfg.agent_daemon_token,
            timeout_s=cfg.agent_daemon_timeout_s,
        )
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
        projects: dict[str, tuple[str, SuperAgent]] = {}
        default_key = ""
        if hub:
            for item in hub.all():
                if not hub.execution_ready(item):
                    continue
                key = str(item["id"])
                try:
                    profile = hub.profile(item)
                except Exception as exc:  # noqa: BLE001 - one broken project must not stop others
                    logging.getLogger("skein").warning(
                        "project %s unavailable: %s", key, exc
                    )
                    continue
                project = build_agent(profile.config)
                if project.delivery:
                    project.delivery.preview_handler = profile.handler
                project.architecture_provider = architecture.make_provider(
                    repo=profile.config.agent_repo,
                    resolver=(lambda key=key: hub.architecture_context(key)) if hub else None,
                )
                project.workspace = {
                    "project": item["title"],
                    "repository": str(item["repository"]),
                }
                project.worker_note_provider = lambda key=key: hub.worker_logs_note(key)
                projects[key] = (profile.title, project)
                if not default_key:
                    default_key = key
        if default_key:
            agent = projects[default_key][1]
        else:
            agent = build_agent(cfg)
            agent.architecture_provider = architecture.make_provider(
                repo=cfg.agent_repo,
                resolver=(lambda: hub.architecture_context("")) if hub else None,
            )
            agent.workspace = {"project": "", "repository": str(cfg.agent_repo or "")}
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(f"invalid configuration: {exc}") from exc

    logging.getLogger("skein").info("human auth: %s", getattr(authenticator, "name", "none"))
    app = create_app(
        agent,
        token=cfg.token,
        authenticator=authenticator,
        docs=cfg.api_docs,
        console_dir=cfg.console_dir or None,
        projects=projects,
        hub=hub,
        build_agent=build_agent,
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
    if cfg.agent_worker == "off" and getattr(app.state.agent, "driver", None) is None:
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
