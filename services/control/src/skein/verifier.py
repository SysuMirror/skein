"""Independent verification of a candidate head by the control plane.

A node reports what it observed. This module lets the control plane observe the same
commit itself, from a checkout it creates and destroys, and compare the two receipts. The
node's report remains evidence; it is no longer the only evidence.

The local backend is an honesty check, not a sandbox: it runs a configured check in a
disposable git worktree with a scrubbed environment, on the control host. Run it only for
repositories whose candidate code is trusted. A container or microVM backend can implement
the same ``Verifier`` protocol without changing the review gate.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

log = logging.getLogger("skein.verifier")

TAIL_CHARS = 4000
_SHA = re.compile(r"[0-9a-fA-F]{4,64}")


@dataclass(frozen=True)
class VerificationResult:
    state: str
    command: str = ""
    exit_code: int | None = None
    log_tail: str = ""
    head_sha: str = ""
    reason: str = ""
    started_at: float | None = None
    finished_at: float | None = None


class Verifier(Protocol):
    """What the review gate needs: an observation independent of the node."""

    name: str

    def verify(
        self, *, repo_target: str, head_sha: str, command: str = ""
    ) -> VerificationResult:
        """Check ``head_sha`` in ``repo_target`` and return the observed result.

        ``command`` is a per-ticket override; empty means the verifier's own configured
        command.
        """


def _tail(text: str) -> str:
    return text[-TAIL_CHARS:] if len(text) > TAIL_CHARS else text


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _clean_env(home: str, tmp: str) -> dict[str, str]:
    """A verification environment without the control plane's credentials.

    This is hygiene, not isolation: the child can still read files the control process can
    read. Do not run untrusted candidate code through this backend.
    """
    kept = (
        "PATH",
        "LANG",
        "LC_ALL",
        "LANGUAGE",
        "SYSTEMROOT",
        "SystemRoot",
        "COMSPEC",
        "ComSpec",
        "PATHEXT",
        "WINDIR",
    )
    env = {key: os.environ[key] for key in kept if key in os.environ}
    env.update(
        {
            "HOME": home,
            "USERPROFILE": home,
            "TMPDIR": tmp,
            "TMP": tmp,
            "TEMP": tmp,
            "PYTHONIOENCODING": "utf-8",
        }
    )
    return env


class LocalVerifier:
    """Run one configured check in a disposable git worktree of a control-side clone.

    ``repos`` maps a dispatch's ``repo_target`` (what the node calls the repository) to a
    clone the control host can read. The clone must already contain ``head_sha``; set
    ``fetch`` when it should update its remotes first.
    """

    name = "local"

    def __init__(
        self,
        repos: dict[str, str],
        command: str,
        *,
        timeout_s: float = 300.0,
        fetch: bool = False,
    ) -> None:
        self._repos = {str(key): str(value) for key, value in repos.items()}
        self._command = command.strip()
        self._timeout_s = max(1.0, float(timeout_s))
        self._fetch = bool(fetch)

    def verify(
        self, *, repo_target: str, head_sha: str, command: str = ""
    ) -> VerificationResult:
        started = time.time()
        command = command.strip() or self._command
        if not command:
            return self._error(started, "command_not_configured", head_sha=head_sha)
        if not head_sha:
            return self._error(started, "head_sha_missing", command=command)
        if not _SHA.fullmatch(head_sha):
            # A node controls this value; never let it look like a git option or a ref.
            return self._error(started, "head_sha_invalid", command=command)
        repo = self._repos.get(repo_target, "")
        if not repo:
            return self._error(
                started, "repo_not_configured", command=command, head_sha=head_sha
            )
        root = tempfile.mkdtemp(prefix="skein-verify-")
        checkout = Path(root) / "checkout"
        try:
            probe = self._git(repo, "rev-parse", "--git-dir", timeout=30)
            if probe.returncode != 0:
                return self._error(
                    started,
                    "repo_not_found",
                    command=command,
                    head_sha=head_sha,
                    detail=probe.stderr,
                )
            if self._fetch:
                fetched = self._git(repo, "fetch", "--quiet", "--all", timeout=120)
                if fetched.returncode != 0:
                    return self._error(
                        started,
                        "fetch_failed",
                        command=command,
                        head_sha=head_sha,
                        detail=fetched.stderr,
                    )
            resolved = self._git(
                repo, "rev-parse", "--verify", f"{head_sha}^{{commit}}", timeout=30
            )
            if resolved.returncode != 0:
                return self._error(
                    started,
                    "head_not_found",
                    command=command,
                    head_sha=head_sha,
                    detail=resolved.stderr,
                )
            added = self._git(
                repo,
                "worktree",
                "add",
                "--detach",
                str(checkout),
                head_sha,
                timeout=120,
            )
            if added.returncode != 0:
                return self._error(
                    started,
                    "worktree_failed",
                    command=command,
                    head_sha=head_sha,
                    detail=added.stderr,
                )
            env = _clean_env(str(Path(root) / "home"), root)
            Path(root, "home").mkdir(exist_ok=True)
            state, exit_code, output, reason = self._run(command, checkout, env)
            return VerificationResult(
                state=state,
                command=command,
                exit_code=exit_code,
                log_tail=_tail(output),
                head_sha=head_sha,
                reason=reason,
                started_at=started,
                finished_at=time.time(),
            )
        except subprocess.TimeoutExpired as exc:
            detail = _text(exc.stdout) + _text(exc.stderr)
            return self._error(
                started,
                "git_timeout",
                command=command,
                head_sha=head_sha,
                detail=detail or "git timed out",
            )
        except OSError as exc:
            return self._error(
                started,
                "spawn_failed",
                command=command,
                head_sha=head_sha,
                detail=str(exc),
            )
        finally:
            self._remove(repo, checkout, root)

    @staticmethod
    def _git(repo: str, *args: str, timeout: float) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", repo, *args],
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )

    def _run(
        self, command: str, cwd: Path, env: dict[str, str]
    ) -> tuple[str, int | None, str, str]:
        options: dict = {}
        if os.name != "nt":
            options["start_new_session"] = True
        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=str(cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            **options,
        )
        try:
            output, _ = proc.communicate(timeout=self._timeout_s)
        except subprocess.TimeoutExpired:
            self._kill(proc)
            try:
                output, _ = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                output = ""
            return "error", None, output or "", "timeout"
        if proc.returncode == 0:
            return "passed", 0, output or "", ""
        return "failed", proc.returncode, output or "", ""

    @staticmethod
    def _kill(proc: subprocess.Popen) -> None:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
            )
            return
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()

    @staticmethod
    def _remove(repo: str, checkout: Path, root: str) -> None:
        try:
            subprocess.run(
                ["git", "-C", repo, "worktree", "remove", "--force", str(checkout)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
        shutil.rmtree(root, ignore_errors=True)

    @staticmethod
    def _error(
        started: float,
        reason: str,
        *,
        command: str = "",
        head_sha: str = "",
        detail: str = "",
    ) -> VerificationResult:
        log.info("local verification %s: %s %s", head_sha, reason, detail[-300:])
        return VerificationResult(
            state="error",
            command=command,
            head_sha=head_sha,
            reason=reason,
            log_tail=_tail(detail or reason),
            started_at=started,
            finished_at=time.time(),
        )
