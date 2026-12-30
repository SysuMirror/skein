"""Execution configuration for one Project Hub repository target.

Every runnable project is a Project Hub repository with an enabled execution connection.
The profile supplies the worker driver, verification, acceptance and delivery commands;
the single global Super Agent shares its conversation, Router and database across targets
and registers one runtime per project.
"""

from __future__ import annotations

import importlib
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from skein import architecture
from skein.agent.container_driver import ContainerWorkerDriver
from skein.agent.local_driver import LocalWorktreeWorkerDriver
from skein.agent.remote_daemon_driver import RemoteDaemonWorkerDriver
from skein.agent.worker import WorkerDriver
from skein.config import Config
from skein.llm import profile_from_config, worker_model_env

AGENT_FIELDS = {
    "worker", "repo", "command", "verify", "verify_rules", "timeout", "verify_timeout",
    "max_concurrent", "stall_timeout", "acceptance", "reviewer_model", "case_runners",
    "delivery", "container_image", "container_runtime", "container_workdir",
    "container_network", "container_options", "env",
}


@dataclass(frozen=True)
class Project:
    title: str
    config: Config
    handler: Any = None


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate project setting")
    return obj


def build_driver(cfg: Config) -> WorkerDriver | None:
    """Worker driver for one configuration; shared model env, per-project checkout."""
    model_profile = profile_from_config(cfg)
    worker_env = worker_model_env(model_profile)
    db_path = Path(cfg.db_path)
    worktree_root = (
        Path(cfg.agent_worktrees) if cfg.agent_worktrees else db_path.parent / "worktrees"
    )
    if cfg.agent_worker == "local":
        return LocalWorktreeWorkerDriver(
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
    if cfg.agent_worker == "container":
        return ContainerWorkerDriver(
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
    if cfg.agent_worker == "daemon":
        return RemoteDaemonWorkerDriver(
            base_url=cfg.agent_daemon_url,
            token=cfg.agent_daemon_token,
            timeout_s=cfg.agent_daemon_timeout_s,
        )
    return None


def project_profile(host: Config, key: str, title: str, spec: dict) -> Project:
    """Build one project's execution settings from an operator execution profile."""
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", key) or not isinstance(spec, dict):
        raise ValueError("invalid project")
    if set(spec) - {"agent", "preview_handler"}:
        raise ValueError(f"unknown project property for {key}")
    clean_title = str(title or "").strip()
    settings = spec.get("agent")
    if not clean_title or not isinstance(settings, dict):
        raise ValueError(f"expected title and agent for {key}")
    if set(settings) - AGENT_FIELDS:
        raise ValueError(f"unknown agent property for {key}")
    env = {
        "SKEIN_AGENT_" + name.upper(): value if isinstance(value, str) else json.dumps(value)
        for name, value in settings.items()
    }
    parsed = Config.from_env(env)
    if not parsed.agent_delivery or not (parsed.agent_verify or parsed.agent_verify_rules):
        raise ValueError(f"{key} requires delivery and executable verification")
    repo = Path(parsed.agent_repo)
    if not repo.is_absolute():
        raise ValueError(f"{key} requires an absolute checkout")
    location = Path(host.db_path).parent / "projects" / key
    config = replace(
        host,
        agent_worktrees=str(location / "workers"),
        **{k: v for k, v in vars(parsed).items() if k.startswith("agent_") and k not in (
            "agent_model", "agent_worktrees",
        )},
    )
    handler = None
    if "preview_handler" in spec:
        try:
            module, attr = str(spec["preview_handler"]).split(":")
            handler = getattr(importlib.import_module(module), attr)
        except (AttributeError, ImportError, TypeError, ValueError):
            raise ValueError(f"cannot load preview handler for {key}") from None
        if not callable(handler):
            raise ValueError(f"invalid preview handler for {key}")
    return Project(clean_title, config, handler)


def register_project_runtime(agent: Any, hub: Any, item: dict, profile: Project) -> Any:
    """Register one Hub project's execution runtime on the single global Super Agent."""
    key = str(item["id"])
    title = str(item.get("title") or profile.title)
    repository = str(item.get("repository") or "")
    checkout = str(profile.config.agent_repo or "")
    provider = architecture.make_provider(
        repo=checkout,
        resolver=(lambda key=key: hub.architecture_context(key)) if hub is not None else None,
    )
    note_provider = (lambda key=key: hub.worker_logs_note(key)) if hub is not None else None
    sync_provider = None
    if hub is not None:
        async def _sync(trigger: str = "dispatch", key: str = key) -> dict[str, Any]:
            return await hub.sync_branch(key, actor="system", trigger=trigger)

        sync_provider = _sync
    return agent.register_project(
        key,
        title,
        repository=repository,
        checkout=checkout,
        workspace={"project": title, "repository": repository, "path": checkout},
        driver=build_driver(profile.config),
        delivery_command=profile.config.agent_delivery,
        preview_handler=profile.handler,
        acceptance_mode=profile.config.agent_acceptance,
        case_runners=profile.config.agent_case_runners,
        max_concurrent=profile.config.agent_max_concurrent,
        architecture_provider=provider,
        worker_note_provider=note_provider,
        sync_provider=sync_provider,
    )


__all__ = [
    "Project",
    "_unique",
    "build_driver",
    "project_profile",
    "register_project_runtime",
]
