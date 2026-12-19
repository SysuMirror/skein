"""Router tool execution and decision-ledger recording.

Executes one validated model-chosen action against the control-plane domain modules and
records a routing decision per action; read-only tools return bounded context.
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from typing import Any

from skein import context, db, memory, pending, routing, store, triggers
from skein import execution as change_execution
from skein import scope as change_scope
from skein.router_prompts import MAX_SPLIT_PARTS, mentioned_tickets, tool_call

_AFFIRMATIVE = re.compile(
    r"(?:^|\b)(?:yes|yep|yeah|ok|okay|sure|confirm(?:ed)?|go ahead|do it|proceed)(?:\b|$)"
    r"|确认|确定|好的|可以|是的|执行|派发|继续",
    re.IGNORECASE,
)
_NEGATIVE = re.compile(r"(?:^|\b)(?:no|not|don't|dont|cancel)(?:\b|$)|不要|别|取消|不对|不行", re.IGNORECASE)


def _natural_confirmation(text: str) -> bool:
    clean = " ".join((text or "").split())
    return bool(clean) and len(clean) <= 80 and bool(_AFFIRMATIVE.search(clean)) and not _NEGATIVE.search(clean)


def _ticket_frame_named(text: str, ticket: sqlite3.Row) -> bool:
    """A ticket is confirmed when the message mentions its code or enough of its title."""
    value = " ".join((text or "").split()).casefold()
    if not value:
        return False
    if str(ticket["code"] or "").casefold() in value:
        return True
    title = " ".join(str(ticket["title"] or "").split()).casefold()
    return len(title) >= 3 and title in value

_SUPERVISOR_PROPOSAL_KEYS = frozenset(
    {
        "scope",
        "acceptance",
        "acceptance_gaps",
        "execution",
        "verify_command",
        "verify_timeout_ms",
        "task_timeout_ms",
        "token_budget",
        "strict_tools",
        "required_capabilities",
        "merge",
        "reject",
        "cancel",
        "conflict",
        "needs_supervisor",
    }
)


def _proposal_needs_supervisor(proposal: object) -> bool:
    if not isinstance(proposal, dict):
        return False
    if not proposal:
        return False
    if any(key in _SUPERVISOR_PROPOSAL_KEYS for key in proposal):
        return True
    return proposal.get("needs_supervisor") is True


class RouterActions:
    def __init__(
        self,
        conn: sqlite3.Connection,
        hub,
        *,
        mode: str = "off",
        min_confidence: float = 0.0,
    ) -> None:
        self._conn = conn
        self._hub = hub
        self._mode = mode
        self._min_confidence = min_confidence

    async def recorded_execute(
        self,
        action: dict,
        principal: Any,
        turn_id: str,
        session_id: str,
        input_text: str,
        *,
        batch: set[str] | None = None,
        scope: str = "chat",
        created: dict[str, str] | None = None,
        confirmed: bool = False,
    ) -> tuple[dict, dict | None]:
        """Record, validate, execute — one ledger row per model-chosen action.

        Unknown or stale references and low-confidence choices never execute: they
        are recorded as ``rejected`` / ``pending_human`` decisions instead.
        """
        name, args = tool_call(action)
        ref = str(args.get("ticket") or "").strip()
        confidence = 0.0
        try:
            confidence = max(0.0, min(float(action.get("confidence") or 0), 1.0))
        except (TypeError, ValueError):
            confidence = 0.0
        ticket = store.ticket_ref(self._conn, ref) if ref else None
        # A model names a ticket it created earlier in this turn by the thread key it
        # chose; it cannot know the code the control plane assigned yet.
        if ticket is None and ref and created and created.get(ref):
            ticket = store.ticket_ref(self._conn, created[ref])
            if ticket is not None:
                args = {**args, "ticket": str(ticket["code"])}
                action = {**action, "args": args}
                ref = str(ticket["code"])
        common: dict = {
            "scope": scope,
            "session_id": session_id if scope == "chat" else "",
            "turn_id": turn_id,
            "args": args,
            "refs": [ref] if ref else [],
            "mode": self._mode,
            "confidence": confidence,
            "input_text": json.dumps(action, ensure_ascii=False)[:2000],
            "ticket_id": str(ticket["id"]) if ticket is not None else "",
        }
        if ref and ticket is None:
            recorded = routing.record_decision(
                self._conn,
                action=name or "unknown",
                state="rejected",
                validation_error="unknown_ref",
                reason="ticket reference not found",
                **common,
            )
            return (
                {"tool": name, "error": "unknown ticket reference", "args": args},
                recorded["decision"],
            )
        if ticket is not None and batch is not None and str(ticket["id"]) not in batch:
            recorded = routing.record_decision(
                self._conn,
                action=name or "unknown",
                state="rejected",
                validation_error="ticket_not_in_batch",
                reason="the ticket is not part of this batch",
                **common,
            )
            return (
                {"tool": name, "error": "ticket not in batch", "args": args},
                recorded["decision"],
            )
        if self._min_confidence and confidence < self._min_confidence:
            recorded = pending.record_low_confidence(
                self._conn,
                action=name or "unknown",
                session_id=session_id,
                target=ref or name,
                scope=scope,
                args=args,
                refs=[ref] if ref else [],
                turn_id=turn_id,
                ticket_id=str(ticket["id"]) if ticket is not None else "",
                mode=self._mode,
                confidence=confidence,
                input_text=json.dumps(action, ensure_ascii=False)[:2000],
            )
            return (
                {"tool": name, "error": "parked for a person: low confidence", "args": args},
                None if recorded["duplicate"] else recorded["decision"],
            )
        # In a conversation the model may name any staged ticket it has seen. Acting on
        # one the person did not name (and this turn did not create) would start work
        # nobody asked for, so that choice waits for an explicit confirmation. A
        # follow-up that confirms a parked request, names the ticket's title, or an
        # explicit /dispatch all command counts as confirmation.
        confirmed_here = confirmed or bool(
            ticket is not None
            and (
                _ticket_frame_named(input_text, ticket)
                or (
                    _natural_confirmation(input_text)
                    and pending.confirmation_pending(
                        self._conn, name, str(ticket["id"]), session_id
                    )
                )
            )
        )
        if (
            not confirmed_here
            and scope == "chat"
            and name in ("dispatch", "cancel", "split_ticket")
            and ticket is not None
            and not (
                str(ticket["code"]).upper() in mentioned_tickets(input_text)
                or str(ticket["id"]) in (created or {}).values()
            )
        ):
            recorded = pending.record_confirmation(
                self._conn,
                action=name,
                ticket=ticket,
                session_id=session_id,
                args=args,
                refs=[ref] if ref else [],
                turn_id=turn_id,
                mode=self._mode,
                confidence=confidence,
                input_text=json.dumps(action, ensure_ascii=False)[:2000],
            )
            error = (
                "not split: this ticket was not named in the message; name the ticket code to confirm"
                if name == "split_ticket"
                else (
                    f"not {name}ed: this ticket was not named in the message;"
                    f" confirm with /{name} {ticket['code']}"
                )
            )
            return (
                {"tool": name, "error": error, "args": args},
                None if recorded["duplicate"] else recorded["decision"],
            )
        recorded = routing.record_decision(
            self._conn, action=name or "unknown", state="running", **common
        )
        decision_id = str(recorded["decision"]["id"])
        try:
            item = await self.execute(
                action, principal, scope=scope, session_id=session_id, turn_id=turn_id
            )
        except asyncio.CancelledError:
            routing.finish_decision(
                self._conn,
                decision_id,
                state="failed",
                validation_error="cancelled",
                result={"tool": name, "error": "cancelled"},
            )
            raise
        except Exception as exc:
            routing.finish_decision(
                self._conn,
                decision_id,
                state="failed",
                validation_error=f"{type(exc).__name__}: {exc}",
                result={"tool": name, "error": f"{type(exc).__name__}: {exc}"},
            )
            raise
        routing.finish_decision(
            self._conn,
            decision_id,
            state="failed" if item.get("error") else "done",
            validation_error=str(item.get("error") or ""),
            result=item,
        )
        finished = routing.get_decision(self._conn, decision_id)
        if not item.get("error") and ticket is not None and name in (
            "dispatch",
            "cancel",
            "split_ticket",
        ):
            pending.resolve_action_holds(self._conn, str(ticket["id"]), name)
        return item, finished if finished is not None else recorded["decision"]


    async def _send_manager_steer(
        self, ticket: sqlite3.Row, text: str, report_id: str
    ) -> dict[str, Any]:
        """Deliver a manager instruction on the ticket's thread as a follow-up."""
        thread = store.thread_by_id(self._conn, str(ticket["thread_id"]))
        if thread is None:
            return {"state": "thread_missing"}
        result = triggers.ingest(
            self._conn,
            triggers.TriggerIn(
                source="router",
                external_id=f"router-report-{report_id}-{db.new_id()[:8]}",
                thread_key=str(thread["thread_key"]),
                thread_source=str(thread["source"]),
                title=f"Manager decision on {ticket['code']}",
                actor="router",
                text=text,
                mentioned=True,
                payload={"report_id": report_id},
            ),
        )
        delivery = await self._hub.deliver(result.trigger_id)
        return {
            "trigger_id": result.trigger_id,
            "state": str(getattr(delivery, "state", "") or ""),
            "reason": str(getattr(delivery, "reason", "") or ""),
            "direct": bool(getattr(delivery, "direct", False)),
            "retryable": bool(getattr(delivery, "retryable", False)),
        }

    async def _decide_report(
        self,
        args: dict,
        *,
        scope: str = "",
        session_id: str = "",
        turn_id: str = "",
    ) -> dict:
        name = "decide_report"
        report_id = str(
            args.get("report")
            or args.get("report_id")
            or args.get("id")
            or ""
        ).strip()
        decision = str(args.get("decision") or "").strip().lower()
        if not report_id:
            return {"tool": name, "error": "report is required"}
        if decision not in ("approve", "reject", "escalate"):
            return {
                "tool": name,
                "error": "decision must be approve, reject or escalate",
            }
        report = routing.worker_report(self._conn, report_id)
        if report is None:
            return {"tool": name, "error": "report_not_found"}
        if (report.get("resolution") or {}).get("decision") in ("approve", "reject"):
            return {"tool": name, "error": "report_already_resolved"}
        proposal = report.get("proposal") or {}
        message = str(args.get("message") or "").strip()[:2000]
        reason = str(args.get("reason") or "").strip()[:1000]
        if decision == "approve" and _proposal_needs_supervisor(proposal):
            return {
                "tool": name,
                "error": "must_escalate_supervisor_approval",
                "report_id": report_id,
            }
        if decision == "escalate":
            recommendation = message or reason or "Review the worker proposal."
            resolved = routing.resolve_worker_report(
                self._conn,
                report_id,
                decision="escalate",
                actor="router",
                note=reason,
                recommendation=recommendation,
                instruction="",
            )
            return {
                "tool": name,
                "report_id": report_id,
                "ticket_id": report["ticket_id"],
                "decision": "escalate",
                "state": "pending_human",
                "recommendation": recommendation,
                "report": resolved,
            }
        instruction = message or (
            "Manager approved your proposal. Proceed with the approved change and keep the rest of the ticket constraints."
            if decision == "approve"
            else "Manager rejected the proposal. Continue with the original plan and constraints."
        )
        steer = {}
        ticket = store.ticket_ref(self._conn, report["ticket_id"])
        if ticket is not None:
            steer = await self._send_manager_steer(ticket, instruction, report_id)
        resolved = routing.resolve_worker_report(
            self._conn,
            report_id,
            decision=decision,
            actor="router",
            note=reason,
            instruction=instruction,
            extra={"steer": steer},
        )
        return {
            "tool": name,
            "report_id": report_id,
            "ticket_id": report["ticket_id"],
            "decision": decision,
            "instruction": instruction,
            "steer": steer,
            "report": resolved,
        }

    def _flag_conflict(
        self,
        args: dict,
        *,
        scope: str = "",
        session_id: str = "",
        turn_id: str = "",
    ) -> dict:
        name = "flag_conflict"
        raw_tickets = args.get("tickets")
        if isinstance(raw_tickets, str):
            raw_tickets = [raw_tickets]
        if not isinstance(raw_tickets, list) or len(raw_tickets) < 2:
            return {
                "tool": name,
                "error": "flag_conflict needs at least two tickets",
            }
        resolved: list[dict[str, Any]] = []
        seen: set[str] = set()
        for ref in raw_tickets[:8]:
            ticket = store.ticket_ref(self._conn, str(ref))
            if ticket is None:
                return {
                    "tool": name,
                    "error": f"unknown ticket reference: {ref}",
                }
            ticket_id = str(ticket["id"])
            if ticket_id in seen:
                continue
            seen.add(ticket_id)
            resolved.append(dict(ticket))
        if len(resolved) < 2:
            return {
                "tool": name,
                "error": "flag_conflict needs at least two different tickets",
            }
        resolved.sort(key=lambda item: str(item.get("id") or ""))
        reason = (
            str(args.get("reason") or "").strip()
            or "conflicting requirements"
        )[:500]
        pending_record = pending.record_conflict(
            self._conn,
            resolved,
            reason,
            scope=scope,
            session_id=session_id,
            turn_id=turn_id,
            mode=self._mode,
        )
        staged_ids = [
            str(item["id"])
            for item in resolved
            if str(item.get("status") or "") == "staged"
        ]
        return {
            "tool": name,
            "tickets": [str(item["code"]) for item in resolved],
            "ticket_ids": [str(item["id"]) for item in resolved],
            "staged_ids": staged_ids,
            "reason": reason,
            "pending_state": pending_record["decision"].get("state", ""),
        }

    async def execute(
        self,
        action: dict,
        principal: Any,
        *,
        scope: str = "",
        session_id: str = "",
        turn_id: str = "",
    ) -> dict:
        name, args = tool_call(action)
        try:
            if name == "decide_report":
                return await self._decide_report(
                    args, scope=scope, session_id=session_id, turn_id=turn_id
                )
            if name == "flag_conflict":
                return self._flag_conflict(
                    args, scope=scope, session_id=session_id, turn_id=turn_id
                )
            if name == "create_ticket":
                title = str(args.get("title") or "").strip()
                if not title:
                    return {"tool": name, "error": "title is required"}
                summary = str(args.get("summary") or "")
                thread_key = str(args.get("thread_key") or "").strip() or f"chat:{db.new_id()[:8]}"
                acceptance = store.clean_acceptance(args.get("acceptance"))
                raw_scope = args.get("scope")
                rules: dict | None = None
                if raw_scope not in (None, {}, ""):
                    try:
                        rules = change_scope.normalize(raw_scope)
                    except (TypeError, ValueError) as exc:
                        return {"tool": name, "error": f"invalid scope: {exc}"}
                raw_execution = args.get("execution")
                overrides: dict | None = None
                if raw_execution not in (None, {}, ""):
                    try:
                        overrides = change_execution.normalize(raw_execution)
                    except (TypeError, ValueError) as exc:
                        return {"tool": name, "error": f"invalid execution: {exc}"}
                result = triggers.ingest(
                    self._conn,
                    triggers.TriggerIn(
                        source="chat",
                        external_id=f"chat:{db.new_id()}",
                        thread_key=thread_key,
                        title=title,
                        actor=str(getattr(principal, "sub", "") or ""),
                        text=summary or title,
                        mentioned=True,
                    ),
                )
                if not result.ticket_id:
                    # Admission can record the trigger without creating a ticket; that
                    # is not a success the person should be told about as one.
                    return {
                        "tool": name,
                        "error": f"ticket_not_created ({result.reason or result.state})",
                        "trigger_id": result.trigger_id,
                    }
                if acceptance:
                    store.set_ticket_acceptance(
                        self._conn, str(result.ticket_id), acceptance
                    )
                if rules is not None and change_scope.restricted(rules):
                    store.set_ticket_scope(self._conn, str(result.ticket_id), rules)
                if overrides:
                    store.set_ticket_execution(
                        self._conn, str(result.ticket_id), overrides
                    )
                created_ticket = store.ticket_ref(self._conn, str(result.ticket_id))
                return {
                    "tool": name,
                    "trigger_id": result.trigger_id,
                    "ticket_id": result.ticket_id,
                    "ticket_code": str(created_ticket["code"]) if created_ticket else "",
                    "thread_key": thread_key,
                }
            if name == "split_ticket":
                ticket = store.ticket_ref(self._conn, str(args.get("ticket") or ""))
                if ticket is None:
                    return {"tool": name, "error": "ticket_not_found"}
                if str(ticket["status"]) != "staged":
                    return {"tool": name, "error": f"not_staged ({ticket['status']})"}
                parts = args.get("parts")
                if not isinstance(parts, list) or not 2 <= len(parts) <= MAX_SPLIT_PARTS:
                    return {
                        "tool": name,
                        "error": f"parts must be a list of 2 to {MAX_SPLIT_PARTS} ticket specs",
                    }
                specs: list[dict] = []
                for index, part in enumerate(parts, start=1):
                    if not isinstance(part, dict):
                        return {"tool": name, "error": f"part {index}: must be an object"}
                    part_title = str(part.get("title") or "").strip()[:200]
                    if not part_title:
                        return {"tool": name, "error": f"part {index}: title is required"}
                    part_summary = str(part.get("summary") or "")
                    if len((part_summary or part_title).strip()) < 2:
                        return {"tool": name, "error": f"part {index}: summary is too short"}
                    part_scope: dict | None = None
                    raw_part_scope = part.get("scope")
                    if raw_part_scope not in (None, {}, ""):
                        try:
                            part_scope = change_scope.normalize(raw_part_scope)
                        except (TypeError, ValueError) as exc:
                            return {"tool": name, "error": f"part {index}: invalid scope: {exc}"}
                    part_execution: dict | None = None
                    raw_part_execution = part.get("execution")
                    if raw_part_execution not in (None, {}, ""):
                        try:
                            part_execution = change_execution.normalize(raw_part_execution)
                        except (TypeError, ValueError) as exc:
                            return {
                                "tool": name,
                                "error": f"part {index}: invalid execution: {exc}",
                            }
                    specs.append(
                        {
                            "title": part_title,
                            "summary": part_summary,
                            "acceptance": store.clean_acceptance(part.get("acceptance")),
                            "scope": part_scope,
                            "execution": part_execution,
                        }
                    )
                thread_row = self._conn.execute(
                    "SELECT source, thread_key FROM threads WHERE id = ?",
                    (str(ticket["thread_id"]),),
                ).fetchone()
                if thread_row is None:
                    return {"tool": name, "error": "thread_missing"}
                thread_source = str(thread_row["source"])
                base_key = str(thread_row["thread_key"])
                actor = str(getattr(principal, "sub", "") or "")
                children: list[str] = []
                for index, spec in enumerate(specs, start=1):
                    suffix = f"#part-{index}"
                    thread_key = base_key[: 256 - len(suffix)] + suffix
                    ingested = triggers.ingest(
                        self._conn,
                        triggers.TriggerIn(
                            source="chat",
                            external_id=f"chat:{db.new_id()}",
                            thread_key=thread_key,
                            thread_source=thread_source,
                            title=spec["title"],
                            actor=actor,
                            text=spec["summary"] or spec["title"],
                            mentioned=True,
                        ),
                    )
                    if not ingested.ticket_id:
                        return {
                            "tool": name,
                            "error": (
                                f"part {index} was not admitted"
                                f" ({ingested.reason or ingested.state});"
                                f" created: {', '.join(children) or 'none'}"
                            ),
                            "children": ", ".join(children),
                        }
                    child_id = str(ingested.ticket_id)
                    store.set_ticket_parent(self._conn, child_id, str(ticket["id"]))
                    if spec["acceptance"]:
                        store.set_ticket_acceptance(self._conn, child_id, spec["acceptance"])
                    if spec["scope"] is not None and change_scope.restricted(spec["scope"]):
                        store.set_ticket_scope(self._conn, child_id, spec["scope"])
                    if spec["execution"]:
                        store.set_ticket_execution(self._conn, child_id, spec["execution"])
                    child = store.ticket_ref(self._conn, child_id)
                    children.append(str(child["code"]) if child is not None else "")
                if not store.transition_ticket(
                    self._conn, str(ticket["id"]), ("staged",), "split"
                ):
                    return {
                        "tool": name,
                        "error": "not_staged (the ticket changed while splitting)",
                        "children": ", ".join(children),
                    }
                db.record_audit(
                    self._conn,
                    "router",
                    "ticket.split",
                    {"ticket_id": str(ticket["id"]), "children": children},
                )
                return {
                    "tool": name,
                    "ticket_code": str(ticket["code"]),
                    "ticket_id": str(ticket["id"]),
                    "children": ", ".join(children),
                    "count": len(children),
                }
            if name == "dispatch":
                ticket = store.ticket_ref(self._conn, str(args.get("ticket") or ""))
                if ticket is None:
                    return {"tool": name, "error": "ticket_not_found"}
                repo_target = str(args.get("repo_target") or "")
                if not repo_target:
                    targets = self._hub.available_repo_targets()
                    if len(targets) != 1:
                        return {"tool": name, "error": "repo_target_required", "repo_targets": targets}
                    repo_target = targets[0]
                result = await self._hub.dispatch_ticket(str(ticket["id"]), repo_target)
                return {"tool": name, **result}
            if name == "cancel":
                ticket = store.ticket_ref(self._conn, str(args.get("ticket") or ""))
                if ticket is None:
                    return {"tool": name, "error": "ticket_not_found"}
                if await self._hub.cancel_ticket(str(ticket["id"])):
                    return {"tool": name, "cancelled": True}
                if str(ticket["status"]) == "staged":
                    conflict = store.close_staged_ticket(
                        self._conn,
                        str(ticket["id"]),
                        actor=str(getattr(principal, "label", "") or ""),
                    )
                    if conflict:
                        return {"tool": name, "error": conflict}
                    return {"tool": name, "cancelled": True, "closed": True}
                return {"tool": name, "error": "no_live_dispatch"}
            if name == "inspect":
                ticket = store.ticket_ref(self._conn, str(args.get("ticket") or ""))
                if ticket is None:
                    return {"tool": name, "error": "ticket_not_found"}
                return {
                    "tool": name,
                    "ticket": dict(ticket),
                    "context": context.build_ticket_context(
                        self._conn, str(ticket["id"]), max_items=12, max_chars=2500
                    ),
                }
            if name == "search":
                query = str(args.get("query") or args.get("q") or "").strip()[:200]
                status = str(args.get("status") or "").strip()[:32]
                raw_limit = args.get("limit", 5)
                try:
                    limit = max(1, min(int(raw_limit), 10))
                except (TypeError, ValueError):
                    limit = 5
                results = context.search_directory(
                    self._conn, query, status=status, limit=limit
                )
                return {
                    "tool": name,
                    "query": query,
                    "status": status,
                    "count": len(results),
                    "results": results,
                }
            if name == "recall":
                query = str(args.get("query") or args.get("q") or "").strip()[:200]
                raw_limit = args.get("limit", 5)
                try:
                    limit = max(1, min(int(raw_limit), 10))
                except (TypeError, ValueError):
                    limit = 5
                try:
                    memories = memory.recall(
                        self._conn,
                        query,
                        scope=str(args.get("scope") or ""),
                        scope_id=str(args.get("scope_id") or ""),
                        tag=str(args.get("tag") or ""),
                        limit=limit,
                    )
                except ValueError as exc:
                    return {"tool": name, "error": str(exc)}
                return {
                    "tool": name,
                    "query": query,
                    "count": len(memories),
                    "memories": memories,
                }
            if name == "remember":
                content = str(args.get("content") or "").strip()
                if not content:
                    return {"tool": name, "error": "content is required"}
                raw_ttl = args.get("ttl_s")
                if raw_ttl in (None, 0, "", 0.0):
                    ttl_s = None
                else:
                    try:
                        ttl_s = float(raw_ttl)
                    except (TypeError, ValueError):
                        return {"tool": name, "error": "ttl_s must be a number"}
                try:
                    stored = memory.remember(
                        self._conn,
                        content,
                        scope=str(args.get("scope") or "global"),
                        scope_id=str(args.get("scope_id") or ""),
                        key=str(args.get("key") or ""),
                        tags=args.get("tags"),
                        refs=args.get("refs"),
                        confidence=args.get("confidence", 1.0),
                        ttl_s=ttl_s,
                        source="router",
                        actor=str(getattr(principal, "label", "") or ""),
                    )
                except ValueError as exc:
                    return {"tool": name, "error": str(exc)}
                return {"tool": name, "memory": stored}
            if name == "forget":
                memory_id = str(args.get("id") or args.get("memory") or "").strip()
                if not memory_id:
                    return {"tool": name, "error": "memory id is required"}
                forgotten = memory.forget(
                    self._conn,
                    memory_id,
                    actor=str(getattr(principal, "label", "") or ""),
                )
                if not forgotten:
                    return {"tool": name, "error": "memory_not_found"}
                return {"tool": name, "forgotten": True, "memory_id": memory_id}
            return {"tool": name, "error": f"unknown tool: {name}"}
        except Exception as exc:  # noqa: BLE001
            return {"tool": name, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            db.record_audit(
                self._conn, "router", "router.tool", {"tool": name, "args": args}
            )



__all__ = ["RouterActions"]
