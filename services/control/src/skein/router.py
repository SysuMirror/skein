"""The Router: the one human-facing agent, and the rules-first dispatcher.

The Router does not write code, run shell commands, or merge. It can create a ticket from a
conversation, dispatch a staged ticket, cancel a dispatch, and answer with the current state.
In ``rules`` mode it can run without a model; in ``model`` mode the model chooses actions.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from typing import Any

from skein import chat_jobs, db, routing, store, triggers
from skein.auth import Principal
from skein.channel import ChannelHub
from skein.llm import ChatModel, ModelError, parse_json_object
from skein.router_actions import RouterActions
from skein.router_commands import RouterCommands

log = logging.getLogger("skein.router")

PAUSED_KEY = "router:paused"
BLOCKED_KEY = "router:blocked"

from skein.router_prompts import (
    COMMAND_HELP,
    INTAKE_SESSION,
    INTAKE_SYSTEM,
    MAX_AUTO_RETRIES,
    MODEL_TICK_INTERVAL,
    NO_REPLY,
    PROACTIVE_INSTRUCTION,
    RETRY_BACKOFF_S,
    SYSTEM,
    inspect_reply,
    mentioned_tickets,
    outcome_reply,
    tool_call,
)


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
        self._decision_stale = max(1.0, float(decision_stale or 600.0))
        self._intake = bool(intake)
        self._notifier = notifier
        self._last_model_tick = 0.0
        self._last_intake_error = 0.0
        self._job_tasks: dict[str, asyncio.Task] = {}
        self._commands = RouterCommands(self)
        self._actions = RouterActions(
            conn, hub, mode=self._mode, min_confidence=self._min_confidence
        )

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
        # rules mode is the deterministic dispatcher: chat only resolves commands and
        # never borrows the model. Model-backed chat belongs to model mode.
        use_model = self._mode == "model" and self._model_ready()
        if not use_model:
            if self._mode == "rules":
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
        prompt_tokens = 0
        completion_tokens = 0
        executed: list[dict] = []
        decisions: list[dict] = []
        created: dict[str, str] = {}
        try:
            history = self._history(session_id, limit=20)
            state = self._state_context()
            messages = [
                {
                    "role": "system",
                    "content": SYSTEM + "\n\nCurrent state:\n" + json.dumps(state, ensure_ascii=False),
                },
                *history,
            ]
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
            for code in mentioned_tickets(message):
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
        except Exception as exc:
            log.exception("router chat turn failed")
            try:
                self._finish_turn(
                    turn_id,
                    session_id,
                    "failed",
                    executed,
                    self._model,
                    prompt_tokens,
                    completion_tokens,
                    int((time.monotonic() - started) * 1000),
                    f"{type(exc).__name__}: {exc}",
                )
            except Exception:
                log.exception("could not finalize failed router turn %s", turn_id)
            raise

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
        return await self._actions.recorded_execute(
            action,
            principal,
            turn_id,
            session_id,
            input_text,
            batch=batch,
            scope=scope,
            created=created,
            confirmed=confirmed,
        )

    async def _command_turn(
        self,
        principal: Any,
        session_id: str,
        message: str,
        command: dict,
        client_message_id: str,
    ) -> dict:
        return await self._commands._command_turn(
            principal, session_id, message, command, client_message_id
        )

    async def _dispatch_all(
        self,
        principal: Any,
        session_id: str,
        turn_id: str,
        message: str,
        repo_target: str,
    ) -> tuple[str, list[dict], list[dict]]:
        return await self._commands._dispatch_all(
            principal, session_id, turn_id, message, repo_target
        )

    def _action_summary(self, item: dict) -> str:
        return self._commands._action_summary(item)

    def _status_reply(self) -> str:
        return self._commands._status_reply()

    def _pending_reply(self, rows: list[dict]) -> str:
        return self._commands._pending_reply(rows)

    def _ticket_reply(self, ref: str) -> str:
        return self._commands._ticket_reply(ref)

    def _turn_reply(self, session_id: str, turn: dict) -> str:
        return self._commands._turn_reply(session_id, turn)

    async def _execute(self, action: dict, principal: Any) -> dict:
        return await self._actions.execute(action, principal)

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

    def _intake_context(self) -> dict:
        tickets = []
        for row in self._conn.execute(
            "SELECT code, title, status, summary, acceptance, scope, updated_at"
            " FROM tickets WHERE status != 'rejected'"
            " ORDER BY updated_at DESC, rowid DESC LIMIT 12"
        ).fetchall():
            tickets.append(
                {
                    "code": str(row["code"] or ""),
                    "title": str(row["title"] or ""),
                    "status": str(row["status"] or ""),
                    "summary": str(row["summary"] or "")[:300],
                    "acceptance": db.json_list(row["acceptance"]),
                    "scope": db.json_object(row["scope"]),
                }
            )
        reports = [
            {
                "id": item["id"],
                "ticket_code": item.get("ticket_code", ""),
                "kind": item["kind"],
                "summary": item["summary"][:250],
                "needs_decision": item["needs_decision"],
            }
            for item in routing.open_worker_reports(self._conn, limit=5)
        ]
        return {
            "repo_targets": self._hub.available_repo_targets(),
            "tickets": tickets,
            "open_worker_reports": reports,
        }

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
                "content": (
                    "Workspace state:\n"
                    + json.dumps(self._intake_context(), ensure_ascii=False)
                    + "\n\nInbound events:\n"
                    + json.dumps({"triggers": batch}, ensure_ascii=False)
                ),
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
                except Exception as exc:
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
                "summary": str(row["summary"] or "")[:600],
                "acceptance": db.json_list(row["acceptance"]),
                "scope": db.json_object(row["scope"]),
            }
            for row in self._auto_dispatch_candidates(blocked_sources)
        ]
        open_reports = routing.open_worker_reports(self._conn, limit=5)
        if not staged and not open_reports:
            return []
        active = self._active_dispatches()
        if self._max_active and active >= self._max_active:
            self._block("*", "active_cap")
            if not open_reports:
                return []
        report_section = (
            "\n\nOpen worker reports:\n"
            + json.dumps(open_reports, ensure_ascii=False)
            if open_reports
            else ""
        )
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
                    + report_section
                ),
            },
        ]
        self._last_model_tick = time.monotonic()
        self._ensure_session("primary")
        turn_id = db.new_id()
        self._record_turn(
            turn_id,
            "primary",
            "running",
            len(staged) + len(open_reports),
            [],
            [],
            self._model,
            0,
            0,
            0,
        )
        started = time.monotonic()
        prompt_tokens = 0
        completion_tokens = 0
        executed: list[dict] = []
        dispatched: list[dict] = []
        try:
            result = await self._model_client.complete(self._model, messages)
            prompt_tokens += result.prompt_tokens
            completion_tokens += result.completion_tokens
            if not str(result.content or "").strip():
                # A reasoning model can spend the whole output budget thinking; retry
                # once before reporting a stalled tick to a person.
                result = await self._model_client.complete(self._model, messages)
                prompt_tokens += result.prompt_tokens
                completion_tokens += result.completion_tokens
            if str(result.content or "").strip() and parse_json_object(result.content) is None:
                # Nudge a model that answered with prose instead of the JSON envelope.
                try:
                    corrected = await self._model_client.complete(
                        self._model,
                        [
                            *messages,
                            {"role": "assistant", "content": str(result.content or "")},
                            {
                                "role": "user",
                                "content": "Return only the JSON object described in the system prompt, with reply and actions. No prose.",
                            },
                        ],
                    )
                except ModelError:
                    corrected = None
                if corrected is not None:
                    prompt_tokens += corrected.prompt_tokens
                    completion_tokens += corrected.completion_tokens
                    if parse_json_object(corrected.content) is not None:
                        result = corrected

            def _parse_actions(content: str) -> tuple[dict, list[dict]]:
                parsed_obj = parse_json_object(content) or {}
                raw_actions = parsed_obj.get("actions")
                if not isinstance(raw_actions, list):
                    raw_actions = []
                return parsed_obj, [
                    action for action in raw_actions if isinstance(action, dict)
                ]

            parsed, actions = _parse_actions(result.content)
            reply = (
                str(parsed.get("reply") or "").strip()
                or str(result.content or "").strip()[:500]
            )
            read_tools = {"inspect", "search", "recall"}
            read_results: list[dict] = []
            # A manager may check the record before deciding. Feed up to two rounds of
            # read-only tool results back to the model, then execute its final decision.
            for _round in range(2):
                read_actions = [
                    action
                    for action in actions[: max(8, self._max_batch)]
                    if tool_call(action)[0] in read_tools
                ]
                if not read_actions:
                    break
                before = len(executed)
                for action in read_actions[:2]:
                    item, _decision = await self._recorded_execute(
                        action, None, turn_id, "primary", "", batch=None, scope="tick"
                    )
                    executed.append(item)
                new_results = [
                    item
                    for item in executed[before:]
                    if item.get("tool") in read_tools and not item.get("error")
                ]
                if not new_results:
                    break
                read_results.extend(new_results)
                conversation = [
                    *messages,
                    {"role": "assistant", "content": result.content},
                    {
                        "role": "user",
                        "content": "Tool results:\n"
                        + json.dumps(read_results, ensure_ascii=False),
                    },
                ]
                try:
                    result = await self._model_client.complete(self._model, conversation)
                except ModelError:
                    log.warning("router tick planning follow-up failed; keeping prior decision")
                    break
                prompt_tokens += result.prompt_tokens
                completion_tokens += result.completion_tokens
                parsed, actions = _parse_actions(result.content)
                reply = str(parsed.get("reply") or "").strip() or reply
            # A proactive tick may only move existing work, flag a conflict, or perform
            # read-only planning; it may never create tickets or mutate ticket fields.
            allowed = {"dispatch", "cancel", "flag_conflict", "decide_report"}
            candidates = [
                action
                for action in actions[: max(8, self._max_batch)]
                if tool_call(action)[0] in allowed
            ]
            batch_ids = {str(row["id"]) for row in staged} | {
                str(row["code"]) for row in staged
            }
            # Process conflict flags first and never dispatch a ticket in this tick
            # once a conflict touching it has been recorded.
            conflict_candidates = [
                action
                for action in candidates
                if tool_call(action)[0] == "flag_conflict"
            ]
            regular_candidates = [
                action
                for action in candidates
                if tool_call(action)[0] != "flag_conflict"
            ]
            blocked_ticket_ids: set[str] = set()
            acted_ticket_ids: set[str] = set()
            for action in conflict_candidates:
                item, _decision = await self._recorded_execute(
                    action, None, turn_id, "primary", "", batch=batch_ids, scope="tick"
                )
                executed.append(item)
                if not item.get("error"):
                    for ticket_id in item.get("ticket_ids") or []:
                        blocked_ticket_ids.add(str(ticket_id))
                        acted_ticket_ids.add(str(ticket_id))
            for action in regular_candidates:
                name, args = tool_call(action)
                ref = str(args.get("ticket") or "")
                ticket = store.ticket_ref(self._conn, ref) if ref else None
                if (
                    name == "dispatch"
                    and ticket is not None
                    and str(ticket["id"]) in blocked_ticket_ids
                ):
                    continue
                if name == "dispatch":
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
                if not item.get("error") and ticket is not None:
                    acted_ticket_ids.add(str(ticket["id"]))
                if not item.get("error") and item.get("ticket_id"):
                    acted_ticket_ids.add(str(item["ticket_id"]))
                if name == "dispatch" and not item.get("error"):
                    payload = {key: value for key, value in item.items() if key != "tool"}
                    dispatched.append({"ticket": ref, **payload})
            if acted_ticket_ids:
                self._resolve_stall_holds(acted_ticket_ids)
            if not candidates and staged:
                self._record_tick_stall(staged, reply or parsed.get("reply"), actions)
            routing.resolve_pending(
                self._conn, replay_key="model_unavailable:tick", note="model tick succeeded"
            )
            self._finish_turn(
                turn_id,
                "primary",
                "done",
                executed,
                self._model,
                prompt_tokens,
                completion_tokens,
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
        except Exception as exc:
            log.exception("router proactive tick failed")
            try:
                self._finish_turn(
                    turn_id,
                    "primary",
                    "failed",
                    executed,
                    self._model,
                    prompt_tokens,
                    completion_tokens,
                    int((time.monotonic() - started) * 1000),
                    f"{type(exc).__name__}: {exc}",
                )
            except Exception:
                log.exception("could not finalize failed router tick %s", turn_id)
            raise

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
            elif job.get("state") == "running":
                # A running row with no in-memory task is an orphan from a crash or a
                # previous process; stop cannot wait for a task that no longer exists.
                chat_jobs.finish(self._conn, job_id, "cancelled", error="cancelled")
                self._abort_running_turn(str(job["session_id"]))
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
            # Shield keeps a cancellation of this queue task from being mistaken for
            # the job's own task being cancelled; Task.cancelling() is 3.11+ only.
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            job_task_cancelled = task.cancelled()
            if not task.done():
                task.cancel()
            self._abort_running_turn(session_id)
            chat_jobs.mark_cancelled(self._conn, job_id)
            if not job_task_cancelled:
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
            except Exception:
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
        """Turn recovery: a turn left running longer than the stale window fails."""
        swept = routing.sweep_stale_turns(
            self._conn,
            stale_s=self._decision_stale if stale_s is None else stale_s,
        )
        if swept:
            log.warning("swept %d stale router turn(s) to failed", len(swept))
        return swept

    def recover_startup(self) -> dict:
        """Startup recovery: settle interrupted chat jobs, then sweep stale turns."""
        jobs = chat_jobs.recover_interrupted(self._conn)
        if jobs:
            log.warning("recovered %d interrupted router chat job(s)", len(jobs))
        turns = self.sweep_stale()
        return {"jobs": jobs, "turns": turns}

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
        conflict_held = routing.conflict_held_tickets(self._conn)
        rows: list[sqlite3.Row] = []
        for row in self._conn.execute(
            "SELECT id, code, title, source, status, summary, acceptance, scope"
            " FROM tickets WHERE status = 'staged' AND source != 'watchdog'"
            " ORDER BY created_at"
        ).fetchall():
            ticket_id = str(row["id"])
            if ticket_id in {str(item["id"]) for item in held}:
                continue
            if ticket_id in conflict_held:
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

    def _record_tick_stall(
        self,
        staged: list[dict],
        reply: object,
        actions: list[object],
    ) -> None:
        ordered = sorted(staged, key=lambda item: str(item.get("id") or ""))
        ids = [str(item.get("id") or "") for item in ordered]
        codes = [str(item.get("code") or "") for item in ordered]
        note = str(reply or "").strip()[:500]
        reason = "model_no_action" + (f": {note}" if note else "")
        ignored = []
        for action in actions[:8]:
            if not isinstance(action, dict):
                continue
            name = str(action.get("tool") or action.get("name") or "")
            if name and name not in ("dispatch", "cancel", "flag_conflict"):
                ignored.append(name)
        args = {
            "ticket_ids": ids,
            "tickets": codes,
            "reply": note,
            "ignored_tools": ignored,
        }
        key = "tick_stalled:" + ":".join(ids)
        recorded = routing.record_decision(
            self._conn,
            action="tick_stalled",
            scope="tick",
            args=args,
            state="pending_human",
            replay_key=key,
            reason=reason[:500],
            refs=[*codes, *ids],
            ticket_id=ids[0] if ids else "",
            mode=self._mode,
            input_text=note,
        )
        if recorded["duplicate"]:
            self._conn.execute(
                "UPDATE routing_decisions SET args = ?, reason = ?"
                " WHERE replay_key = ? AND state = 'pending_human'",
                (json.dumps(args, ensure_ascii=False), reason[:500], key),
            )

    def _resolve_stall_holds(self, ticket_ids: set[str]) -> None:
        rows = self._conn.execute(
            "SELECT replay_key, args FROM routing_decisions"
            " WHERE state = 'pending_human' AND replay_key LIKE 'tick_stalled:%'"
        ).fetchall()
        for row in rows:
            args = db.json_object(row["args"])
            referenced = {str(item) for item in args.get("ticket_ids") or []}
            if referenced & ticket_ids:
                routing.resolve_pending(
                    self._conn,
                    replay_key=str(row["replay_key"]),
                    note="router acted on staged tickets",
                )

    def _release_resolved_holds(self) -> None:
        rows = self._conn.execute(
            "SELECT replay_key, ticket_id, args FROM routing_decisions"
            " WHERE state = 'pending_human' AND ("
            " replay_key LIKE 'dispatch_blocked:%'"
            " OR replay_key LIKE '%_confirm:%'"
            " OR replay_key LIKE 'conflict:%'"
            " OR replay_key LIKE 'tick_stalled:%')"
        ).fetchall()
        for row in rows:
            key = str(row["replay_key"])
            args = db.json_object(row["args"])
            if key.startswith("conflict:"):
                staged_ids = [str(item) for item in args.get("staged_ids") or []]
                if not staged_ids:
                    continue
                still_staged = []
                for ticket_id in staged_ids:
                    ticket = store.ticket_ref(self._conn, ticket_id)
                    if ticket is not None and str(ticket["status"]) == "staged":
                        still_staged.append(ticket_id)
                if len(still_staged) < len(staged_ids):
                    routing.resolve_pending(
                        self._conn, replay_key=key, note="conflict resolved"
                    )
                continue
            if key.startswith("tick_stalled:"):
                ids = [str(item) for item in args.get("ticket_ids") or []]
                still_staged = False
                for ticket_id in ids:
                    ticket = store.ticket_ref(self._conn, ticket_id)
                    if ticket is not None and str(ticket["status"]) == "staged":
                        still_staged = True
                        break
                if not ids or not still_staged:
                    routing.resolve_pending(
                        self._conn, replay_key=key, note="no staged ticket remains"
                    )
                continue
            ticket = store.ticket_ref(self._conn, str(row["ticket_id"]))
            status = str(ticket["status"]) if ticket is not None else ""
            if key.startswith(("dispatch_blocked:", "dispatch_confirm:", "split_ticket_confirm:")):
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
