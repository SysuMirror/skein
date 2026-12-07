"""Prometheus text metrics, and the read-only pilot snapshot.

``render`` is counts only, no ticket content. ``pilot_snapshot`` is the aggregate
behind ``GET /internal/metrics/pilot``. The route stays unregistered unless
``SKEIN_PILOT_METRICS`` is on. Nothing in the snapshot is a conclusion: a sample
below ``small_sample_threshold`` is marked, and a ratio is only an observation.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter

from skein import access

# A denominator or a duration sample below this is marked, not interpreted.
SMALL_SAMPLE_THRESHOLD = 20
# Trigger sources that count as operator or community feedback.
_FEEDBACK_SOURCES = ("forum", "community", "console")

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


def _count(conn: sqlite3.Connection, query: str, params: tuple[object, ...] = ()) -> int:
    return int(conn.execute(query, params).fetchone()[0])


def _median(values: list[float]) -> float | None:
    """Middle value. An even count uses the mean of the two central values."""
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def pilot_snapshot(conn: sqlite3.Connection) -> dict:
    """Read-only pilot aggregates, computed on ``conn`` and nothing else.

    No statement here writes. The figures are:

    - ``samples``: row counts of ``tickets``, ``triggers``, ``incidents``,
      ``recovery_actions``, ``external_prs`` and ``pr_reviews``.
    - ``feedback_to_progress``: the denominator is the number of tickets whose
      thread has at least one trigger with ``source`` in ``forum``, ``community``
      or ``console`` (tickets join threads join triggers, one count per ticket).
      The numerator is how many of those tickets have reached ``review``,
      ``revising`` or ``done``: current ``tickets.status`` is one of those, or
      ``audit.action`` is ``review`` for that ticket, or a ``dispatches`` row
      for that ticket has ``state`` ``done``. ``ratio`` is
      ``numerator / denominator`` rounded to 4 decimal places, or null when the
      denominator is 0. ``small_sample`` is true when the denominator is below
      ``small_sample_threshold``.
    - ``channel_switches``: threads whose triggers use two or more distinct
      ``source`` values. ``examples`` is at most five ``{thread_id, sources}``
      objects, thread id ascending, sources sorted.
    - ``ambiguous_merges``: ``incident_events`` rows with ``kind`` ``ambiguous``.
    - ``recovery_escalations``: ``recovery_actions`` rows with ``state``
      ``escalated``.
    - ``reopened_incidents``: how many distinct
      ``(service_id, environment, fingerprint)`` groups have two or more
      incidents. An empty fingerprint never counts.
    - ``impact_to_probe``: for each incident in state ``recovered`` that has a
      non-null ``recovered_at`` and at least one ``recovery_actions`` row on the
      same ``incident_id``, the seconds ``recovered_at - opened_at``. ``n`` is
      that sample size. ``median_s`` and ``max_s`` are null when ``n`` is 0.
      An even ``n`` takes the mean of the two central durations. When ``n`` is
      below ``small_sample_threshold`` the object also carries
      ``small_sample: true``.
    """
    samples = {
        name: _count(conn, f"SELECT COUNT(*) FROM {name}")
        for name in (
            "tickets",
            "triggers",
            "incidents",
            "recovery_actions",
            "external_prs",
            "pr_reviews",
        )
    }
    placeholders = ", ".join("?" for _ in _FEEDBACK_SOURCES)
    feedback_from = f"""
        FROM tickets
        JOIN threads ON threads.id = tickets.thread_id
        JOIN triggers ON triggers.thread_id = threads.id
        WHERE triggers.source IN ({placeholders})
    """
    denominator = _count(
        conn, f"SELECT COUNT(DISTINCT tickets.id) {feedback_from}", _FEEDBACK_SOURCES
    )
    numerator = _count(
        conn,
        f"""
        SELECT COUNT(DISTINCT tickets.id) {feedback_from}
          AND (
                tickets.status IN ('review', 'revising', 'done')
                OR EXISTS (
                    SELECT 1 FROM audit
                    WHERE audit.ticket_id = tickets.id AND audit.action = 'review'
                )
                OR EXISTS (
                    SELECT 1 FROM dispatches
                    WHERE dispatches.ticket_id = tickets.id AND dispatches.state = 'done'
                )
          )
        """,
        _FEEDBACK_SOURCES,
    )
    ratio = None if denominator == 0 else round(numerator / denominator, 4)
    by_thread: dict[str, set[str]] = {}
    for thread_id, source in conn.execute("SELECT thread_id, source FROM triggers"):
        by_thread.setdefault(str(thread_id), set()).add(str(source))
    switched = sorted(
        (thread_id, sorted(sources))
        for thread_id, sources in by_thread.items()
        if len(sources) >= 2
    )
    durations = [
        float(seconds)
        for (seconds,) in conn.execute(
            """
            SELECT incidents.recovered_at - incidents.opened_at
            FROM incidents
            WHERE incidents.state = 'recovered'
              AND incidents.recovered_at IS NOT NULL
              AND EXISTS (
                  SELECT 1 FROM recovery_actions
                  WHERE recovery_actions.incident_id = incidents.id
              )
            """
        )
    ]
    impact: dict[str, object] = {
        "n": len(durations),
        "median_s": _median(durations),
        "max_s": max(durations) if durations else None,
    }
    if len(durations) < SMALL_SAMPLE_THRESHOLD:
        impact["small_sample"] = True
    return {
        "samples": samples,
        "feedback_to_progress": {
            "numerator": numerator,
            "denominator": denominator,
            "ratio": ratio,
            "small_sample": denominator < SMALL_SAMPLE_THRESHOLD,
        },
        "channel_switches": {
            "threads_with_multiple_sources": len(switched),
            "examples": [
                {"thread_id": thread_id, "sources": sources}
                for thread_id, sources in switched[:5]
            ],
        },
        "ambiguous_merges": _count(
            conn, "SELECT COUNT(*) FROM incident_events WHERE kind = 'ambiguous'"
        ),
        "recovery_escalations": _count(
            conn, "SELECT COUNT(*) FROM recovery_actions WHERE state = 'escalated'"
        ),
        "reopened_incidents": _count(
            conn,
            """
            SELECT COUNT(*) FROM (
                SELECT 1 FROM incidents
                WHERE fingerprint <> ''
                GROUP BY service_id, environment, fingerprint
                HAVING COUNT(*) >= 2
            )
            """,
        ),
        "impact_to_probe": impact,
        "small_sample_threshold": SMALL_SAMPLE_THRESHOLD,
    }


def create_pilot_metrics_router(
    conn: sqlite3.Connection,
    require: Callable[..., Any],
) -> APIRouter:
    """``GET /internal/metrics/pilot``. Included only while the pilot flag is on."""
    router = APIRouter(prefix="/internal")
    read = require(access.READ)

    @router.get("/metrics/pilot")
    def pilot_metrics(_: Any = read) -> dict:
        return pilot_snapshot(conn)

    return router
