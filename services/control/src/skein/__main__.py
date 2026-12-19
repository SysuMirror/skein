"""Process entry point: ``python -m skein``.

- no arguments / ``serve``: run the control plane;
- ``node …`` / ``connector …``: management commands (see ``skein.cli``);
- ``version``: print the version.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import uvicorn

from skein import __version__, cli, db, logbuf
from skein.agent import AgentStore, SuperAgent
from skein.agent.local_driver import LocalWorktreeWorkerDriver
from skein.api import create_app
from skein.auth_providers import build as build_authenticator
from skein.config import Config
from skein.connectors import ConnectorStore
from skein.forge import PullRequestService, build_forges
from skein.llm import OpenAICompatModel
from skein.node_tokens import NodeTokenStore
from skein.notify import ForgeReplyChannel, Notifier
from skein.verifier import LocalVerifier

USAGE = """usage: python -m skein [COMMAND]

  serve            run the control plane (default when no command is given)
  node …           issue, rotate and revoke per-node tokens
  connector …      manage connector credentials for the public API
  version          print the version
"""


def build_verifier(cfg: Config) -> LocalVerifier | None:
    """The configured independent verifier, or None when review trusts the node alone."""
    if cfg.verifier_mode == "off":
        return None
    return LocalVerifier(
        cfg.verifier_repos,
        cfg.verifier_command,
        timeout_s=cfg.verifier_timeout_s,
        fetch=cfg.verifier_fetch,
    )


def build_agent(cfg: Config) -> SuperAgent | None:
    """The Super Agent core, or None while SKEIN_AGENT is off."""
    if not cfg.agent:
        return None
    db_path = Path(
        cfg.agent_db
        or Path(cfg.db_path).with_name(f"{Path(cfg.db_path).stem}-agent.db")
    )
    db_path.parent.mkdir(parents=True, exist_ok=True)
    driver = None
    if cfg.agent_worker == "local":
        driver = LocalWorktreeWorkerDriver(
            repo_path=cfg.agent_repo,
            worktree_root=cfg.agent_worktrees or db_path.parent / "worktrees",
            agent_command=cfg.agent_command,
            verify_command=cfg.agent_verify,
            pass_through=cfg.agent_env,
            agent_timeout_s=cfg.agent_timeout_s,
            verify_timeout_s=cfg.agent_verify_timeout_s,
        )
    log = logging.getLogger("skein")
    log.info(
        "super agent core: db=%s worker=%s",
        db_path,
        cfg.agent_worker,
    )
    return SuperAgent(
        AgentStore.open(db_path),
        model_client=OpenAICompatModel(
            cfg.llm_base,
            cfg.llm_key,
            max_tokens=cfg.llm_max_tokens,
            extra_body=cfg.llm_extra_body,
        ),
        model=cfg.router_model,
        driver=driver,
    )


def build(cfg: Config | None = None) -> tuple:
    """Assemble the control plane without starting HTTP."""
    try:
        cfg = cfg if cfg is not None else Config.from_env()
        Path(cfg.db_path).parent.mkdir(parents=True, exist_ok=True)
        Path(cfg.blob_root).parent.mkdir(parents=True, exist_ok=True)
        Path(cfg.blob_root).mkdir(parents=True, exist_ok=True)
        conn = db.connect(cfg.db_path)
        db.migrate(conn)
        authenticator = build_authenticator(cfg)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(f"invalid configuration: {exc}") from exc

    log = logging.getLogger("skein")
    log.info(
        "human auth: %s",
        getattr(authenticator, "name", "none"),
    )
    if cfg.verifier_mode == "local":
        log.info(
            "control verification: local, %s repo target(s), timeout %ss (trusted repositories only)",
            len(cfg.verifier_repos),
            int(cfg.verifier_timeout_s),
        )
    connectors = ConnectorStore(conn)
    declared = connectors.declare(cfg.connectors)
    if declared:
        log.info("connector credentials declared in env: %s", ", ".join(declared))
    node_tokens = NodeTokenStore(conn)
    for node_id, token in cfg.node_tokens.items():
        if node_tokens.declare(node_id, token):
            log.info("node token declared in env for %s", node_id)

    forges = build_forges(cfg)
    pr_service = None
    if forges:
        pr_service = PullRequestService(
            forges,
            repos=cfg.github_repos,
            base=cfg.github_base,
            draft=cfg.github_pr_draft,
        )
    app = create_app(
        conn,
        cfg.blob_root,
        cfg.token,
        node_tokens=node_tokens,
        pr_service=pr_service,
        authenticator=authenticator,
        connectors=connectors,
        notifier=Notifier(
            conn,
            connectors.callback_target,
            public_url=cfg.public_url,
            reply_channel=(
                ForgeReplyChannel(github_client)
                if (github_client := (pr_service.github_client() if pr_service else None))
                is not None
                else None
            ),
            github_reply=cfg.github_reply,
        ),
        api_rate_limit=cfg.api_rate_limit,
        api_body_limit=cfg.api_body_limit,
        upload_body_limit=cfg.upload_body_limit,
        api_trace=cfg.api_trace,
        public_url=cfg.public_url,
        docs=cfg.api_docs,
        llm_base=cfg.llm_base,
        llm_key=cfg.llm_key,
        llm_max_tokens=cfg.llm_max_tokens,
        llm_extra_body=cfg.llm_extra_body,
        router_model=cfg.router_model,
        router_mode=cfg.router_mode,
        router_intake=cfg.router_intake,
        router_max_per_source_per_day=cfg.router_max_per_source_per_day,
        router_max_active=cfg.router_max_active,
        router_max_batch=cfg.router_max_batch,
        router_min_confidence=cfg.router_min_confidence,
        router_decision_stale=cfg.router_decision_stale,
        console_dir=cfg.console_dir or None,
        retain_workers=cfg.retain_workers,
        resume_context_items=cfg.resume_context_items,
        console_inbox_limit=cfg.console_inbox_limit,
        review_require_verification=cfg.review_require_verification,
        review_require_delivery=cfg.review_require_delivery,
        verifier=build_verifier(cfg),
        review_require_control_verification=cfg.review_require_control_verification,
        control_verification_stale_s=max(120.0, cfg.verifier_timeout_s * 2 + 60),
        github_webhook_secret=cfg.github_webhook_secret,
        github_bot_login=cfg.github_bot_login,
        github_trusted_associations=cfg.github_trusted_associations,
        github_webhook_rate_limit=cfg.github_webhook_rate_limit,
        github_repos=cfg.github_repos,
        agent=build_agent(cfg),
    )
    return app, cfg, conn


def serve() -> None:
    try:
        cfg = Config.from_env()
    except ValueError as exc:
        raise SystemExit(f"invalid configuration: {exc}") from exc
    logbuf.install(fmt=cfg.log_format)
    log = logging.getLogger("skein")
    app, cfg, _ = build(cfg)
    log.info("control plane started db=%s port=%s", cfg.db_path, cfg.port)
    if not cfg.token:
        log.warning("SKEIN_TOKEN is empty: the internal API and CLI cannot authenticate")
    if not cfg.auth_provider:
        log.warning(
            "SKEIN_AUTH_PROVIDER is empty: no human can sign in; configure an external"
            " authenticator to open the console"
        )
    if not app.state.node_tokens.list():
        log.warning("no node token exists: issue one with `skein node issue --node-id …`")
    if cfg.router_mode == "off":
        log.info("router is off; tickets must be dispatched by a person")
    elif not (cfg.llm_base and cfg.llm_key):
        log.info("router mode %s has no model gateway; chat will report state only", cfg.router_mode)
    uvicorn.run(app, host=cfg.host, port=cfg.port)


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else list(argv)
    if not args or args[0] == "serve":
        serve()
    elif args[0] in ("version", "--version", "-V"):
        print(f"skein {__version__}")
    elif args[0] in ("connector", "node"):
        raise SystemExit(cli.run(args))
    elif args[0] in ("-h", "--help", "help"):
        print(USAGE, end="")
    else:
        print(f"unknown command: {args[0]}\n\n{USAGE}", end="", file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    main()
