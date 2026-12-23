"""Local worktree WorkerDriver for the Super Agent core.

Runs a coding-agent command in an isolated git worktree, turns its output into either a
plan report (plan-first) or a reviewable submission, and runs the work item's verification
command. The core remains the only owner of state; this driver only executes and reports.
Each session's worktree is described by a small state file next to it, so a session that
is waiting for a decision survives a control-plane restart.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from skein.agent.models import ReportSnapshot, SessionSnapshot, WorkSnapshot

_PLAN_MARKER = "SKEIN_PLAN:"

# Hygiene, not isolation: a worker's agent and verification command start from these
# operating-system variables only, never from the control plane's own credentials. An
# operator forwards what the agent needs by name (``pass_through``) or sets it in ``env``.
# The home directory is not listed: every session gets its own, so the host user's
# agent-CLI settings (which may point at a different gateway) are never picked up.
_OS_ENV = (
    "PATH",
    "APPDATA",
    "LOCALAPPDATA",
    "TMPDIR",
    "TMP",
    "TEMP",
    "LANG",
    "LC_ALL",
    "LANGUAGE",
    "SYSTEMROOT",
    "SystemRoot",
    "COMSPEC",
    "ComSpec",
    "PATHEXT",
    "WINDIR",
    "SYSTEMDRIVE",
    "USERNAME",
    "USER",
    "SHELL",
    "TERM",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
)


@dataclass
class AgentRun:
    exit_code: int
    stdout: str
    stderr: str

    @property
    def text(self) -> str:
        return (self.stdout + ("\n" + self.stderr if self.stderr else "")).strip()


class LocalWorktreeWorkerDriver:
    def __init__(
        self,
        *,
        repo_path: str | Path,
        worktree_root: str | Path,
        agent_command: list[str],
        verify_command: str = "",
        env: dict[str, str] | None = None,
        pass_through: tuple[str, ...] = (),
        agent_timeout_s: float = 900.0,
        verify_timeout_s: float = 300.0,
    ) -> None:
        self.core: Any = None
        self.repo_path = Path(repo_path)
        self.worktree_root = Path(worktree_root)
        self.agent_command = list(agent_command)
        self.verify_command = verify_command
        self.env = dict(env or {})
        self.pass_through = tuple(pass_through)
        self.agent_timeout_s = agent_timeout_s
        self.verify_timeout_s = verify_timeout_s
        self._sessions: dict[str, dict[str, str]] = {}

    def bind(self, core: Any) -> None:
        self.core = core

    @property
    def _base_env(self) -> dict[str, str]:
        keys = {*_OS_ENV, *self.pass_through}
        env = {key: os.environ[key] for key in keys if key in os.environ}
        env.update(self.env)
        env.setdefault("GIT_AUTHOR_NAME", "Skein Worker")
        env.setdefault("GIT_AUTHOR_EMAIL", "skein-worker@localhost")
        env.setdefault("GIT_COMMITTER_NAME", env["GIT_AUTHOR_NAME"])
        env.setdefault("GIT_COMMITTER_EMAIL", env["GIT_AUTHOR_EMAIL"])
        return env

    def _worker_env(self, home: Path) -> dict[str, str]:
        """The agent's and verification's environment: the session's own home directory."""
        env = self._base_env
        if "HOME" not in self.env:
            env["HOME"] = str(home)
        if sys.platform == "win32" and "USERPROFILE" not in self.env:
            env["USERPROFILE"] = str(home)
        return env

    async def _git(self, cwd: Path, *args: str) -> str:
        proc = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self._base_env,
        )
        out, err = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {err.decode(errors='replace')[-500:]}")
        return out.decode(errors="replace").strip()

    async def _terminate(self, proc: asyncio.subprocess.Process) -> None:
        """Stop the agent and every process it started (a bare kill leaves those behind)."""
        if proc.returncode is None:
            try:
                if sys.platform == "win32":
                    killer = await asyncio.create_subprocess_exec(
                        "taskkill",
                        "/PID",
                        str(proc.pid),
                        "/T",
                        "/F",
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    await killer.wait()
                else:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except OSError:
                with contextlib.suppress(OSError):
                    proc.kill()
        await proc.wait()

    async def _run_agent(self, worktree: Path, prompt: str, home: Path) -> AgentRun:
        command = [part.replace("{prompt}", prompt) for part in self.agent_command]
        if not any("{prompt}" in part for part in self.agent_command):
            command.append(prompt)
        proc = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(worktree),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL,
            env=self._worker_env(home),
            start_new_session=True,
        )
        try:
            out, err = await asyncio.wait_for(
                proc.communicate(), timeout=self.agent_timeout_s
            )
        except asyncio.TimeoutError:
            await self._terminate(proc)
            raise RuntimeError(f"agent timed out after {self.agent_timeout_s}s") from None
        except asyncio.CancelledError:
            await self._terminate(proc)
            raise
        return AgentRun(
            exit_code=int(proc.returncode or 0),
            stdout=out.decode(errors="replace"),
            stderr=err.decode(errors="replace"),
        )

    async def _run_verify(self, worktree: Path, home: Path) -> dict[str, Any]:
        if not self.verify_command:
            return {"state": "skipped", "command": "", "exit_code": None, "log_tail": ""}
        proc = await asyncio.create_subprocess_shell(
            self.verify_command,
            cwd=str(worktree),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL,
            env=self._worker_env(home),
            start_new_session=True,
        )
        try:
            out, _ = await asyncio.wait_for(
                proc.communicate(), timeout=self.verify_timeout_s
            )
        except asyncio.TimeoutError:
            await self._terminate(proc)
            return {
                "state": "failed",
                "command": self.verify_command,
                "exit_code": None,
                "log_tail": f"verification timed out after {self.verify_timeout_s}s",
            }
        except asyncio.CancelledError:
            await self._terminate(proc)
            raise
        code = int(proc.returncode or 0)
        return {
            "state": "passed" if code == 0 else "failed",
            "command": self.verify_command,
            "exit_code": code,
            "log_tail": out.decode(errors="replace")[-4000:],
        }

    async def _prepare(self, session: SessionSnapshot, work: WorkSnapshot) -> Path:
        self.worktree_root.mkdir(parents=True, exist_ok=True)
        worktree = self.worktree_root / session.id
        home = self.worktree_root / f"{session.id}.home"
        for stale in (worktree, home):
            if stale.exists():
                shutil.rmtree(stale, ignore_errors=True)
        branch = f"agent/{work.code}-{session.id[-8:]}"
        await self._git(self.repo_path, "worktree", "add", "-b", branch, str(worktree), "HEAD")
        home.mkdir(parents=True, exist_ok=True)
        info = {
            "worktree": str(worktree),
            "home": str(home),
            "branch": branch,
            "base": await self._git(worktree, "rev-parse", "HEAD"),
        }
        self._sessions[session.id] = info
        self._state_path(session.id).write_text(json.dumps(info), encoding="utf-8")
        return worktree

    def _home(self, session_id: str, info: dict[str, str]) -> Path:
        home = Path(info.get("home") or self.worktree_root / f"{session_id}.home")
        home.mkdir(parents=True, exist_ok=True)
        return home

    def _state_path(self, session_id: str) -> Path:
        return self.worktree_root / f"{session_id}.json"

    def _info(self, session_id: str) -> dict[str, str]:
        info = self._sessions.get(session_id)
        if info is None:
            path = self._state_path(session_id)
            if not path.exists():
                raise RuntimeError("worker session worktree is unknown")
            info = json.loads(path.read_text(encoding="utf-8"))
            self._sessions[session_id] = info
        return info

    @staticmethod
    def _plan_from(text: str) -> tuple[str, dict[str, Any]]:
        marker = text.rfind(_PLAN_MARKER)
        if marker >= 0:
            raw = text[marker + len(_PLAN_MARKER) :].strip().lstrip("`")
            try:
                start = raw.find("{")
                if start >= 0:
                    plan, _ = json.JSONDecoder().raw_decode(raw[start:])
                    summary = str(plan.get("summary") or "Plan ready")[:500]
                    return summary, plan
            except ValueError:
                pass
        summary = " ".join(text.split())[:500] or "Plan ready"
        return summary, {"summary": text.strip()[-2000:]}

    @staticmethod
    def _work_brief(work: WorkSnapshot) -> str:
        brief = (
            f"Work item {work.code}: {work.title}\n"
            f"Summary: {work.summary}\n"
            f"Acceptance: {json.dumps(work.acceptance, ensure_ascii=False)}\n"
            f"Scope: {json.dumps(work.scope, ensure_ascii=False)}"
        )
        if work.session_memory:
            brief += "\nProject memory:\n" + "\n".join(
                f"- {item}" for item in work.session_memory
            )
        return brief

    async def _plan(self, session: SessionSnapshot, work: WorkSnapshot, *, note: str = "") -> None:
        info = self._info(session.id)
        worktree = Path(info["worktree"])
        home = self._home(session.id, info)
        feedback = f"\nManager/client feedback on the previous plan:\n{note}\n" if note else ""
        prompt = f"""PLAN_ONLY
{self._work_brief(work)}
{feedback}
Investigate the repository with read-only tools. Do not edit files, do not commit.
Produce a concrete implementation plan (analysis, steps, files, risks, verification).
End your final message with exactly one line:
SKEIN_PLAN: {{"summary":"short plan summary","analysis":"...","steps":["..."],"files":["..."],"risks":["..."],"verification":"..."}}
"""
        run = await self._run_agent(worktree, prompt, home)
        if run.exit_code != 0:
            raise RuntimeError(f"planning agent failed: {run.text[-500:]}")
        # Planning must not leave implementation changes behind.
        await self._git(worktree, "reset", "--hard", "HEAD")
        await self._git(worktree, "clean", "-fd")
        summary, plan = self._plan_from(run.text)
        await self.core.worker_report(
            session.id,
            kind="plan",
            summary=summary,
            proposal=plan,
        )

    async def _submit(self, session: SessionSnapshot, work: WorkSnapshot, prompt: str) -> None:
        info = self._info(session.id)
        worktree = Path(info["worktree"])
        home = self._home(session.id, info)
        run = await self._run_agent(worktree, prompt, home)
        if run.exit_code != 0:
            raise RuntimeError(f"implementation agent failed: {run.text[-500:]}")
        status = await self._git(worktree, "status", "--porcelain")
        if status:
            await self._git(worktree, "add", "-A")
            await self._git(
                worktree,
                "-c",
                "user.name=Skein Worker",
                "-c",
                "user.email=skein-worker@localhost",
                "commit",
                "--no-verify",
                "-q",
                "-m",
                f"{work.code}: implement approved work",
            )
        head = await self._git(worktree, "rev-parse", "HEAD")
        changed = await self._git(worktree, "diff", "--name-only", f"{info['base']}..{head}")
        verification = await self._run_verify(worktree, home)
        await self.core.worker_submit(
            session.id,
            branch=info["branch"],
            head_sha=head,
            base_sha=info.get("base", ""),
            changed_files=[line for line in changed.splitlines() if line.strip()],
            verification=verification,
            summary=run.text[-2000:],
        )

    async def start(self, session: SessionSnapshot, work: WorkSnapshot) -> None:
        await self._prepare(session, work)
        if work.plan_first:
            await self._plan(session, work)
            return
        await self._submit(
            session,
            work,
            f"""IMPLEMENT
{self._work_brief(work)}
Implement the work item in this worktree, run the verification command, commit all
changes, and stop. Do not push.
""",
        )

    async def resume(
        self,
        session: SessionSnapshot,
        work: WorkSnapshot,
        report: ReportSnapshot,
        decision: str,
        note: str,
    ) -> None:
        if decision == "request_changes":
            await self._plan(session, work, note=note)
            return
        if decision != "approve":
            return
        await self._submit(
            session,
            work,
            f"""IMPLEMENT
{self._work_brief(work)}
Approved plan:
{json.dumps(report.proposal, ensure_ascii=False)}
Manager/client note: {note or '-'}
Implement the approved plan in this worktree, run the verification command, commit all
changes, and stop. Do not push.
""",
        )

    async def verify(self, session: SessionSnapshot, work: WorkSnapshot) -> dict[str, Any]:
        """Re-run the verification command in the session's existing worktree."""
        info = self._info(session.id)
        worktree = Path(info["worktree"])
        if not worktree.is_dir():
            raise RuntimeError("worker session worktree is unavailable")
        return await self._run_verify(worktree, self._home(session.id, info))

    async def steer(
        self, session: SessionSnapshot, work: WorkSnapshot, text: str
    ) -> None:
        await self._submit(
            session,
            work,
            f"""IMPLEMENT
{self._work_brief(work)}
New instruction from the manager/client:
{text}
Implement it in this worktree, run the verification command, commit all changes, and stop.
Do not push.
""",
        )

    async def release(
        self, session: SessionSnapshot, work: WorkSnapshot, reason: str
    ) -> None:
        state = self._state_path(session.id)
        if self._sessions.pop(session.id, None) is None and not state.exists():
            return
        state.unlink(missing_ok=True)
        worktree = self.worktree_root / session.id
        try:
            await self._git(self.repo_path, "worktree", "remove", "--force", str(worktree))
        except RuntimeError:
            shutil.rmtree(worktree, ignore_errors=True)
        shutil.rmtree(self.worktree_root / f"{session.id}.home", ignore_errors=True)
        try:
            await self._git(self.repo_path, "worktree", "prune")
        except RuntimeError:
            pass


__all__ = ["AgentRun", "LocalWorktreeWorkerDriver"]
