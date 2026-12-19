"""The permission matrix: who may do what, defined in exactly one place.

Two principal kinds:
- a signed-in person (``session``) — permissions are granted by the lowest role;
- the control plane's machine identity (``machine``, the master token).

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

# Console and internal API
READ = "read"
WORK_FILE = "work.file"
WORK_OPERATE = "work.operate"
WORK_REVIEW = "work.review"
AGENT_CHAT = "agent.chat"
MEMORY_MANAGE = "memory.manage"

ROLE_GRANTS: dict[str, str] = {
    READ: MEMBER,
    WORK_FILE: MEMBER,
    WORK_OPERATE: ADMIN,
    WORK_REVIEW: ADMIN,
    AGENT_CHAT: ADMIN,
    MEMORY_MANAGE: ADMIN,
}

# Actions a machine token may never perform on a person's behalf.
HUMAN_ONLY = frozenset({WORK_REVIEW, AGENT_CHAT})

DESCRIPTIONS = {
    READ: "Read everything the console shows: work items, reports, submissions, events, ledger, memory",
    WORK_FILE: "File a work item from the console or raise an event for the Router",
    WORK_OPERATE: "Dispatch, steer or cancel a work item",
    WORK_REVIEW: "Approve, reject or send back a plan, report or submitted change (signed-in only)",
    AGENT_CHAT: "Talk to the Router as a person (signed-in only)",
    MEMORY_MANAGE: "Remember or forget durable Router memories",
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
    if kind == SESSION:
        minimum = ROLE_GRANTS.get(permission)
        return minimum is not None and at_least(role, minimum)
    return False


def check(kind: str, role: str | None, permission: str) -> None:
    if not allows(kind, role, permission):
        raise NotAllowed(permission)


def permissions_of(kind: str, role: str | None) -> list[str]:
    return [name for name in ROLE_GRANTS if allows(kind, role, name)]
