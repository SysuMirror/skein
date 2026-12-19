"""Canonical lifecycle states for the v1 control plane.

The v1 delivery loop still runs while the new Super Agent core is built alongside it.
Every module that checks ticket, dispatch or worker state imports these sets/SQL
fragments instead of re-declaring them, so a lifecycle change has one home.
"""

from __future__ import annotations

TICKET_STATES = (
    "staged",
    "assigned",
    "running",
    "review",
    "revising",
    "done",
    "rejected",
    "split",
)
ACTIVE_TICKET_STATES = ("staged", "assigned", "running", "review", "revising")
CLOSED_TICKET_STATES = ("done", "rejected", "split")
RESUMABLE_TICKET_STATES = ("review", "revising")
WORKER_RUNNING_TICKET_STATES = ("assigned", "running", "revising")

DISPATCH_ACTIVE_STATES = ("pending", "created", "dispatched")
DISPATCH_FINAL_STATES = ("done", "failed", "cancelled")

WORKER_LIVE_STATES = ("idle", "busy")
WORKER_CREATING_STATES = ("creating",)


def sql_in(values: tuple[str, ...]) -> str:
    """Quoted SQL IN-list for fixed internal constants (never user input)."""
    return "(" + ", ".join(f"'{value}'" for value in values) + ")"


ACTIVE_DISPATCH_SQL = sql_in(DISPATCH_ACTIVE_STATES)
NON_FINAL_DISPATCH_SQL = "NOT IN " + sql_in(DISPATCH_FINAL_STATES)
LIVE_WORKER_SQL = sql_in(WORKER_LIVE_STATES)
ACTIVE_TICKET_SQL = sql_in(ACTIVE_TICKET_STATES)


__all__ = [
    "ACTIVE_DISPATCH_SQL",
    "ACTIVE_TICKET_SQL",
    "ACTIVE_TICKET_STATES",
    "CLOSED_TICKET_STATES",
    "DISPATCH_ACTIVE_STATES",
    "DISPATCH_FINAL_STATES",
    "LIVE_WORKER_SQL",
    "NON_FINAL_DISPATCH_SQL",
    "RESUMABLE_TICKET_STATES",
    "TICKET_STATES",
    "WORKER_CREATING_STATES",
    "WORKER_LIVE_STATES",
    "WORKER_RUNNING_TICKET_STATES",
    "sql_in",
]
