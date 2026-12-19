"""Deterministic slash commands and replies for the Router.

Kept separate from the Router loop so command formatting and dispatch-all logic can
change without touching model turns or the proactive loop.
"""

from __future__ import annotations

import logging
from typing import Any

from skein import db, routing, store
from skein.router_prompts import COMMAND_HELP

log = logging.getLogger("skein.router")


class RouterCommands:
    def __init__(self, router: Any) -> None:
        self._router = router

    async def _command_turn(
        self,
        principal: Any,
        session_id: str,
        message: str,
        command: dict,
        client_message_id: str,
    ) -> dict:
        """A deterministic command: no model call, one recorded turn, decisions for
        dispatch/cancel."""
        turn_id = db.new_id()
        self._router._record_turn(
            turn_id, session_id, "running", 0, [], [], "", 0, 0, 0,
            client_message_id=client_message_id,
        )
        self._router._save(session_id, "user", message)
        kind = str(command["kind"])
        decisions: list[dict] = []
        actions: list[dict] = []
        try:
            if kind == "status":
                reply = self._router._status_reply()
            elif kind == "pending":
                rows = routing.decisions(self._router._conn, state="pending_human", limit=20)
                reply = self._router._pending_reply(rows)
            elif kind == "ticket":
                reply = self._router._ticket_reply(str(command.get("ref") or ""))
            elif kind == "dispatch_all":
                reply, actions, decisions = await self._router._dispatch_all(
                    principal,
                    session_id,
                    turn_id,
                    message,
                    str(command.get("repo_target") or ""),
                )
            elif kind in ("dispatch", "cancel"):
                ref = str(command.get("ref") or "")
                action = {
                    "tool": kind,
                    "args": (
                        {"ticket": ref, "repo_target": str(command.get("repo_target") or "")}
                        if kind == "dispatch"
                        else {"ticket": ref}
                    ),
                }
                item, decision = await self._router._recorded_execute(
                    action, principal, turn_id, session_id, message
                )
                actions.append(item)
                if decision is not None:
                    decisions.append(decision)
                reply = f"{kind} {ref}: " + (
                    str(item.get("error") or "ok")
                    if item.get("error")
                    else self._router._action_summary(item)
                )
            else:  # help
                reply = COMMAND_HELP
            self._router._save(session_id, "assistant", reply)
            self._router._finish_turn(
                turn_id, session_id, "done", actions, "deterministic", 0, 0, 0
            )
        except Exception as exc:
            log.exception("router command turn failed")
            self._router._finish_turn(
                turn_id,
                session_id,
                "failed",
                actions,
                "deterministic",
                0,
                0,
                0,
                f"{type(exc).__name__}: {exc}",
            )
            raise
        return {
            "reply": reply,
            "actions": actions,
            "tools": [a.get("tool") for a in actions],
            "decisions": decisions,
            "replayed": False,
        }

    async def _dispatch_all(
        self,
        principal: Any,
        session_id: str,
        turn_id: str,
        message: str,
        repo_target: str,
    ) -> tuple[str, list[dict], list[dict]]:
        """The explicit outlet for ``/dispatch all``: every staged ticket, one command.

        This is the person's own confirmation of the staged tickets a chat dispatch can
        only park one by one, so the per-ticket guard does not apply. The active cap
        still holds: a ticket over it is reported rather than dispatched.
        """
        target = repo_target.strip()
        if not target:
            targets = self._router._hub.available_repo_targets()
            if len(targets) != 1:
                return (
                    (
                        "/dispatch all needs a repository: /dispatch all <repo_target>."
                        f" Online: {', '.join(targets) or 'none'}."
                    ),
                    [],
                    [],
                )
            target = targets[0]
        rows = self._router._conn.execute(
            "SELECT id, code FROM tickets WHERE status = 'staged'"
            " ORDER BY created_at, rowid"
        ).fetchall()
        if not rows:
            return "No staged tickets to dispatch.", [], []
        actions: list[dict] = []
        decisions: list[dict] = []
        dispatched: list[str] = []
        problems: list[str] = []
        for row in rows:
            code = str(row["code"])
            if self._router._max_active and self._router._active_dispatches() >= self._router._max_active:
                problems.append(f"{code}: active_cap")
                continue
            action = {
                "tool": "dispatch",
                "args": {"ticket": code, "repo_target": target},
            }
            item, decision = await self._router._recorded_execute(
                action, principal, turn_id, session_id, message, confirmed=True
            )
            actions.append(item)
            if decision is not None:
                decisions.append(decision)
            if item.get("error") or item.get("ok") is False:
                reason = item.get("error") or item.get("reason") or "failed"
                problems.append(f"{code}: {reason}")
            else:
                dispatched.append(code)
        reply = f"dispatch all: {len(dispatched)} dispatched to {target}"
        reply += f" ({', '.join(dispatched)})." if dispatched else "."
        if problems:
            reply += " Not dispatched: " + "; ".join(problems) + "."
        return reply, actions, decisions

    def _action_summary(self, item: dict) -> str:
        if item.get("closed") is True:
            return "closed"
        if item.get("ok") is True or item.get("cancelled") is True:
            return "ok"
        return "accepted"

    def _status_reply(self) -> str:
        state = self._router._state_context()
        tickets = ", ".join(f"{k}={v}" for k, v in sorted(state["tickets"].items())) or "none"
        targets = ", ".join(state["repo_targets"]) or "none"
        pending = routing.pending_count(self._router._conn)
        return (
            f"Tickets: {tickets}. Online repository targets: {targets}."
            f" Pending decisions: {pending}. Router mode: {self._router.state()['effective_mode']}."
        )

    def _pending_reply(self, rows: list[dict]) -> str:
        if not rows:
            return "No decisions are waiting for a person."
        lines = []
        for row in rows[:10]:
            args = row.get("args") if isinstance(row.get("args"), dict) else {}
            ref = str(args.get("ticket") or row.get("ticket_id") or row.get("session_id") or "-")
            line = (
                f"{row['action']} on {ref}"
                f" ({row['reason'] or row['validation_error'] or 'needs review'})"
            )
            last_error = str(args.get("last_error") or "").strip()
            if last_error:
                line += f": last error: {last_error[:160]}"
            lines.append(line)
        more = f" … and {len(rows) - 10} more" if len(rows) > 10 else ""
        return "Waiting for a person:\n" + "\n".join(lines) + more

    def _ticket_reply(self, ref: str) -> str:
        ticket = store.ticket_ref(self._router._conn, ref)
        if ticket is None:
            return f"No ticket matches {ref}."
        candidate = store.current_candidate(self._router._conn, str(ticket["id"]))
        head = str(candidate["head_sha"] or "")[:10] if candidate is not None else ""
        return (
            f"{ticket['code']} — {ticket['title']}. Status: {ticket['status']}."
            + (f" Candidate head: {head}." if head else "")
        )

    def _turn_reply(self, session_id: str, turn: dict) -> str:
        row = self._router._conn.execute(
            "SELECT content FROM router_messages"
            " WHERE session_id = ? AND role = 'assistant' AND created_at >= ?"
            " ORDER BY rowid LIMIT 1",
            (session_id, float(turn["started_at"])),
        ).fetchone()
        return str(row["content"]) if row is not None else "(recorded turn has no reply)"
