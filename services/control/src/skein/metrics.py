"""Prometheus text metrics for the control plane: counts only, never work content."""

from __future__ import annotations

import time
from typing import Any

_START = time.monotonic()


def _escape(value: object) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _series(
    lines: list[str], name: str, description: str, counts: dict[str, int], label: str
) -> None:
    lines.append(f"# HELP {name} {description}")
    lines.append(f"# TYPE {name} gauge")
    for key, value in counts.items():
        lines.append(f'{name}{{{label}="{_escape(key)}"}} {int(value)}')


def _total(lines: list[str], name: str, description: str, value: int) -> None:
    lines.append(f"# HELP {name} {description}")
    lines.append(f"# TYPE {name} gauge")
    lines.append(f"{name} {int(value)}")


def render(snapshot: dict[str, Any]) -> str:
    """Render the store's counts snapshot as Prometheus text."""
    lines: list[str] = []
    _series(lines, "skein_works", "Work items by status.", snapshot.get("works", {}), "status")
    _series(
        lines, "skein_sessions", "Worker sessions by status.", snapshot.get("sessions", {}), "status"
    )
    _series(lines, "skein_reports", "Worker reports by status.", snapshot.get("reports", {}), "status")
    _series(
        lines,
        "skein_submissions",
        "Submissions by status.",
        snapshot.get("submissions", {}),
        "status",
    )
    _series(lines, "skein_events", "Events by type.", snapshot.get("events", {}), "type")
    _total(
        lines,
        "skein_events_pending",
        "Events waiting for a Router turn.",
        int(snapshot.get("events_pending", 0)),
    )
    _total(
        lines,
        "skein_events_failed",
        "Events that failed permanently.",
        int(snapshot.get("events_failed", 0)),
    )
    _total(
        lines,
        "skein_reports_open",
        "Open worker reports awaiting a decision.",
        int(snapshot.get("reports_open", 0)),
    )
    _total(
        lines,
        "skein_works_queued",
        "Work items waiting for a worker slot.",
        int(snapshot.get("queued_works", 0)),
    )
    _total(lines, "skein_events_processing", "Events claimed by the Router.",
           int(snapshot.get("events_processing", 0)))
    _total(lines, "skein_operations_active", "Router turns, worker runs and delivery operations.",
           int(snapshot.get("operations_active", 0)))
    _total(lines, "skein_turns_total", "Router turns recorded.", int(snapshot.get("turns", 0)))
    lines.append("# HELP skein_uptime_seconds Seconds since the control plane started.")
    lines.append("# TYPE skein_uptime_seconds counter")
    lines.append(f"skein_uptime_seconds {int(time.monotonic() - _START)}")
    return "\n".join(lines) + "\n"


__all__ = ["render"]
