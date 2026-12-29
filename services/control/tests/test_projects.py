"""Per-project execution profiles: validation and isolation of project configuration."""

import pytest
from helpers import header_config

from skein.projects import project_profile


def _spec(repo):
    return {
        "agent": {
            "repo": str(repo),
            "worker": "local",
            "command": ["worker", "{prompt}"],
            "verify": "test",
            "acceptance": "repair",
            "delivery": ["deliver"],
        },
    }


def test_project_profile_builds_isolated_config(tmp_path):
    host = header_config(SKEIN_DB=str(tmp_path / "default.db"))
    (tmp_path / "one").mkdir()
    project = project_profile(host, "p-aaaa", "One", _spec(tmp_path / "one"))
    assert project.title == "One"
    assert project.config.db_path == str(tmp_path / "projects" / "p-aaaa" / "control.db")
    assert project.config.agent_worktrees == str(tmp_path / "projects" / "p-aaaa" / "workers")
    assert project.config.agent_verify == "test"
    assert project.config.agent_delivery == ["deliver"]


@pytest.mark.parametrize("invalid", ["key", "property", "agent", "unverified", "relative", "handler"])
def test_project_profile_rejects_invalid_spec(tmp_path, invalid):
    host = header_config(SKEIN_DB=str(tmp_path / "default.db"))
    key = "p-aaaa"
    spec = _spec(tmp_path / "one")
    if invalid == "key":
        key = "Bad Key!"
    if invalid == "property":
        spec["extra"] = True
    if invalid == "agent":
        spec["agent"]["unknown"] = 1
    if invalid == "unverified":
        spec["agent"]["verify"] = ""
    if invalid == "relative":
        spec["agent"]["repo"] = "relative/repo"
    if invalid == "handler":
        spec["preview_handler"] = "sys:version"
    with pytest.raises(ValueError):
        project_profile(host, key, "One", spec)
