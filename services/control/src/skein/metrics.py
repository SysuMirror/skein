"""Prometheus text metrics for the control plane.

``render`` is counts only, no ticket content. The old pilot snapshot and its
optional route were removed with the P2 operations subsystems.
"""

from __future__ import annotations

import sqlite3
import time

_START = time.monotonic()


def _escape(value: object) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _series(
    lines: list[str],
    name: str,
    description: str,
    rows: list[tuple[object, object]],
    label: str,
) -> None:
    lines.append(f"# HELP {name} {description}")
    lines.append(f"# TYPE {name} gauge")
    for key, value in rows:
        lines.append(f'{name}{{{label}="{_escape(key)}"}} {int(value)}')


def _total(lines: list[str], name: str, description: str, value: int) -> None:
    lines.append(f"# HELP {name} {description}")
    lines.append(f"# TYPE {name} gauge")
    lines.append(f"{name} {int(value)}")


def render(conn: sqlite3.Connection) -> str:
    lines: list[str] = []
    for name, description, table, column in (
        ("skein_triggers", "Triggers by state.", "triggers", "state"),
        ("skein_tickets", "Tickets by status.", "tickets", "status"),
        ("skein_dispatches", "Dispatches by state.", "dispatches", "state"),
        ("skein_workers", "Workers by state.", "workers", "state"),
        ("skein_verifications", "Verifications by state.", "verifications", "state"),
        (
            "skein_control_verifications",
            "Control-plane verifications by state.",
            "control_verifications",
            "state",
        ),
        ("skein_router_turns", "Router turns by state.", "router_turns", "state"),
        ("skein_outbox", "Outbound messages by state.", "outbox", "state"),
        ("skein_nodes", "Nodes by status.", "nodes", "status"),
    ):
        _series(
            lines,
            name,
            description,
            list(conn.execute(f"SELECT {column}, COUNT(*) FROM {table} GROUP BY {column}")),
            column,
        )
    for name, description, query in (
        ("skein_threads_total", "Threads recorded.", "SELECT COUNT(*) FROM threads"),
        ("skein_llm_calls_total", "Model calls recorded.", "SELECT COUNT(*) FROM llm_calls"),
        ("skein_audit_total", "Audit records written.", "SELECT COUNT(*) FROM audit"),
        (
            "skein_connectors",
            "Active connector credentials.",
            "SELECT COUNT(*) FROM connectors WHERE revoked_at IS NULL",
        ),
    ):
        _total(lines, name, description, int(conn.execute(query).fetchone()[0]))
    mismatches = int(
        conn.execute(
            "SELECT COALESCE(SUM(mismatch), 0) FROM control_verifications"
        ).fetchone()[0]
    )
    lines.append(
        "# HELP skein_verification_mismatch_total"
        " Heads the node passed and the control plane did not."
    )
    lines.append("# TYPE skein_verification_mismatch_total counter")
    lines.append(f"skein_verification_mismatch_total {mismatches}")
    lines.append("# HELP skein_uptime_seconds Seconds since the control plane started.")
    lines.append("# TYPE skein_uptime_seconds counter")
    lines.append(f"skein_uptime_seconds {int(time.monotonic() - _START)}")
    return "\n".join(lines) + "\n"


__all__ = ["render"]
