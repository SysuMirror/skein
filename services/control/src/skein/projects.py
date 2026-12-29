"""Per-project execution configuration built from operator-owned agent profiles.

Every runnable project is a Project Hub repository with an enabled execution connection.
The profile supplies the worker driver, verification, acceptance and delivery commands;
the control plane gives each project its own database, worktrees and mounted router.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from skein.config import Config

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


def project_profile(host: Config, key: str, title: str, spec: dict) -> Project:
    """Build one project's isolated Config from an operator execution profile."""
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
    table_prefix = f"p_{hashlib.sha1(key.encode()).hexdigest()[:12]}_" if host.mysql_host else ""
    config = replace(
        host, db_path=str(location / "control.db"),
        db_table_prefix=table_prefix,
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


__all__ = ["Project", "_unique", "project_profile"]
