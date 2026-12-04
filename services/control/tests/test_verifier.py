import subprocess
import sys
import time
from pathlib import Path

import pytest

from skein.verifier import LocalVerifier


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def python_command(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


@pytest.fixture()
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init")
    (path / "check.txt").write_text("ok\n", encoding="utf-8")
    git(path, "add", "check.txt")
    git(
        path,
        "-c",
        "user.name=Skein Test",
        "-c",
        "user.email=skein@example.invalid",
        "commit",
        "-m",
        "initial",
    )
    head = git(path, "rev-parse", "HEAD").stdout.strip()
    return path, head


def test_local_verifier_passes_and_cleans_up(repo):
    path, head = repo
    verifier = LocalVerifier({"app": str(path)}, "echo verified")
    result = verifier.verify(repo_target="app", head_sha=head)
    assert result.state == "passed"
    assert result.exit_code == 0
    assert "verified" in result.log_tail
    assert result.head_sha == head
    assert result.started_at is not None
    assert result.finished_at is not None
    assert head in git(path, "worktree", "list", "--porcelain").stdout
    assert git(path, "worktree", "list", "--porcelain").stdout.count("worktree ") == 1


def test_local_verifier_reports_a_failed_check(repo):
    path, head = repo
    verifier = LocalVerifier({"app": str(path)}, python_command("import sys; sys.exit(7)"))
    result = verifier.verify(repo_target="app", head_sha=head)
    assert result.state == "failed"
    assert result.exit_code == 7


def test_local_verifier_reports_unknown_heads_and_targets(repo):
    path, head = repo
    verifier = LocalVerifier({"app": str(path)}, "echo verified")
    unknown = verifier.verify(repo_target="app", head_sha="deadbeef")
    assert (unknown.state, unknown.reason) == ("error", "head_not_found")
    invalid = verifier.verify(repo_target="app", head_sha="--help")
    assert (invalid.state, invalid.reason) == ("error", "head_sha_invalid")
    missing_target = verifier.verify(repo_target="other", head_sha=head)
    assert (missing_target.state, missing_target.reason) == (
        "error",
        "repo_not_configured",
    )
    missing_repo = LocalVerifier({"app": str(path / "absent")}, "echo verified")
    assert missing_repo.verify(repo_target="app", head_sha=head).reason == "repo_not_found"


def test_local_verifier_times_out_and_kills_the_process_tree(repo):
    path, head = repo
    verifier = LocalVerifier(
        {"app": str(path)},
        python_command("import time; time.sleep(30)"),
        timeout_s=0.5,
    )
    started = time.monotonic()
    result = verifier.verify(repo_target="app", head_sha=head)
    assert result.state == "error"
    assert result.reason == "timeout"
    assert time.monotonic() - started < 20


def test_local_verifier_does_not_inherit_control_credentials(repo, monkeypatch):
    path, head = repo
    monkeypatch.setenv("SKEIN_TOKEN", "must-not-leak")
    verifier = LocalVerifier(
        {"app": str(path)},
        python_command("import os; print(os.environ.get('SKEIN_TOKEN', 'missing'))"),
    )
    result = verifier.verify(repo_target="app", head_sha=head)
    assert result.state == "passed"
    assert "missing" in result.log_tail
    assert "must-not-leak" not in result.log_tail
