"""The Router: the one human-facing agent, and the rules-first dispatcher.

The Router does not write code, run shell commands, or merge. It can create a ticket from a
conversation, dispatch a staged ticket, cancel a dispatch, and answer with the current state.
In ``rules`` mode it can run without a model; in ``model`` mode the model chooses actions.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from typing import Any

from skein import chat_jobs, context, db, memory, routing, store, triggers
from skein import execution as change_execution
from skein import scope as change_scope
from skein.auth import Principal
from skein.channel import ChannelHub
from skein.llm import ChatModel, ModelError, parse_json_object

log = logging.getLogger("skein.router")

PAUSED_KEY = "router:paused"
BLOCKED_KEY = "router:blocked"

COMMAND_HELP = (
    "Deterministic commands (no model call): /status, /pending, /ticket <code>,"
    " /dispatch <code> [repo_target], /dispatch all [repo_target], /cancel <code>"
    " (cancels a live dispatch, or closes a staged ticket), /help."
    " Anything else goes to the model."
)

SYSTEM = """You are Skein's Router, the only agent a person talks to.
You do not write code, run shell commands, open pull requests, or merge. The control plane
enforces permissions; a worker does the code change.

Answer briefly and concretely. If the person asks for work, you may create a ticket and/or
dispatch it. Never claim that something was merged.

Reply with one JSON object:
{"reply": "short answer for the person", "actions": [{"tool": "create_ticket|split_ticket|dispatch|cancel|inspect|search|recall|remember|forget", "args": {...}}]}
Use an empty actions list when no action is needed.
Tools:
- search {"query": "words from a title, summary, code or message", "status": "optional ticket status", "limit": 5} (search the ticket directory across threads; returns compact entries with thread/related ticket codes that you can inspect next)
- inspect {"ticket": "SK-... or id"} (returns the ticket and its bounded context bundle)
- recall {"query": "words", "scope": "optional global|thread|ticket", "scope_id": "ticket code or thread id", "tag": "optional tag", "limit": 5} (read-only durable memory recall; use it when the person refers to past decisions or preferences, and follow any refs it returns with inspect/search)
- remember {"content": "fact, preference or decision", "scope": "global|thread|ticket", "scope_id": "required for thread/ticket", "key": "optional stable key to update", "tags": ["..."], "ttl_s": 0} (store a durable memory when the person asks you to remember something or confirms a lasting decision; omit ttl_s unless it should expire)
- forget {"id": "memory id"} (soft-delete one memory)
- create_ticket {"title": "...", "summary": "...", "acceptance": ["checkable criterion", ...], "scope": {"allow": ["src/**"], "deny": ["docs/**"]}, "execution": {"verify_command": "...", "task_timeout_ms": 480000, "verify_timeout_ms": 300000, "strict_tools": true}, "thread_key": "..."} (scope patterns are repo-relative paths the change must stay within or must not touch; execution overrides the node's verify command, timeouts and strict tool mode for this ticket; all of them are optional)
- split_ticket {"ticket": "SK-... or id (a staged ticket)", "parts": [{"title": "...", "summary": "...", "acceptance": ["..."], "scope": {...}, "execution": {...}}, ...]} (split a staged ticket that is too big into 2 to 8 smaller tickets; the original becomes split and every part is its own staged ticket with its own thread)
- dispatch {"ticket": "SK-... or id", "repo_target": "..."}
- cancel {"ticket": "SK-... or id"}
"""

MODEL_TICK_INTERVAL = 30.0
# A failed dispatch is not retried at once, and not forever: after the backoff the
# proactive loop may try again, up to MAX_AUTO_RETRIES failed dispatches per ticket.
RETRY_BACKOFF_S = 300.0
MAX_AUTO_RETRIES = 3
MAX_SPLIT_PARTS = 8

PROACTIVE_INSTRUCTION = """\
This is a proactive tick, not a chat turn. No person is waiting for a reply, so the
"reply" field is only an internal note. Only the dispatch and cancel tools are allowed
here; do not create tickets.
"""

INTAKE_SYSTEM = """You are Skein's Router performing semantic intake on a batch of inbound
events that already passed the deterministic admission rules. You do not run shell
commands, edit files, open pull requests, or merge. For each event decide whether it should
become a ticket, be recorded as evidence only, or be ignored as noise.

Reply with one JSON object:
{"decisions": [{"trigger": "<trigger id>", "action": "ticket|record|ignore", "reason": "short reason", "title": "...", "summary": "...", "acceptance": ["checkable criterion", ...], "scope": {"allow": ["src/**"], "deny": ["docs/**"]}, "execution": {"verify_command": "...", "task_timeout_ms": 480000, "verify_timeout_ms": 300000, "strict_tools": true}}]}
Include exactly one decision for every trigger id in the batch.
- ticket: an actionable software change with a clear deliverable. Write a concise title
  (<=120 chars), a factual summary, and checkable acceptance criteria. Add scope or
  execution overrides only when the event specifies them or they are clearly implied; omit
  any optional key you cannot justify (token_budget must be >= 10000 if present).
- record: keep as evidence or an ambiguous note without opening work.
- ignore: noise, spam, duplicates, or nothing actionable.
Do not invent facts that are not in the event. Keep the event's language. Reply with JSON
only.
"""

INTAKE_SESSION = "intake"
NO_REPLY = "I do not have a reply."
_TICKET_CODE = re.compile(r"\bSK-[A-Z0-9]{4,16}\b", re.IGNORECASE)


def _mentioned_tickets(message: str) -> list[str]:
    seen: list[str] = []
    for code in _TICKET_CODE.findall(message or ""):
        code = code.upper()
        if code not in seen:
            seen.append(code)
    return seen[:4]


def inspect_reply(items: list[dict]) -> str:
    """A status answer built from inspect/search results, for when the model gives none."""
    lines = []
    for item in items:
        if item.get("tool") == "search":
            results = item.get("results") or []
            if not results:
                lines.append(f"No tickets match {item.get('query', '')!r}.")
            for row in results[:5]:
                lines.append(
                    f"{row.get('code')} — {row.get('title')}. Status: {row.get('status')}."
                )
            continue
        if item.get("tool") == "recall":
            memories = item.get("memories") or []
            if not memories:
                lines.append(f"No memories match {item.get('query', '')!r}.")
            for row in memories[:5]:
                scope = str(row.get("scope") or "global")
                where = scope + (f":{row['scope_id']}" if row.get("scope_id") else "")
                lines.append(
                    f"[{where}] {row.get('snippet') or row.get('content', '')}"
                )
            continue
        ticket = item.get("ticket") or {}
        bundle = item.get("context") or {}
        line = (
            f"{ticket.get('code')} — {ticket.get('title')}."
            f" Status: {ticket.get('status')}."
        )
        for piece in bundle.get("slices", []):
            if piece.get("kind") == "delivery":
                line += " " + str(piece.get("text") or "")[:300]
                break
        lines.append(line)
    return "\n".join(lines)


def tool_call(action: dict) -> tuple[str, dict]:
    """The name and arguments of a model-chosen action.

    Not every model nests the arguments under ``args``; a flat object is accepted too,
    so a tool call is executed as the model meant it instead of failing on its shape.
    """
    name = str(action.get("tool") or action.get("name") or "")
    args = action.get("args") if isinstance(action.get("args"), dict) else None
    if args is None:
        args = {
            key: value
            for key, value in action.items()
            if key not in ("tool", "name", "args", "confidence")
        }
    return name, args


def outcome_reply(executed: list[dict], header: str = "Not every action completed:") -> str:
    """A deterministic report of the actions that ran and the ones that failed."""
    lines = []
    for item in executed:
        name = str(item.get("tool") or "unknown")
        if item.get("error"):
            lines.append(f"[failed] {name}: {item['error']}")
            continue
        detail = ", ".join(
            f"{key}={value}"
            for key, value in item.items()
            if key not in ("tool", "error") and not isinstance(value, (dict, list))
        )
        lines.append(f"[done] {name}" + (f" ({detail})" if detail else ""))
    return header + "\n" + "\n".join(lines)


class Router:
    def __init__(
        self,
        conn: sqlite3.Connection,
        hub: ChannelHub,
        model_client: ChatModel | None = None,
        model: str = "",
        mode: str = "off",
        max_batch: int = 8,
        max_per_source_per_day: int = 50,
        max_active: int = 20,
        min_confidence: float = 0.0,
        rules_chat: str = "legacy",
        decision_stale: float = 600.0,
        intake: bool = False,
        notifier: Any | None = None,
    ) -> None:
        self._conn = conn
        self._hub = hub
        self._model_client = model_client
        self._model = model
        self._mode = (mode or "off").strip().lower()
        self._max_batch = max(1, min(max_batch, 32))
        self._max_per_source_per_day = max(0, max_per_source_per_day)
        self._max_active = max(0, max_active)
        self._min_confidence = max(0.0, min(float(min_confidence or 0), 1.0))
        self._rules_chat = (rules_chat or "legacy").strip().lower()
        self._decision_stale = max(1.0, float(decision_stale or 600.0))
        self._intake = bool(intake)
        self._notifier = notifier
        self._last_model_tick = 0.0
        self._last_intake_error = 0.0
        self._job_tasks: dict[str, asyncio.Task] = {}

    def _model_ready(self) -> bool:
        return self._model_client is not None and bool(self._model)

    # ---------------- chat ----------------

    async def chat(
        self,
        principal: Any,
        session_id: str,
        message: str,
        client_message_id: str = "",
    ) -> dict:
        session_id = (session_id or "primary").strip()[:64] or "primary"
        client_message_id = (client_message_id or "").strip()[:64]
        self._ensure_session(session_id)

        # Idempotent replay: the same client_message_id returns the recorded outcome.
        if client_message_id:
            prior = routing.find_turn_by_client_message(
                self._conn, session_id, client_message_id
            )
            if prior is not None:
                return {
                    "reply": self._turn_reply(session_id, prior),
                    "actions": prior["tool_calls"],
                    "tools": [
                        str(item.get("tool"))
                        for item in prior["tool_calls"]
                        if isinstance(item, dict)
                    ],
                    "decisions": routing.decisions(
                        self._conn, session_id=session_id, limit=50
                    ),
                    "replayed": True,
                    "turn_state": str(prior["state"]),
                }

        # One turn at a time per session; the partial unique index enforces it too.
        running = self._conn.execute(
            "SELECT id FROM router_turns WHERE session_id = ? AND state = 'running'",
            (session_id,),
        ).fetchone()
        if running is not None:
            return {
                "reply": "A turn is still running for this session; try again shortly.",
                "actions": [],
                "tools": [],
                "decisions": [],
                "replayed": False,
                "busy": True,
            }

        # Deterministic commands resolve before any model call, in every mode.
        # The slash is what makes a message a command: plain prose like
        # "dispatch it" stays with the model.
        command = (
            routing.parse_command(message)
            if message.lstrip().startswith("/")
            else {"kind": None}
        )
        if command["kind"] is not None:
            return await self._command_turn(
                principal, session_id, message, command, client_message_id
            )

        self._save(session_id, "user", message)
        rules_model_chat = (
            self._mode == "rules" and self._rules_chat == "legacy" and self._model_ready()
        )
        use_model = (self._mode == "model" and self._model_ready()) or rules_model_chat
        if not use_model:
            if self._mode == "rules" and self._rules_chat == "deterministic":
                reply = COMMAND_HELP
            else:
                reply = self._offline_reply(self._state_context())
            self._save(session_id, "assistant", reply)
            return {
                "reply": reply,
                "actions": [],
                "tools": [],
                "decisions": [],
                "replayed": False,
            }

        turn_id = db.new_id()
        started = time.monotonic()
        self._record_turn(
            turn_id, session_id, "running", 0, [], [], self._model, 0, 0, 0,
            client_message_id=client_message_id,
        )
        history = self._history(session_id, limit=20)
        state = self._state_context()
        messages = [
            {
                "role": "system",
                "content": SYSTEM + "\n\nCurrent state:\n" + json.dumps(state, ensure_ascii=False),
            },
            *history,
        ]
        try:
            result = await self._model_client.complete(self._model, messages)
            prompt_tokens = result.prompt_tokens
            completion_tokens = result.completion_tokens
            if not str(result.content or "").strip():
                # A reasoning model can spend its whole budget thinking and return no
                # answer; one retry is cheaper than leaving the person without one.
                result = await self._model_client.complete(self._model, messages)
                prompt_tokens += result.prompt_tokens
                completion_tokens += result.completion_tokens
            parsed = parse_json_object(result.content) or {}
            raw_reply = str(result.content or "").strip()
            reply = str(parsed.get("reply") or "").strip()
            if not reply:
                # Not every model answers in the JSON envelope; plain prose is still an answer.
                reply = raw_reply if raw_reply and not raw_reply.startswith("{") else NO_REPLY
            actions = parsed.get("actions")
            actions = actions if isinstance(actions, list) else []
            executed: list[dict] = []
            decisions: list[dict] = []
            created: dict[str, str] = {}

            async def execute_actions(raw_actions: list, *, read_only: bool = False) -> None:
                for action in raw_actions[:4]:
                    if not isinstance(action, dict):
                        continue
                    name, _args = tool_call(action)
                    if read_only and name not in ("inspect", "search", "recall"):
                        continue
                    item, decision = await self._recorded_execute(
                        action, principal, turn_id, session_id, message, created=created
                    )
                    executed.append(item)
                    if decision is not None:
                        decisions.append(decision)
                    if item.get("tool") == "create_ticket" and item.get("ticket_id"):
                        created[str(item.get("thread_key") or "")] = str(item["ticket_id"])
                        created[str(item["ticket_id"])] = str(item["ticket_id"])

            await execute_actions(actions)
            # A ticket named in the message is inspected even when the model did not
            # choose to, so a status question never depends on the model's tool choice.
            inspected = {
                str((item.get("ticket") or {}).get("code") or "").upper()
                for item in executed
                if item.get("tool") == "inspect" and not item.get("error")
            }
            for code in _mentioned_tickets(message):
                if code in inspected:
                    continue
                await execute_actions([{"tool": "inspect", "args": {"ticket": code}}])
            # A failed action must not be reported as done: the model's prose is dropped
            # and the turn answers with what actually happened.
            failed = any(item.get("error") for item in executed)
            if failed:
                reply = outcome_reply(executed)
            read_results = [
                item
                for item in executed
                if item.get("tool") in ("inspect", "search", "recall")
                and not item.get("error")
            ]
            latest_read_results = read_results
            if read_results and not failed:
                # Feed read-only tool results back to the model; it may chain other
                # read-only lookups (search → inspect) before answering. Side-effecting
                # actions from a follow-up round are not executed.
                conversation = [
                    *messages,
                    {"role": "assistant", "content": result.content},
                    {
                        "role": "user",
                        "content": "Tool results:\n"
                        + json.dumps(read_results, ensure_ascii=False),
                    },
                ]
                for _round in range(2):
                    try:
                        followup = await self._model_client.complete(
                            self._model, conversation
                        )
                    except ModelError:
                        log.warning("router tool follow-up failed; keeping the first reply")
                        break
                    prompt_tokens += followup.prompt_tokens
                    completion_tokens += followup.completion_tokens
                    followup_parsed = parse_json_object(followup.content) or {}
                    followup_reply = str(followup_parsed.get("reply") or "").strip()
                    if followup_reply:
                        reply = followup_reply
                    followup_actions = followup_parsed.get("actions")
                    followup_actions = (
                        followup_actions if isinstance(followup_actions, list) else []
                    )
                    read_actions = [
                        action
                        for action in followup_actions
                        if isinstance(action, dict)
                        and tool_call(action)[0] in ("inspect", "search", "recall")
                    ]
                    if not read_actions:
                        break
                    before = len(executed)
                    await execute_actions(read_actions, read_only=True)
                    new_results = [
                        item
                        for item in executed[before:]
                        if item.get("tool") in ("inspect", "search", "recall")
                        and not item.get("error")
                    ]
                    if not new_results:
                        break
                    latest_read_results = new_results
                    conversation.extend(
                        [
                            {"role": "assistant", "content": followup.content},
                            {
                                "role": "user",
                                "content": "Tool results:\n"
                                + json.dumps(new_results, ensure_ascii=False),
                            },
                        ]
                    )
            if latest_read_results and not failed and reply == NO_REPLY:
                reply = inspect_reply(latest_read_results)
            # The model writes its prose before the actions run, so it can cite a ticket
            # that was not the one acted on. The record of what changed is appended verbatim.
            if not failed and any(
                item.get("tool") in ("create_ticket", "split_ticket", "dispatch", "cancel")
                and not item.get("error")
                for item in executed
            ):
                reply = reply.rstrip() + "\n\n" + outcome_reply(executed, header="Actions taken:")
            self._save(session_id, "assistant", reply)
            routing.resolve_pending(
                self._conn,
                replay_key=f"model_unavailable:{session_id}",
                note="model call succeeded",
            )
            self._finish_turn(
                turn_id,
                session_id,
                "done",
                executed,
                self._model,
                prompt_tokens,
                completion_tokens,
                int((time.monotonic() - started) * 1000),
            )
            return {
                "reply": reply,
                "actions": executed,
                "tools": [a.get("tool") for a in executed],
                "decisions": decisions,
                "replayed": False,
            }
        except ModelError as exc:
            parked = routing.record_decision(
                self._conn,
                action="reply",
                scope="chat",
                session_id=session_id,
                turn_id=turn_id,
                state="pending_human",
                replay_key=f"model_unavailable:{session_id}",
                reason="model_unavailable",
                mode=self._mode,
                input_text=message,
            )
            self._save(session_id, "assistant", "The model gateway failed. Try again.")
            self._finish_turn(
                turn_id,
                session_id,
                "failed",
                [],
                self._model,
                0,
                0,
                int((time.monotonic() - started) * 1000),
                str(exc),
            )
            return {
                "reply": "The model gateway failed. Try again.",
                "actions": [],
                "tools": [],
                "decisions": [] if parked["duplicate"] else [parked["decision"]],
                "replayed": False,
                "degraded": True,
            }

    async def _recorded_execute(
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
            recorded = routing.record_decision(
                self._conn,
                action=name or "unknown",
                state="pending_human",
                replay_key=f"low_confidence:{session_id}:{ref or name}",
                reason="below_min_confidence",
                **common,
            )
            return (
                {"tool": name, "error": "parked for a person: low confidence", "args": args},
                None if recorded["duplicate"] else recorded["decision"],
            )
        # In a conversation the model may name any staged ticket it has seen. Acting on
        # one the person did not name (and this turn did not create) would start work
        # nobody asked for, so that choice waits for an explicit confirmation. An
        # explicit command such as /dispatch all confirms every staged ticket itself.
        if (
            not confirmed
            and scope == "chat"
            and name in ("dispatch", "cancel", "split_ticket")
            and ticket is not None
            and not (
                str(ticket["code"]).upper() in _mentioned_tickets(input_text)
                or str(ticket["id"]) in (created or {}).values()
            )
        ):
            recorded = routing.record_decision(
                self._conn,
                action=name,
                state="pending_human",
                replay_key=f"{name}_confirm:{ticket['id']}",
                reason="ticket_not_named",
                **common,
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
        item = await self._execute(action, principal)
        routing.finish_decision(
            self._conn,
            str(recorded["decision"]["id"]),
            state="failed" if item.get("error") else "done",
            validation_error=str(item.get("error") or ""),
            result=item,
        )
        finished = routing.get_decision(self._conn, str(recorded["decision"]["id"]))
        if not item.get("error") and ticket is not None and name in (
            "dispatch",
            "cancel",
            "split_ticket",
        ):
            # The action a parked confirmation or a failure hold asked for has happened.
            keys = [f"{name}_confirm:{ticket['id']}"]
            if name in ("dispatch", "cancel"):
                keys.append(f"dispatch_blocked:{ticket['id']}")
            for key in keys:
                routing.resolve_pending(self._conn, replay_key=key, note="ticket acted on")
        return item, finished if finished is not None else recorded["decision"]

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
        self._record_turn(
            turn_id, session_id, "running", 0, [], [], "", 0, 0, 0,
            client_message_id=client_message_id,
        )
        self._save(session_id, "user", message)
        kind = str(command["kind"])
        decisions: list[dict] = []
        actions: list[dict] = []
        if kind == "status":
            reply = self._status_reply()
        elif kind == "pending":
            rows = routing.decisions(self._conn, state="pending_human", limit=20)
            reply = self._pending_reply(rows)
        elif kind == "ticket":
            reply = self._ticket_reply(str(command.get("ref") or ""))
        elif kind == "dispatch_all":
            reply, actions, decisions = await self._dispatch_all(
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
            item, decision = await self._recorded_execute(
                action, principal, turn_id, session_id, message
            )
            actions.append(item)
            if decision is not None:
                decisions.append(decision)
            reply = f"{kind} {ref}: " + (
                str(item.get("error") or "ok")
                if item.get("error")
                else self._action_summary(item)
            )
        else:  # help
            reply = COMMAND_HELP
        self._save(session_id, "assistant", reply)
        self._finish_turn(
            turn_id, session_id, "done", actions, "deterministic", 0, 0, 0
        )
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
            targets = self._hub.available_repo_targets()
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
        rows = self._conn.execute(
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
            if self._max_active and self._active_dispatches() >= self._max_active:
                problems.append(f"{code}: active_cap")
                continue
            action = {
                "tool": "dispatch",
                "args": {"ticket": code, "repo_target": target},
            }
            item, decision = await self._recorded_execute(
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
        state = self._state_context()
        tickets = ", ".join(f"{k}={v}" for k, v in sorted(state["tickets"].items())) or "none"
        targets = ", ".join(state["repo_targets"]) or "none"
        pending = routing.pending_count(self._conn)
        return (
            f"Tickets: {tickets}. Online repository targets: {targets}."
            f" Pending decisions: {pending}. Router mode: {self.state()['effective_mode']}."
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
        ticket = store.ticket_ref(self._conn, ref)
        if ticket is None:
            return f"No ticket matches {ref}."
        candidate = store.current_candidate(self._conn, str(ticket["id"]))
        head = str(candidate["head_sha"] or "")[:10] if candidate is not None else ""
        return (
            f"{ticket['code']} — {ticket['title']}. Status: {ticket['status']}."
            + (f" Candidate head: {head}." if head else "")
        )

    def _turn_reply(self, session_id: str, turn: dict) -> str:
        row = self._conn.execute(
            "SELECT content FROM router_messages"
            " WHERE session_id = ? AND role = 'assistant' AND created_at >= ?"
            " ORDER BY rowid LIMIT 1",
            (session_id, float(turn["started_at"])),
        ).fetchone()
        return str(row["content"]) if row is not None else "(recorded turn has no reply)"

    async def _execute(self, action: dict, principal: Any) -> dict:
        name, args = tool_call(action)
        try:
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

    # ---------------- proactive loop ----------------

    def paused(self) -> bool:
        row = self._conn.execute(
            "SELECT value FROM kv WHERE key = ?", (PAUSED_KEY,)
        ).fetchone()
        return bool(row and row["value"] == "1")

    def set_paused(self, paused: bool, actor: str = "human") -> None:
        self._conn.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (PAUSED_KEY, "1" if paused else "0"),
        )
        db.record_audit(
            self._conn, actor, "router.pause" if paused else "router.resume", {}
        )

    def _blocked_state(self) -> dict:
        row = self._conn.execute(
            "SELECT value FROM kv WHERE key = ?", (BLOCKED_KEY,)
        ).fetchone()
        return db.json_object(row["value"]) if row else {}

    def state(self) -> dict:
        blocked = self._blocked_state()
        model_ready = self._mode == "model" and self._model_ready()
        if self._mode == "off":
            effective, degraded = "off", ""
        elif self._mode == "rules" or model_ready:
            effective, degraded = self._mode, ""
        else:
            # A model-mode router without a usable gateway falls back to rules.
            effective, degraded = "rules", "model_unavailable"
        last_error = self._conn.execute(
            "SELECT error FROM router_turns WHERE state = 'failed' AND error != ''"
            " ORDER BY started_at DESC, rowid DESC LIMIT 1"
        ).fetchone()
        recorded_triggers = self._conn.execute(
            "SELECT COUNT(*) FROM triggers WHERE state = 'recorded'"
        ).fetchone()[0]
        return {
            "mode": self._mode,
            "effective_mode": effective,
            "degraded_reason": degraded,
            "rules_chat": self._rules_chat if self._mode == "rules" else "",
            "last_model_error": str(last_error["error"])[:300] if last_error else "",
            "pending_decisions": routing.pending_count(self._conn),
            "recorded_triggers": int(recorded_triggers),
            "paused": self.paused(),
            "max_per_source_per_day": self._max_per_source_per_day,
            "max_active": self._max_active,
            "max_batch": self._max_batch,
            "active_dispatches": self._active_dispatches(),
            "blocked": blocked,
        }

    def _active_dispatches(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM dispatches"
            " WHERE state IN ('pending', 'created', 'dispatched')"
        ).fetchone()
        return int(row[0])

    def _dispatched_today(self, source: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM dispatches AS d"
            " JOIN tickets AS t ON t.id = d.ticket_id"
            " WHERE t.source = ? AND d.created_at >= ?",
            (source, time.time() - 86400),
        ).fetchone()
        return int(row[0])

    def _block(self, source: str, reason: str) -> None:
        now = time.time()
        previous = self._blocked_state()
        if (
            previous.get("source") == source
            and previous.get("reason") == reason
            and now - float(previous.get("at") or 0) < 60
        ):
            return
        payload = {"source": source, "reason": reason, "at": now}
        self._conn.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (BLOCKED_KEY, json.dumps(payload, ensure_ascii=False)),
        )
        db.record_audit(self._conn, "router", "router.blocked", payload)

    async def run_forever(self) -> None:
        if self._mode == "off":
            return
        log.info("router loop started (mode=%s)", self._mode)
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("router tick failed")
            await asyncio.sleep(2.0)

    async def tick(self) -> list[dict]:
        """Run one proactive step over the staged tickets.

        In ``rules`` mode a staged ticket is dispatched only when exactly one repository
        target is online; the Router never guesses between multiple targets and leaves
        that decision to a person or the next Router turn. In ``model`` mode one
        throttled model call chooses the actions. A persisted pause and the global
        active budget are checked before every dispatch.
        """
        if self.paused():
            self._release_resolved_holds()
            return []
        intake_results: list[dict] = []
        if self._intake and self._mode == "model":
            intake_results = await self._intake_tick()
        if self._mode == "model" and self._model_ready():
            return [*intake_results, *await self._model_tick()]
        return [*intake_results, *await self._rules_tick()]

    async def _rules_tick(self) -> list[dict]:
        targets = self._hub.available_repo_targets()
        if len(targets) != 1:
            # Zero or several targets is a person's decision, not a guess. One
            # deduplicated pending decision says so, and it clears when the
            # target situation recovers.
            reason = "no_repo_target" if not targets else "multiple_repo_targets"
            routing.record_decision(
                self._conn,
                action="ask_human",
                scope="tick",
                state="pending_human",
                replay_key=f"ask_human:{reason}",
                reason=reason,
                refs=list(targets),
                mode="rules",
            )
            return []
        routing.resolve_pending(
            self._conn, replay_key="ask_human:no_repo_target", note="repo target online"
        )
        routing.resolve_pending(
            self._conn,
            replay_key="ask_human:multiple_repo_targets",
            note="repo target unique",
        )
        active = self._active_dispatches()
        if self._max_active and active >= self._max_active:
            self._block("*", "active_cap")
            return []
        # Sources over their daily budget are excluded before the batch limit, so
        # they never consume a slot another ticket could have used.
        blocked_sources: list[str] = []
        for row in self._conn.execute(
            "SELECT DISTINCT source FROM tickets"
            " WHERE status = 'staged' AND source != 'watchdog'"
        ).fetchall():
            source = str(row["source"])
            if (
                self._max_per_source_per_day
                and self._dispatched_today(source) >= self._max_per_source_per_day
            ):
                self._block(source, "source_daily_cap")
                blocked_sources.append(source)
        self._ensure_session("primary")
        rows = self._auto_dispatch_candidates(blocked_sources)
        dispatched: list[dict] = []
        for row in rows:
            if self._max_active and active >= self._max_active:
                self._block("*", "active_cap")
                break
            result = await self._hub.dispatch_ticket(str(row["id"]), targets[0])
            if result.get("ok"):
                active += 1
                self._save("primary", "assistant", f"Dispatched {row['code']} to {targets[0]}.")
                dispatched.append({"ticket": row["code"], **result})
        if dispatched:
            self._record_turn(
                db.new_id(),
                "primary",
                "done",
                len(dispatched),
                [],
                dispatched,
                "rules",
                0,
                0,
                0,
            )
        return dispatched

    @staticmethod
    def _parse_intake_decisions(content: str) -> dict[str, dict]:
        raw = (content or "").strip()
        items: object = None
        parsed = parse_json_object(raw)
        if isinstance(parsed, dict):
            items = parsed.get("decisions")
            if items is None:
                items = parsed.get("actions")
        if not isinstance(items, list):
            try:
                direct = json.loads(raw)
            except ValueError:
                direct = None
            if isinstance(direct, list):
                items = direct
            elif isinstance(direct, dict) and isinstance(direct.get("decisions"), list):
                items = direct["decisions"]
            else:
                items = None
        decisions: dict[str, dict] = {}
        for item in items or []:
            if not isinstance(item, dict):
                continue
            ref = str(
                item.get("trigger") or item.get("trigger_id") or item.get("id") or ""
            ).strip()
            if ref and ref not in decisions:
                decisions[ref] = item
        return decisions

    async def _intake_tick(self) -> list[dict]:
        """Semantic slow path: one model call decides a batch of queued triggers."""
        if not self._intake or self._mode != "model" or not self._model_ready():
            return []
        now = time.monotonic()
        if (
            self._last_intake_error
            and now - self._last_intake_error < MODEL_TICK_INTERVAL
        ):
            return []
        rows = self._conn.execute(
            "SELECT * FROM triggers WHERE state = 'queued'"
            " ORDER BY created_at, rowid LIMIT ?",
            (self._max_batch,),
        ).fetchall()
        if not rows:
            return []
        batch = [
            {
                "trigger": str(row["id"]),
                "source": str(row["source"] or ""),
                "event_type": str(row["event_type"] or ""),
                "actor": str(row["actor"] or ""),
                "title": triggers.trigger_title(row),
                "text": str(row["text"] or "")[:2000],
                "created_at": row["created_at"],
            }
            for row in rows
        ]
        messages = [
            {"role": "system", "content": INTAKE_SYSTEM},
            {
                "role": "user",
                "content": "Inbound events:\n"
                + json.dumps({"triggers": batch}, ensure_ascii=False),
            },
        ]
        self._ensure_session(INTAKE_SESSION)
        turn_id = db.new_id()
        batch_id = "in-" + db.new_id()[:12]
        trigger_ids = [str(row["id"]) for row in rows]
        self._record_turn(
            turn_id,
            INTAKE_SESSION,
            "running",
            len(rows),
            trigger_ids,
            [],
            self._model,
            0,
            0,
            0,
        )
        started = time.monotonic()
        try:
            result = await self._model_client.complete(self._model, messages)
            prompt_tokens = result.prompt_tokens
            completion_tokens = result.completion_tokens
            if not str(result.content or "").strip():
                result = await self._model_client.complete(self._model, messages)
                prompt_tokens += result.prompt_tokens
                completion_tokens += result.completion_tokens
            by_id = self._parse_intake_decisions(result.content)
            executed: list[dict] = []
            for row in rows:
                trigger_id = str(row["id"])
                decision = by_id.get(trigger_id) or {}
                action = str(decision.get("action") or "").strip().lower()
                validation_error = ""
                if action not in ("ticket", "record", "ignore"):
                    action = "ticket"
                    validation_error = "invalid_model_decision"
                raw_execution = decision.get("execution") if action == "ticket" else None
                if isinstance(raw_execution, dict):
                    raw_execution = {
                        key: value
                        for key, value in raw_execution.items()
                        if value not in (None, "", 0)
                    }
                try:
                    resolved = triggers.resolve_queued_trigger(
                        self._conn,
                        trigger_id,
                        action=action,
                        title=str(decision.get("title") or ""),
                        summary=str(decision.get("summary") or ""),
                        acceptance=(
                            decision.get("acceptance") if action == "ticket" else None
                        ),
                        scope=decision.get("scope") if action == "ticket" else None,
                        execution=raw_execution if action == "ticket" else None,
                        reason=str(decision.get("reason") or ""),
                        batch_id=batch_id,
                        actor="router",
                        mode=self._mode,
                        model=self._model,
                        validation_error=validation_error,
                    )
                except Exception as exc:  # noqa: BLE001
                    log.exception("router intake failed for %s", trigger_id)
                    resolved = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}
                if not resolved.get("ok"):
                    if resolved.get("reason") != "not_queued":
                        executed.append(
                            {
                                "tool": "intake",
                                "trigger_id": trigger_id,
                                "action": action,
                                "error": str(resolved.get("reason") or "failed"),
                            }
                        )
                    continue
                delivered = False
                if resolved.get("deliver"):
                    try:
                        delivery = await self._hub.deliver(trigger_id)
                        delivered = not bool(getattr(delivery, "retryable", False))
                    except Exception as exc:  # noqa: BLE001
                        log.warning(
                            "router intake delivery failed for %s: %s", trigger_id, exc
                        )
                item = {
                    "tool": "intake",
                    "trigger_id": trigger_id,
                    "action": action,
                    "state": resolved.get("state"),
                    "ticket_id": resolved.get("ticket_id", ""),
                    "ticket_code": resolved.get("ticket_code", ""),
                    "reason": resolved.get("reason", ""),
                    "delivered": delivered,
                }
                if resolved.get("field_errors"):
                    item["field_errors"] = resolved["field_errors"]
                if (
                    resolved.get("reason") == "router_ticket"
                    and resolved.get("ticket_id")
                    and self._notifier is not None
                ):
                    try:
                        self._notifier.queue_ticket_reply(
                            str(resolved["ticket_id"]), "ticket.received"
                        )
                    except Exception as exc:  # noqa: BLE001
                        log.warning(
                            "router intake reply failed for %s: %s",
                            resolved["ticket_id"],
                            exc,
                        )
                executed.append(item)
            routing.resolve_pending(
                self._conn,
                replay_key="model_unavailable:intake",
                note="intake model call succeeded",
            )
            self._last_intake_error = 0.0
            self._finish_turn(
                turn_id,
                INTAKE_SESSION,
                "done",
                executed,
                self._model,
                prompt_tokens,
                completion_tokens,
                int((time.monotonic() - started) * 1000),
            )
            return executed
        except ModelError as exc:
            self._last_intake_error = time.monotonic()
            routing.record_decision(
                self._conn,
                action="intake",
                scope="tick",
                state="pending_human",
                replay_key="model_unavailable:intake",
                reason="model_unavailable",
                mode=self._mode,
                refs=trigger_ids,
            )
            self._finish_turn(
                turn_id,
                INTAKE_SESSION,
                "failed",
                [],
                self._model,
                0,
                0,
                int((time.monotonic() - started) * 1000),
                str(exc),
            )
            return []
        except Exception as exc:
            self._finish_turn(
                turn_id,
                INTAKE_SESSION,
                "failed",
                [],
                self._model,
                0,
                0,
                int((time.monotonic() - started) * 1000),
                str(exc),
            )
            raise

    async def _model_tick(self) -> list[dict]:
        """One throttled model call that chooses actions for the staged tickets."""
        now = time.monotonic()
        if self._last_model_tick and now - self._last_model_tick < MODEL_TICK_INTERVAL:
            return []
        active = self._active_dispatches()
        if self._max_active and active >= self._max_active:
            self._block("*", "active_cap")
            return []
        blocked_sources: list[str] = []
        for row in self._conn.execute(
            "SELECT DISTINCT source FROM tickets"
            " WHERE status = 'staged' AND source != 'watchdog'"
        ).fetchall():
            source = str(row["source"])
            if (
                self._max_per_source_per_day
                and self._dispatched_today(source) >= self._max_per_source_per_day
            ):
                self._block(source, "source_daily_cap")
                blocked_sources.append(source)
        staged = [
            {
                "id": str(row["id"]),
                "code": str(row["code"]),
                "title": str(row["title"]),
                "source": str(row["source"]),
            }
            for row in self._auto_dispatch_candidates(blocked_sources)
        ]
        if not staged:
            return []
        messages = [
            {
                "role": "system",
                "content": SYSTEM + "\n\n" + PROACTIVE_INSTRUCTION,
            },
            {
                "role": "user",
                "content": (
                    "Current state:\n"
                    + json.dumps(self._state_context(), ensure_ascii=False)
                    + "\n\nStaged tickets:\n"
                    + json.dumps(staged, ensure_ascii=False)
                ),
            },
        ]
        self._last_model_tick = time.monotonic()
        self._ensure_session("primary")
        turn_id = db.new_id()
        self._record_turn(turn_id, "primary", "running", len(staged), [], [], self._model, 0, 0, 0)
        started = time.monotonic()
        try:
            result = await self._model_client.complete(self._model, messages)
            parsed = parse_json_object(result.content) or {}
            actions = parsed.get("actions")
            actions = actions if isinstance(actions, list) else []
            # A proactive tick may only move existing work. Do not let the model
            # create tickets or inspect arbitrary state outside this contract.
            allowed = {"dispatch", "cancel"}
            candidates = [
                action
                for action in actions[:4]
                if isinstance(action, dict)
                and str(action.get("tool") or action.get("name") or "") in allowed
            ]
            batch_ids = {str(row["id"]) for row in staged} | {
                str(row["code"]) for row in staged
            }
            executed: list[dict] = []
            dispatched: list[dict] = []
            for action in candidates:
                name, args = tool_call(action)
                ref = str(args.get("ticket") or "")
                if name == "dispatch":
                    ticket = store.ticket_ref(self._conn, ref)
                    if ticket is not None:
                        source = str(ticket["source"])
                        if (
                            self._max_per_source_per_day
                            and self._dispatched_today(source)
                            >= self._max_per_source_per_day
                        ):
                            self._block(source, "source_daily_cap")
                            continue
                    if self._max_active and self._active_dispatches() >= self._max_active:
                        self._block("*", "active_cap")
                        continue
                item, _decision = await self._recorded_execute(
                    action, None, turn_id, "primary", "", batch=batch_ids, scope="tick"
                )
                executed.append(item)
                if name == "dispatch" and not item.get("error"):
                    payload = {key: value for key, value in item.items() if key != "tool"}
                    dispatched.append({"ticket": ref, **payload})
            routing.resolve_pending(
                self._conn, replay_key="model_unavailable:tick", note="model tick succeeded"
            )
            self._finish_turn(
                turn_id,
                "primary",
                "done",
                executed,
                self._model,
                result.prompt_tokens,
                result.completion_tokens,
                int((time.monotonic() - started) * 1000),
            )
            return dispatched
        except ModelError as exc:
            routing.record_decision(
                self._conn,
                action="tick",
                scope="tick",
                state="pending_human",
                replay_key="model_unavailable:tick",
                reason="model_unavailable",
                mode=self._mode,
                input_text=json.dumps(
                    [{"id": str(row["id"]), "code": str(row["code"])} for row in staged]
                ),
            )
            self._finish_turn(
                turn_id,
                "primary",
                "failed",
                [],
                self._model,
                0,
                0,
                int((time.monotonic() - started) * 1000),
                str(exc),
            )
            return []

    # ---------------- full-duplex chat jobs ----------------

    def submit_chat_job(
        self,
        principal: Any,
        session_id: str,
        message: str,
        client_message_id: str = "",
    ) -> dict:
        session_id = (session_id or "primary").strip()[:64] or "primary"
        client_message_id = (client_message_id or "").strip()[:64]
        self._ensure_session(session_id)
        payload = (
            dict(principal.as_dict())
            if hasattr(principal, "as_dict")
            else {
                "sub": str(getattr(principal, "sub", "") or ""),
                "name": str(getattr(principal, "name", "") or ""),
                "email": str(getattr(principal, "email", "") or ""),
                "role": getattr(principal, "role", None),
            }
        )
        payload["kind"] = str(getattr(principal, "kind", "session") or "session")
        payload["provider"] = str(getattr(principal, "provider", "") or "")
        job, created = chat_jobs.enqueue(
            self._conn,
            session_id,
            payload,
            message,
            client_message_id,
        )
        return {**job, "replayed": not created}

    def chat_job(self, job_id: str) -> dict | None:
        return chat_jobs.get(self._conn, job_id)

    def list_chat_jobs(self, *, session_id: str = "", limit: int = 50) -> list[dict]:
        return chat_jobs.list_jobs(
            self._conn, session_id=(session_id or "").strip()[:64], limit=limit
        )

    def cancel_chat_job(self, job_id: str) -> dict | None:
        job = chat_jobs.request_cancel(self._conn, job_id)
        if job is None:
            return None
        if job.get("state") == "running" or job.get("cancel_requested"):
            task = self._job_tasks.get(job_id)
            if task is not None and not task.done():
                task.cancel()
        return chat_jobs.get(self._conn, job_id) or job

    def _abort_running_turn(self, session_id: str) -> None:
        self._conn.execute(
            "UPDATE router_turns SET state = 'failed', error = 'cancelled', finished_at = ?"
            " WHERE session_id = ? AND state = 'running'",
            (time.time(), session_id),
        )

    @staticmethod
    def _principal_from_job(job: dict) -> Principal:
        data = db.json_object(job.get("principal"))
        groups = data.get("groups")
        return Principal(
            sub=str(data.get("sub") or "unknown"),
            name=str(data.get("name") or ""),
            email=str(data.get("email") or ""),
            picture=str(data.get("picture") or ""),
            groups=tuple(str(item) for item in groups)
            if isinstance(groups, list)
            else (),
            kind=str(data.get("kind") or "session"),
            role=str(data.get("role")) if data.get("role") is not None else None,
            provider=str(data.get("provider") or ""),
        )

    async def process_next_chat_job(self) -> bool:
        """Claim and run one queued chat job; returns False when the queue is idle."""
        job = chat_jobs.claim_next(self._conn)
        if job is None:
            return False
        job_id = job["id"]
        session_id = job["session_id"]
        try:
            principal = self._principal_from_job(job)
        except (TypeError, ValueError) as exc:
            chat_jobs.finish(
                self._conn, job_id, "failed", error=f"invalid principal: {exc}"
            )
            return True
        task = asyncio.create_task(
            self.chat(principal, session_id, job["message"], client_message_id="")
        )
        self._job_tasks[job_id] = task
        try:
            result = await task
        except asyncio.CancelledError:
            if not task.done():
                task.cancel()
            self._abort_running_turn(session_id)
            chat_jobs.mark_cancelled(self._conn, job_id)
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
            return True
        except Exception as exc:  # noqa: BLE001
            self._abort_running_turn(session_id)
            chat_jobs.finish(
                self._conn, job_id, "failed", error=f"{type(exc).__name__}: {exc}"
            )
            return True
        finally:
            self._job_tasks.pop(job_id, None)
        if result.get("busy"):
            chat_jobs.finish(self._conn, job_id, "failed", error="session_busy")
            return True
        actions = result.get("actions") if isinstance(result.get("actions"), list) else []
        tools = result.get("tools") if isinstance(result.get("tools"), list) else []
        chat_jobs.finish(
            self._conn,
            job_id,
            "done",
            reply=str(result.get("reply") or ""),
            actions=actions,
            tools=tools,
        )
        return True

    async def run_chat_queue(self) -> None:
        while True:
            try:
                processed = await self.process_next_chat_job()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("router chat queue failed")
                processed = False
            if not processed:
                await asyncio.sleep(1.0)

    # ---------------- storage ----------------

    def _ensure_session(self, session_id: str) -> None:
        now = time.time()
        self._conn.execute(
            "INSERT INTO router_sessions (id, summary, created_at, updated_at)"
            " VALUES (?, '', ?, ?) ON CONFLICT(id) DO UPDATE SET updated_at = excluded.updated_at",
            (session_id, now, now),
        )

    def _save(self, session_id: str, role: str, content: str) -> None:
        self._conn.execute(
            "INSERT INTO router_messages (id, session_id, role, content, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (db.new_id(), session_id, role, content[:16000], time.time()),
        )

    def _history(self, session_id: str, limit: int) -> list[dict]:
        rows = self._conn.execute(
            "SELECT role, content FROM router_messages WHERE session_id = ?"
            " ORDER BY rowid DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
        return [{"role": row["role"], "content": row["content"]} for row in reversed(rows)]

    def _record_turn(
        self,
        turn_id: str,
        session_id: str,
        state: str,
        batch_size: int,
        trigger_ids: list[str],
        tool_calls: list[dict],
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        latency_ms: int,
        error: str = "",
        client_message_id: str = "",
    ) -> None:
        now = time.time()
        self._conn.execute(
            "INSERT INTO router_turns"
            " (id, session_id, state, batch_size, trigger_ids, tool_calls, model,"
            "  prompt_tokens, completion_tokens, latency_ms, error, started_at,"
            "  finished_at, client_message_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                turn_id,
                session_id,
                state,
                batch_size,
                json.dumps(trigger_ids, ensure_ascii=False),
                json.dumps(tool_calls, ensure_ascii=False),
                model,
                prompt_tokens,
                completion_tokens,
                latency_ms,
                error,
                now,
                now if state != "running" else None,
                client_message_id,
            ),
        )

    def _finish_turn(
        self,
        turn_id: str,
        session_id: str,
        state: str,
        tool_calls: list[dict],
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        latency_ms: int,
        error: str = "",
    ) -> None:
        now = time.time()
        self._conn.execute(
            "UPDATE router_turns SET state = ?, tool_calls = ?, model = ?,"
            " prompt_tokens = ?, completion_tokens = ?, latency_ms = ?, error = ?,"
            " finished_at = ? WHERE id = ? AND session_id = ?",
            (
                state,
                json.dumps(tool_calls, ensure_ascii=False),
                model,
                prompt_tokens,
                completion_tokens,
                latency_ms,
                error,
                now,
                turn_id,
                session_id,
            ),
        )

    def sweep_stale(self, stale_s: float | None = None) -> list[str]:
        """Startup recovery: a turn left running by a crash must not block forever."""
        swept = routing.sweep_stale_turns(
            self._conn,
            stale_s=self._decision_stale if stale_s is None else stale_s,
        )
        if swept:
            log.warning("swept %d stale router turn(s) to failed", len(swept))
        return swept

    def _auto_dispatch_candidates(self, blocked_sources: list[str]) -> list[sqlite3.Row]:
        """Staged tickets the proactive loop may dispatch, oldest first.

        A ticket whose latest dispatch failed inside ``RETRY_BACKOFF_S`` waits for a later
        tick. After ``MAX_AUTO_RETRIES`` failed dispatches it is held for a person, and the
        hold is one deduplicated pending decision that clears once the ticket leaves
        ``staged``.
        """
        now = time.time()
        failures = {
            str(row["ticket_id"]): float(row["last"] or 0)
            for row in self._conn.execute(
                "SELECT ticket_id, COUNT(*) AS fails, MAX(updated_at) AS last"
                " FROM dispatches WHERE state = 'failed' GROUP BY ticket_id"
            )
        }
        held = [
            row
            for row in self._conn.execute(
                "SELECT id, code, title, source FROM tickets WHERE status = 'staged'"
            ).fetchall()
            if failures.get(str(row["id"])) is not None
            and self._failed_dispatches(str(row["id"])) >= MAX_AUTO_RETRIES
        ]
        for row in held:
            ticket_id = str(row["id"])
            last_failed = self._conn.execute(
                "SELECT id, detail FROM dispatches WHERE ticket_id = ? AND state = 'failed'"
                " ORDER BY updated_at DESC, rowid DESC LIMIT 1",
                (ticket_id,),
            ).fetchone()
            args = {
                "ticket": str(row["code"]),
                "failures": self._failed_dispatches(ticket_id),
                "last_error": (
                    str(last_failed["detail"] or "")[:300] if last_failed is not None else ""
                ),
                "last_dispatch_id": str(last_failed["id"]) if last_failed is not None else "",
            }
            replay_key = f"dispatch_blocked:{ticket_id}"
            recorded = routing.record_decision(
                self._conn,
                action="dispatch",
                scope="tick",
                args=args,
                state="pending_human",
                replay_key=replay_key,
                ticket_id=ticket_id,
                reason="repeated_dispatch_failures",
                refs=[ticket_id],
                mode=self._mode,
            )
            if recorded["duplicate"]:
                # Keep the held card current: a later manual retry may have failed since.
                self._conn.execute(
                    "UPDATE routing_decisions SET args = ?"
                    " WHERE replay_key = ? AND state = 'pending_human'",
                    (json.dumps(args, ensure_ascii=False), replay_key),
                )
        self._release_resolved_holds()
        rows: list[sqlite3.Row] = []
        for row in self._conn.execute(
            "SELECT id, code, title, source, status FROM tickets"
            " WHERE status = 'staged' AND source != 'watchdog'"
            " ORDER BY created_at"
        ).fetchall():
            ticket_id = str(row["id"])
            if ticket_id in {str(item["id"]) for item in held}:
                continue
            if str(row["source"]) in blocked_sources:
                continue
            last_failure = failures.get(ticket_id)
            if last_failure is not None and now - last_failure < RETRY_BACKOFF_S:
                continue
            rows.append(row)
            if len(rows) >= self._max_batch:
                break
        return rows

    def _failed_dispatches(self, ticket_id: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM dispatches WHERE ticket_id = ? AND state = 'failed'",
            (ticket_id,),
        ).fetchone()
        return int(row[0])

    def _release_resolved_holds(self) -> None:
        rows = self._conn.execute(
            "SELECT replay_key, ticket_id FROM routing_decisions"
            " WHERE state = 'pending_human' AND ("
            " replay_key LIKE 'dispatch_blocked:%'"
            " OR replay_key LIKE '%_confirm:%')"
        ).fetchall()
        for row in rows:
            key = str(row["replay_key"])
            ticket = store.ticket_ref(self._conn, str(row["ticket_id"]))
            status = str(ticket["status"]) if ticket is not None else ""
            if key.startswith("dispatch_blocked:"):
                stale = ticket is None or status != "staged"
                note = "ticket left staged"
            elif key.startswith(("dispatch_confirm:", "split_ticket_confirm:")):
                stale = ticket is None or status != "staged"
                note = "ticket left staged"
            elif key.startswith("cancel_confirm:"):
                stale = ticket is None or status not in ("staged", "assigned", "running")
                note = "ticket has no live dispatch"
            else:
                stale = False
                note = ""
            if stale:
                routing.resolve_pending(self._conn, replay_key=key, note=note)

    def _state_context(self) -> dict:
        statuses = {
            str(row["status"]): int(row["n"])
            for row in self._conn.execute(
                "SELECT status, COUNT(*) AS n FROM tickets GROUP BY status"
            )
        }
        recent = [
            dict(row)
            for row in self._conn.execute(
                "SELECT code, title, status FROM tickets ORDER BY updated_at DESC LIMIT 5"
            )
        ]
        nodes = [
            dict(row)
            for row in self._conn.execute(
                "SELECT id, name, status, repo_targets, capabilities FROM nodes ORDER BY id"
            )
        ]
        workers = {
            str(row["state"]): int(row["n"])
            for row in self._conn.execute(
                "SELECT state, COUNT(*) AS n FROM workers GROUP BY state"
            )
        }
        return {
            "tickets": statuses,
            "recent_tickets": recent,
            "nodes": nodes,
            "repo_targets": self._hub.available_repo_targets(),
            "workers": workers,
        }

    def _offline_reply(self, state: dict) -> str:
        tickets = ", ".join(f"{k}={v}" for k, v in sorted(state["tickets"].items())) or "none"
        targets = ", ".join(state["repo_targets"]) or "none"
        return (
            "No model is configured, so I can only report state. "
            f"Tickets: {tickets}. Online repository targets: {targets}."
        )
