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
        target = path.resolve(strict=True)
        if target.parent != root or not target.is_dir():
            raise ValueError("release must be a staged directory")
        return target

    def switch(target: Path) -> None:
        _point(current, target)
        restart()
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
    with request_gate(root, exclusive=True):
        if upgrading:
            time.sleep(2)
        if running() != previous:
            raise ConnectionError("control process changed during drain")
        _check_drain(metrics, legacy=upgrading)
        try:
            switch(candidate)
            _point(good, candidate)
        except BaseException:
            switch(previous)
            raise
    return True
