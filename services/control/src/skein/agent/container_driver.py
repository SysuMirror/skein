"""Container WorkerDriver for the Super Agent core.

Same WorkerDriver protocol as ``LocalWorktreeWorkerDriver``: a git worktree is prepared on
the host and bind-mounted into an ephemeral container at ``workdir``; the agent command and
the verification command run inside that container with the chosen network mode (default
``none``). The control-plane credentials are never passed in: only the configured
pass-through variables are forwarded into the container environment.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from skein.agent.local_driver import AgentRun, LocalWorktreeWorkerDriver


class ContainerWorkerDriver(LocalWorktreeWorkerDriver):
    def __init__(
        self,
        *,
        image: str,
        repo_path: str | Path,
        worktree_root: str | Path,
        agent_command: list[str],
        verify_command: str = "",
        verify_rules: dict[str, dict] | None = None,
        stall_timeout_s: float = 0.0,
        env: dict[str, str] | None = None,
        pass_through: tuple[str, ...] = (),
        model_env: dict[str, str] | None = None,
        agent_timeout_s: float = 900.0,
        verify_timeout_s: float = 300.0,
        runtime: str | Sequence[str] = "docker",
        network: str = "none",
        workdir: str = "/workspace",
        container_options: Sequence[str] = (),
    ) -> None:
        if not str(image or "").strip():
            raise ValueError("container image is required")
        super().__init__(
            repo_path=repo_path,
            worktree_root=worktree_root,
            agent_command=agent_command,
            verify_command=verify_command,
            verify_rules=verify_rules,
            stall_timeout_s=stall_timeout_s,
            env=env,
            pass_through=pass_through,
            model_env=model_env,
            agent_timeout_s=agent_timeout_s,
            verify_timeout_s=verify_timeout_s,
        )
        self.image = str(image).strip()
        self.runtime = [runtime] if isinstance(runtime, str) else list(runtime)
        if not self.runtime:
            raise ValueError("container runtime is required")
        self.network = str(network or "none").strip() or "none"
        self.workdir = str(workdir or "/workspace").strip() or "/workspace"
        if not self.workdir.startswith("/"):
            raise ValueError("container workdir must be an absolute path")
        self.container_options = [str(item) for item in container_options]

    def _container_env(self) -> dict[str, str]:
        env: dict[str, str] = {k: v for k, v in self.model_env.items() if k != "HOME"}
        for key in self.pass_through:
            if key in os.environ and key != "HOME":
                env[key] = os.environ[key]
        env.update({k: v for k, v in self.env.items() if k != "HOME"})
        env.setdefault("HOME", "/home/worker")
        env.setdefault("GIT_AUTHOR_NAME", "Skein Worker")
        env.setdefault("GIT_AUTHOR_EMAIL", "skein-worker@localhost")
        env.setdefault("GIT_COMMITTER_NAME", env["GIT_AUTHOR_NAME"])
        env.setdefault("GIT_COMMITTER_EMAIL", env["GIT_AUTHOR_EMAIL"])
        return env

    def _container_name(self, session_id: str) -> str:
        raw = "".join(ch for ch in session_id.lower() if ch.isalnum() or ch == "-")
        return f"skein-{raw[-12:] or 'worker'}-{uuid.uuid4().hex[:8]}"

    def _run_args(self, worktree: Path, home: Path, name: str) -> list[str]:
        args = [
            "run",
            "--rm",
            "-i",
            "--name",
            name,
            "--network",
            self.network,
            "-v",
            f"{worktree}:{self.workdir}",
            "-v",
            f"{home}:/home/worker",
            "-w",
            self.workdir,
        ]
        args.extend(self.container_options)
        for key, value in self._container_env().items():
            args.extend(["-e", f"{key}={value}"])
        return args

    async def _kill(self, proc: asyncio.subprocess.Process, name: str) -> None:
        await self._terminate(proc)
        with contextlib.suppress(Exception):
            remover = await asyncio.create_subprocess_exec(
                *self.runtime,
                "rm",
                "-f",
                name,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(remover.wait(), timeout=15)

    async def _exec_container(
        self, worktree: Path, home: Path, session_id: str, command: list[str], timeout: float
    ) -> AgentRun:
        name = self._container_name(session_id)
        args = self._run_args(worktree, home, name) + command
        proc = await asyncio.create_subprocess_exec(
            *self.runtime,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            await self._kill(proc, name)
            raise RuntimeError(f"container command timed out after {timeout}s") from None
        except asyncio.CancelledError:
            await self._kill(proc, name)
            raise
        return AgentRun(
            exit_code=int(proc.returncode or 0),
            stdout=out.decode(errors="replace"),
            stderr=err.decode(errors="replace"),
        )

    async def run_cases(self, session_id: str, argv: list[str], inputs: bytes) -> str:
        path = Path(self._info(session_id)["worktree"])
        mount = ["-v", f"{path}:{self.workdir}:ro", "-w", self.workdir]
        return await self._case_container(session_id, argv, inputs, mount)

    async def run_reference(self, session_id: str, argv: list[str], inputs: bytes) -> str:
        return await self._case_container(session_id, argv, inputs, [])

    async def _case_container(self, session_id, argv, inputs, mount):
        name = self._container_name(session_id)
        proc = await asyncio.create_subprocess_exec(
            *self.runtime, "run", "--rm", "-i", "--name", name, "--network", "none", *mount,
            "--entrypoint", argv[0], self.image, *argv[1:],
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(inputs), timeout=self.verify_timeout_s)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            await self._kill(proc, name)
            raise
        if proc.returncode or len(out) > 65536:
            raise RuntimeError("case adapter failed")
        return out.decode("utf-8")

    async def _run_agent(self, worktree: Path, prompt: str, home: Path) -> AgentRun:
        command = [part.replace("{prompt}", prompt) for part in self.agent_command]
        if not any("{prompt}" in part for part in self.agent_command):
            command.append(prompt)
        session_id = worktree.name
        return await self._exec_container(
            worktree, home, session_id, [self.image, *command], self.agent_timeout_s
        )

    async def _verify_command(self, worktree: Path, home: Path, command: str) -> dict[str, Any]:
        session_id = worktree.name
        try:
            run = await self._exec_container(
                worktree,
                home,
                session_id,
                ["--entrypoint", "/bin/sh", self.image, "-lc", command],
                self.verify_timeout_s,
            )
        except RuntimeError as exc:
            return {
                "state": "failed",
                "command": command,
                "exit_code": None,
                "log_tail": str(exc)[-4000:],
            }
        code = int(run.exit_code)
        return {
            "state": "passed" if code == 0 else "failed",
            "command": command,
            "exit_code": code,
            "log_tail": run.text[-4000:],
        }

__all__ = ["ContainerWorkerDriver"]
