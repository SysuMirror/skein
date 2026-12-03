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

from skein import db, store, triggers
from skein.channel import ChannelHub
from skein.llm import ChatModel, ModelError, parse_json_object

log = logging.getLogger("skein.router")

PAUSED_KEY = "router:paused"
BLOCKED_KEY = "router:blocked"

SYSTEM = """You are Skein's Router, the only agent a person talks to.
You do not write code, run shell commands, open pull requests, or merge. The control plane
enforces permissions; a worker does the code change.

Answer briefly and concretely. If the person asks for work, you may create a ticket and/or
dispatch it. Never claim that something was merged.

Reply with one JSON object:
{"reply": "short answer for the person", "actions": [{"tool": "create_ticket|dispatch|cancel|inspect", "args": {...}}]}
Use an empty actions list when no action is needed.
Tools:
- create_ticket {"title": "...", "summary": "...", "thread_key": "..."}
- dispatch {"ticket": "SK-... or id", "repo_target": "..."}
- cancel {"ticket": "SK-... or id"}
- inspect {"ticket": "SK-... or id"}
"""

MODEL_TICK_INTERVAL = 30.0

PROACTIVE_INSTRUCTION = """\
This is a proactive tick, not a chat turn. No person is waiting for a reply, so the
"reply" field is only an internal note. Only the dispatch and cancel tools are allowed
here; do not create tickets.
"""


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
    ) -> None:
        self._conn = conn
        self._hub = hub
        self._model_client = model_client
        self._model = model
        self._mode = (mode or "off").strip().lower()
        self._max_batch = max(1, min(max_batch, 32))
        self._max_per_source_per_day = max(0, max_per_source_per_day)
        self._max_active = max(0, max_active)
        self._last_model_tick = 0.0

    # ---------------- chat ----------------

    async def chat(self, principal: Any, session_id: str, message: str) -> dict:
        session_id = (session_id or "primary").strip()[:64] or "primary"
        self._ensure_session(session_id)
        self._save(session_id, "user", message)
        history = self._history(session_id, limit=20)
        state = self._state_context()
        messages = [
            {
                "role": "system",
                "content": SYSTEM + "\n\nCurrent state:\n" + json.dumps(state, ensure_ascii=False),
            },
            *history,
        ]
        if self._mode == "off" or self._model_client is None or not self._model:
            reply = self._offline_reply(state)
            self._save(session_id, "assistant", reply)
            return {"reply": reply, "actions": [], "tools": []}

        turn_id = db.new_id()
        started = time.monotonic()
        try:
            result = await self._model_client.complete(self._model, messages)
            parsed = parse_json_object(result.content) or {}
            reply = str(parsed.get("reply") or "").strip() or "I do not have a reply."
            actions = parsed.get("actions")
            actions = actions if isinstance(actions, list) else []
            executed: list[dict] = []
            for action in actions[:4]:
                if not isinstance(action, dict):
                    continue
                executed.append(await self._execute(action, principal))
            prompt_tokens = result.prompt_tokens
            completion_tokens = result.completion_tokens
            if any(item.get("error") for item in executed):
                reply += "\n\nSome actions failed: " + "; ".join(
                    str(item.get("error")) for item in executed if item.get("error")
                )
            inspect_results = [
                item
                for item in executed
                if item.get("tool") == "inspect" and not item.get("error")
            ]
            if inspect_results:
                # One follow-up so the model can answer from what inspect found.
                # Actions from the follow-up are not executed.
                try:
                    followup = await self._model_client.complete(
                        self._model,
                        [
                            *messages,
                            {"role": "assistant", "content": result.content},
                            {
                                "role": "user",
                                "content": "Tool results:\n"
                                + json.dumps(inspect_results, ensure_ascii=False),
                            },
                        ],
                    )
                    prompt_tokens += followup.prompt_tokens
                    completion_tokens += followup.completion_tokens
                    followup_parsed = parse_json_object(followup.content) or {}
                    followup_reply = str(followup_parsed.get("reply") or "").strip()
                    if followup_reply:
                        reply = followup_reply
                except ModelError:
                    log.warning("router inspect follow-up failed; keeping the first reply")
            self._save(session_id, "assistant", reply)
            self._record_turn(
                turn_id,
                session_id,
                "done",
                0,
                [],
                executed,
                self._model,
                prompt_tokens,
                completion_tokens,
                int((time.monotonic() - started) * 1000),
            )
            return {"reply": reply, "actions": executed, "tools": [a.get("tool") for a in executed]}
        except ModelError as exc:
            self._save(session_id, "assistant", "The model gateway failed. Try again.")
            self._record_turn(
                turn_id,
                session_id,
                "failed",
                0,
                [],
                [],
                self._model,
                0,
                0,
                int((time.monotonic() - started) * 1000),
                str(exc),
            )
            return {"reply": "The model gateway failed. Try again.", "actions": [], "tools": []}

    async def _execute(self, action: dict, principal: Any) -> dict:
        name = str(action.get("tool") or action.get("name") or "")
        args = action.get("args") if isinstance(action.get("args"), dict) else {}
        try:
            if name == "create_ticket":
                title = str(args.get("title") or "").strip()
                if not title:
                    return {"tool": name, "error": "title is required"}
                summary = str(args.get("summary") or "")
                thread_key = str(args.get("thread_key") or "").strip() or f"chat:{db.new_id()[:8]}"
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
                return {"tool": name, "trigger_id": result.trigger_id, "ticket_id": result.ticket_id}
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
                return {"tool": name, "cancelled": await self._hub.cancel_ticket(str(ticket["id"]))}
            if name == "inspect":
                ticket = store.ticket_ref(self._conn, str(args.get("ticket") or ""))
                if ticket is None:
                    return {"tool": name, "error": "ticket_not_found"}
                return {"tool": name, "ticket": dict(ticket)}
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

    def state(self) -> dict:
        row = self._conn.execute(
            "SELECT value FROM kv WHERE key = ?", (BLOCKED_KEY,)
        ).fetchone()
        try:
            blocked = json.loads(row["value"]) if row else {}
        except (TypeError, json.JSONDecodeError):
            blocked = {}
        return {
            "mode": self._mode,
            "paused": self.paused(),
            "max_per_source_per_day": self._max_per_source_per_day,
            "max_active": self._max_active,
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
        row = self._conn.execute(
            "SELECT value FROM kv WHERE key = ?", (BLOCKED_KEY,)
        ).fetchone()
        previous: dict = {}
        try:
            previous = json.loads(row["value"]) if row else {}
        except (TypeError, json.JSONDecodeError):
            previous = {}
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
            return []
        if self._mode == "model" and self._model_client is not None and self._model:
            return await self._model_tick()
        return await self._rules_tick()

    async def _rules_tick(self) -> list[dict]:
        targets = self._hub.available_repo_targets()
        if len(targets) != 1:
            return []
        active = self._active_dispatches()
        if self._max_active and active >= self._max_active:
            self._block("*", "active_cap")
            return []
        self._ensure_session("primary")
        rows = self._conn.execute(
            "SELECT id, code, source FROM tickets"
            " WHERE status = 'staged' AND source != 'watchdog'"
            " ORDER BY created_at LIMIT ?",
            (self._max_batch,),
        ).fetchall()
        dispatched: list[dict] = []
        for row in rows:
            if self._max_active and active >= self._max_active:
                self._block("*", "active_cap")
                break
            source = str(row["source"])
            if (
                self._max_per_source_per_day
                and self._dispatched_today(source) >= self._max_per_source_per_day
            ):
                self._block(source, "source_daily_cap")
                continue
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
        sql = (
            "SELECT id, code, title, source FROM tickets"
            " WHERE status = 'staged' AND source != 'watchdog'"
        )
        params: list[object] = []
        if blocked_sources:
            marks = ",".join("?" for _ in blocked_sources)
            sql += f" AND source NOT IN ({marks})"
            params.extend(blocked_sources)
        sql += " ORDER BY created_at LIMIT ?"
        params.append(self._max_batch)
        rows = self._conn.execute(sql, tuple(params)).fetchall()
        staged = [dict(row) for row in rows]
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
            executed: list[dict] = []
            codes: dict[str, str] = {}
            for row in staged:
                codes[str(row["id"])] = str(row["code"])
                codes[str(row["code"])] = str(row["code"])
            dispatched: list[dict] = []
            for action in candidates:
                name = str(action.get("tool") or action.get("name") or "")
                args = action.get("args") if isinstance(action.get("args"), dict) else {}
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
                item = await self._execute(action, None)
                executed.append(item)
                if name == "dispatch" and not item.get("error"):
                    payload = {key: value for key, value in item.items() if key != "tool"}
                    dispatched.append({"ticket": codes.get(ref) or ref, **payload})
            self._record_turn(
                turn_id,
                "primary",
                "done",
                len(staged),
                [],
                executed,
                self._model,
                result.prompt_tokens,
                result.completion_tokens,
                int((time.monotonic() - started) * 1000),
            )
            return dispatched
        except ModelError as exc:
            self._record_turn(
                turn_id,
                "primary",
                "failed",
                len(staged),
                [],
                [],
                self._model,
                0,
                0,
                int((time.monotonic() - started) * 1000),
                str(exc),
            )
            return []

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
    ) -> None:
        now = time.time()
        self._conn.execute(
            "INSERT INTO router_turns"
            " (id, session_id, state, batch_size, trigger_ids, tool_calls, model,"
            "  prompt_tokens, completion_tokens, latency_ms, error, started_at, finished_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                now,
            ),
        )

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
