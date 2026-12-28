"""Operator-managed project catalog. One execution plane and database per project."""

from __future__ import annotations

import hashlib
import importlib
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from skein.config import Config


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


def load_projects(host: Config) -> tuple[str, dict[str, Project]]:
    if not host.projects_file:
        return "", {}
    try:
        data = json.loads(Path(host.projects_file).read_text(encoding="utf-8"), object_pairs_hook=_unique)
    except (OSError, ValueError):
        raise ValueError("cannot read SKEIN_PROJECTS_FILE") from None
    if not isinstance(data, dict) or set(data) != {"default", "projects"}:
        raise ValueError("expected default and projects in SKEIN_PROJECTS_FILE")
    entries, default = data["projects"], data["default"]
    if not isinstance(entries, dict) or not isinstance(default, str) or default not in entries:
        raise ValueError("unknown default project")
    return default, parse_profiles(host, entries)


def parse_profiles(host: Config, entries: dict) -> dict[str, Project]:
    projects = {}
    repos: set[Path] = set()
    for key, spec in entries.items():
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", key) or not isinstance(spec, dict):
            raise ValueError("invalid project")
        if set(spec) - {"title", "agent", "preview_handler"}:
            raise ValueError(f"unknown project property for {key}")
        title = spec.get("title")
        settings = spec.get("agent")
        if not isinstance(title, str) or not title.strip() or not isinstance(settings, dict):
            raise ValueError(f"expected title and agent for {key}")
        allowed = {
            "worker", "repo", "command", "verify", "verify_rules", "timeout", "verify_timeout",
            "max_concurrent", "stall_timeout", "acceptance", "reviewer_model", "case_runners",
            "delivery", "container_image", "container_runtime", "container_workdir",
            "container_network", "container_options", "env",
        }
        if set(settings) - allowed:
            raise ValueError(f"unknown agent property for {key}")
        env = {
            "SKEIN_AGENT_" + name.upper(): value if isinstance(value, str) else json.dumps(value)
            for name, value in settings.items()
        }
        parsed = Config.from_env(env)
        if not parsed.agent_delivery or not (parsed.agent_verify or parsed.agent_verify_rules):
            raise ValueError(f"{key} requires delivery and executable verification")
        repo = Path(parsed.agent_repo)
        if not repo.is_absolute() or repo.resolve() in repos:
            raise ValueError(f"{key} requires a distinct absolute checkout")
        repos.add(repo.resolve())
        location = Path(host.db_path).parent / "projects" / key
        table_prefix = f"p_{hashlib.sha1(key.encode()).hexdigest()[:12]}_" if host.mysql_host else ""
        config = replace(
            host, projects_file="", db_path=str(location / "control.db"),
            db_table_prefix=table_prefix,
            agent_worktrees=str(location / "workers"),
            **{k: v for k, v in vars(parsed).items() if k.startswith("agent_") and k not in (
                "agent_model", "agent_worktrees",
            )},
        )
        handler = None
        if "preview_handler" in spec:
            try:
                module, attr = spec["preview_handler"].split(":")
                handler = getattr(importlib.import_module(module), attr)
            except (AttributeError, ImportError, TypeError, ValueError):
                raise ValueError(f"cannot load preview handler for {key}") from None
            if not callable(handler):
                raise ValueError(f"invalid preview handler for {key}")
        projects[key] = Project(title.strip(), config, handler)
    return projects
