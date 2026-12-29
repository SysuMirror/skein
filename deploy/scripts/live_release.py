"""Single-host deployment helpers for a persistent gateway and one control process.

Keep this module and the gateway outside the checkout replaced by the webhook.
The gateway holds request_gate for the complete upstream exchange. The publisher
prepares a separate release, drains requests once, and releases the gate only
after the candidate or the restored previous version passes readiness.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def request_gate(root: Path, *, exclusive: bool = False, timeout: float = 45) -> Iterator[None]:
    """Wait *before* forwarding a request, never retry a submitted write."""
    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    deadline = time.monotonic() + timeout
    with (root / ".traffic.lock").open("a+b") as gate:
        while True:
            try:
                fcntl.flock(gate, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("release gate busy") from None
                time.sleep(0.05)
        yield


def stage(checkout: Path, root: Path, revision: str) -> Path:
    """Snapshot already built inputs. A checkout update cannot alter a running process."""
    if not revision.isalnum():
        raise ValueError("invalid revision")
    destination = root / revision
    if not destination.exists():
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            candidate = Path(tmp) / "candidate"
            for folder in ("services/control/src", "services/console/dist"):
                shutil.copytree(
                    checkout / folder, candidate / folder,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
                )
            for entry in ("services/control/src/skein/__main__.py", "services/console/dist/index.html"):
                if not (candidate / entry).stat().st_size:
                    raise ValueError(f"empty release file: {entry}")
            candidate.rename(destination)
    return destination


def _check_drain(metrics: Callable[[], str], *, legacy: bool) -> None:
    """Only busy results are retryable. An unreadable probe needs operator attention."""
    required = {"skein_events_pending", "skein_works_queued"}
    inflight = {"skein_events_processing", "skein_operations_active"}
    tracked = required | inflight | {'skein_sessions{status="active"}', 'skein_works{status="active"}'}
    counts = {}
    try:
        for line in metrics().splitlines():
            parts = line.split()
            if not parts or parts[0] not in tracked:
                continue
            key, value = parts
            if key in counts or not value.isdecimal():
                raise ValueError("invalid gauge")
            counts[key] = int(value)
    except (OSError, ValueError) as exc:
        raise ConnectionError("cannot read control activity") from exc
    if not legacy or inflight.intersection(counts):
        required.update(inflight)
    if required.difference(counts):
        raise ConnectionError("missing control activity gauges")
    if any(counts.values()):
        raise BlockingIOError("the control plane is still running work")


def _point(link: Path, target: Path) -> None:
    if link.is_symlink() and link.resolve() == target:
        return
    with tempfile.TemporaryDirectory(dir=link.parent) as tmp:
        pointer = Path(tmp) / "link"
        pointer.symlink_to(target)
        os.replace(pointer, link)


def _verify_snapshot(root: Path, path: Path) -> Path:
    target = path.resolve(strict=True)
    if target.parent != root or not target.is_dir() or not target.name.isalnum():
        raise ValueError("release must be a staged directory")
    return target


@contextmanager
def prepared_restart(root: Path, target: Path, restart: Callable[[], None]) -> Iterator[Callable[[], None]]:
    """Warm the imports outside the traffic gate. A disconnected publisher cancels preparation."""
    root = root.resolve(strict=True)
    target = _verify_snapshot(root, target)
    path = root / ".prepare.sock"
    if not path.exists() or (root / "current").resolve() == target:
        yield restart  # first installation, rollback or an already active release
        return
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(45)
        channel.connect(str(path))
        channel.sendall(target.name.encode("ascii") + b"\n")
        if channel.recv(1) != b"R":
            raise ConnectionError("candidate did not finish preparing")
        used = False

        def switch() -> None:
            nonlocal used
            if used or (root / "current").resolve() != target:
                channel.close()
                restart()
                return
            used = True
            channel.sendall(b"G")
            if channel.recv(1) != b"G":
                raise ConnectionError("control handover failed")

        yield switch


def serve_control(root: Path, launch: Callable[[Path, int], subprocess.Popen]) -> None:
    """Supervise a single server. A staged child cannot serve or recover work until granted ownership.

    launch receives a private socket fd. After importing code the child sends R,
    waits for G, then starts its normal, exclusive control lifecycle. The existing
    supervisor must stop the entire process group if its launcher is terminated.
    """
    root = root.resolve(strict=True)
    current = root / "current"
    path = root / ".prepare.sock"

    def stop(proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

    def handover(channel: socket.socket | None, old: subprocess.Popen | None) -> subprocess.Popen:
        if channel is None:
            target = _verify_snapshot(root, current)
        else:
            channel.settimeout(65)
            with channel.makefile("rb") as request:
                name = request.readline(100).decode("ascii").strip()
            if not name.isalnum():
                raise ValueError("invalid release")
            target = _verify_snapshot(root, root / name)
        control, child = socket.socketpair()
        with control, child:
            control.settimeout(40)
            proc = launch(target, child.fileno())
            child.close()
            try:
                if control.recv(1) != b"R":
                    raise ConnectionError("candidate import failed")
                if channel is not None:
                    channel.sendall(b"R")
                    if channel.recv(1) != b"G" or current.resolve() != target:
                        raise ConnectionAbortedError("candidate withdrawn")
                if proc.poll() is not None:
                    raise ConnectionError("candidate exited before handover")
                if old is not None:
                    stop(old)
                control.sendall(b"G")
                with tempfile.TemporaryDirectory(dir=root) as tmp:
                    pid = Path(tmp) / "pid"
                    pid.write_text(str(proc.pid))
                    os.replace(pid, root / ".server.pid")
                if channel is not None:
                    channel.sendall(b"G")
                return proc
            except BaseException:
                stop(proc)
                raise

    with socket.socket(socket.AF_UNIX) as listener:
        path.unlink(missing_ok=True)
        active = handover(None, None)
        try:
            listener.bind(str(path))
            path.chmod(0o600)
            listener.listen(1)
            listener.settimeout(0.25)
            while active.poll() is None:
                try:
                    channel, _ = listener.accept()
                except socket.timeout:
                    continue
                with channel:
                    try:
                        active = handover(channel, active)
                    except (OSError, ValueError) as exc:
                        if active.poll() is not None:
                            raise
                        if not isinstance(exc, ConnectionAbortedError):
                            print(f"preparation failed: {type(exc).__name__}", flush=True)
        finally:
            path.unlink(missing_ok=True)
            stop(active)
    raise RuntimeError("control server exited")


def activate(
    root: Path, candidate: Path, *, restart: Callable[[], None],
    running: Callable[[], Path | None], ready: Callable[[], bool],
    metrics: Callable[[], str], legacy: Path | None = None, timeout: float = 15,
) -> bool:
    """Switch a supervised singleton. The caller serializes publishers.

    running() must identify the actual server's snapshot independently of current.
    None means a confirmed stopped process. Probe failures must raise instead.
    Only a named pre-upgrade release can omit the two in-flight gauges.
    """
    root = root.resolve(strict=True)
    current, good = root / "current", root / "last-good"

    def snapshot(path: Path) -> Path:
        return _verify_snapshot(root, path)

    def switch(target: Path, start: Callable[[], None] = restart) -> None:
        _point(current, target)
        start()
        deadline = time.monotonic() + timeout
        while not (ready() and running() == target):
            if time.monotonic() >= deadline:
                raise TimeoutError("expected release failed readiness")
            time.sleep(0.1)

    candidate = snapshot(candidate)
    previous = running()
    if previous is None:
        # A publisher may have died between stop and start. Never bootstrap
        # from the unverified current pointer, nor kill a newly recovered PID.
        if not good.is_symlink():
            raise ConnectionError("no running control process or verified rollback release")
        with request_gate(root, exclusive=True):
            previous = running()
            if previous is None:
                previous = snapshot(good)
                switch(previous)
    previous = snapshot(previous)
    if not ready():
        # A process may have started but never passed readiness when its
        # publisher was interrupted. Only roll back that *unverified* process.
        if good.is_symlink() and (fallback := snapshot(good)) != previous:
            with request_gate(root, exclusive=True):
                if running() == previous and not ready():
                    switch(fallback)
        raise ConnectionError("running control process failed readiness")

    # Repair an interrupted switch in either order. A healthy old process may
    # still serve after current advanced; a healthy new one may be unrecorded.
    _point(current, previous)
    _point(good, previous)
    if previous == candidate:
        return False

    upgrading = previous == legacy
    _check_drain(metrics, legacy=upgrading)
    with prepared_restart(root, candidate, restart) as commit, request_gate(root, exclusive=True):
        if upgrading:
            time.sleep(2)
        if running() != previous:
            raise ConnectionError("control process changed during drain")
        _check_drain(metrics, legacy=upgrading)
        try:
            switch(candidate, commit)
            _point(good, candidate)
        except BaseException:
            switch(previous)
            raise
    return True
