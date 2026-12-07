"""The permission matrix: who may do what, defined in exactly one place.

Three principal kinds:
- a signed-in person (``session``) — permissions are granted by the lowest role;
- the control plane's machine identity (``machine``, the master token);
- a connector (``connector``, its own key) — only the public trigger/ticket API.

Every route declares its permission with ``require(...)``; no other module checks roles.
"""

from __future__ import annotations

OWNER = "owner"
ADMIN = "admin"
MEMBER = "member"
ROLES = (OWNER, ADMIN, MEMBER)
_RANK = {MEMBER: 0, ADMIN: 1, OWNER: 2}

MACHINE = "machine"
SESSION = "session"
CONNECTOR = "connector"

# Console and internal API
READ = "read"
TICKET_FILE = "ticket.file"
TICKET_OPERATE = "ticket.operate"
TICKET_REVIEW = "ticket.review"
TRIGGER_INGEST = "trigger.ingest"
ROUTER_CHAT = "router.chat"
OPS_INGEST = "ops.ingest"
CONNECTOR_MANAGE = "connector.manage"
NODE_MANAGE = "node.manage"
BINDING_MANAGE = "binding.manage"
INCIDENT_MANAGE = "incident.manage"
RECOVERY_OPERATE = "recovery.operate"
PR_REVIEW = "pr.review"

# Public API (connector key)
API_TRIGGER_CREATE = "api.trigger.create"
API_TICKET_READ = "api.ticket.read"
API_TRACE_WRITE = "api.trace.write"

ROLE_GRANTS: dict[str, str] = {
    READ: MEMBER,
    TICKET_FILE: MEMBER,
    TRIGGER_INGEST: ADMIN,
    TICKET_OPERATE: ADMIN,
    TICKET_REVIEW: ADMIN,
    ROUTER_CHAT: ADMIN,
    OPS_INGEST: ADMIN,
    CONNECTOR_MANAGE: ADMIN,
    NODE_MANAGE: ADMIN,
    BINDING_MANAGE: ADMIN,
    INCIDENT_MANAGE: ADMIN,
    RECOVERY_OPERATE: ADMIN,
    PR_REVIEW: ADMIN,
}

# Actions a machine token may never perform on a person's behalf.
HUMAN_ONLY = frozenset({TICKET_REVIEW, ROUTER_CHAT, RECOVERY_OPERATE, PR_REVIEW})

CONNECTOR_GRANTS = frozenset({API_TRIGGER_CREATE, API_TICKET_READ, API_TRACE_WRITE})

DESCRIPTIONS = {
    READ: "Read everything the console shows: triggers, tickets, workers, nodes, receipts",
    TICKET_FILE: "File a manual ticket from the console",
    TRIGGER_INGEST: "Submit a trigger through the internal API",
    TICKET_OPERATE: "Dispatch or cancel a ticket",
    TICKET_REVIEW: "Approve or reject a delivered change (signed-in only)",
    ROUTER_CHAT: "Talk to the Router as a person (signed-in only)",
    OPS_INGEST: "Upload worker transcripts and model-call records",
    CONNECTOR_MANAGE: "Issue, rotate and revoke connector credentials",
    NODE_MANAGE: "Issue, rotate and revoke per-node tokens",
    BINDING_MANAGE: "Bind or release Thread ↔ work records by hand",
    INCIDENT_MANAGE: "Create and advance incidents and the service catalogue",
    RECOVERY_OPERATE: "Authorize, reconcile, escalate and run recovery actions (signed-in only)",
    PR_REVIEW: "Record a review verdict on an external PR (signed-in only)",
}


class NotAllowed(Exception):
    """The principal does not hold the permission."""


def rank(role: str | None) -> int:
    return _RANK.get(role or "", -1)


def at_least(role: str | None, minimum: str) -> bool:
    return rank(role) >= _RANK[minimum]


def allows(kind: str, role: str | None, permission: str) -> bool:
    if kind == MACHINE:
        return permission in ROLE_GRANTS and permission not in HUMAN_ONLY
    if kind == CONNECTOR:
        return permission in CONNECTOR_GRANTS
    if kind == SESSION:
        minimum = ROLE_GRANTS.get(permission)
        return minimum is not None and at_least(role, minimum)
    return False


def check(kind: str, role: str | None, permission: str) -> None:
    if not allows(kind, role, permission):
        raise NotAllowed(permission)


def permissions_of(kind: str, role: str | None) -> list[str]:
    if kind == CONNECTOR:
        return sorted(CONNECTOR_GRANTS)
    return [name for name in ROLE_GRANTS if allows(kind, role, name)]


def min_role(permission: str) -> str:
    return ROLE_GRANTS[permission]


def matrix_table() -> str:
    mark = {True: "yes", False: "no"}
    lines = [
        "| Permission | member | admin | owner | machine token | What it covers |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for name in ROLE_GRANTS:
        cells = [mark[allows(SESSION, role, name)] for role in (MEMBER, ADMIN, OWNER)]
        machine = "signed-in only" if name in HUMAN_ONLY else "yes"
        lines.append(f"| `{name}` | {' | '.join(cells)} | {machine} | {DESCRIPTIONS[name]} |")
    return "\n".join(lines)
