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


def activate(
    root: Path, candidate: Path, *, restart: Callable[[], None],
    ready: Callable[[], bool], idle: Callable[[], bool], timeout: float = 15,
) -> bool:
    """Switch a supervised singleton. Caller serializes builds and initial provisioning."""
    current = root / "current"
    previous = current.resolve(strict=True)
    if candidate.resolve(strict=True).parent != root.resolve() or not candidate.is_dir():
        raise ValueError("release must be a staged directory")
    if previous == candidate.resolve() and ready():
        return False

    def switch(target: Path) -> None:
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            pointer = Path(tmp) / "link"
            pointer.symlink_to(target.resolve())
            os.replace(pointer, current)
        restart()
        deadline = time.monotonic() + timeout
        while not ready():
            if time.monotonic() >= deadline:
                raise TimeoutError("control process failed readiness")
            time.sleep(0.1)

    with request_gate(root, exclusive=True):
        # Recheck after draining the last request, which may have launched work.
        if not idle():
            raise BlockingIOError("the control plane is still running work")
        try:
            switch(candidate)
        except BaseException:
            switch(previous)
            raise
    return True
