"""The single Router loop for the Super Agent core.

There is no separate chat/intake/tick loop: all events are claimed from one durable queue,
rendered into one bounded context bundle, and handled by one model turn with one JSON envelope.
Replies and actions are recorded against the same turn and event ids.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from skein.agent import context, models, prompts
from skein.agent.store import AgentStore
from skein.llm import ChatModel, complete_json

if TYPE_CHECKING:
    from skein.agent.service import SuperAgent

log = logging.getLogger("skein.agent.router")

READ_TOOLS = frozenset({"inspect", "search", "recall"})


class RouterLoop:
    def __init__(
        self,
        core: SuperAgent,
        store: AgentStore,
        model_client: ChatModel | None,
        model: str = "router",
    ) -> None:
        self._core = core
        self._store = store
        self._fallback_model = model

    async def process_pending(self, *, max_batch: int = 8) -> dict[str, Any] | None:
        model_name = str(getattr(self._core, "model", "") or self._fallback_model)
        claimed = self._store.claim_events(limit=max_batch, model=model_name)
        if claimed is None:
            return None
        turn_id, events = claimed
        event_ids = [str(event["id"]) for event in events]
        if self._model_client is None:
            error = "no model configured"
            outcome = self._store.fail_turn(turn_id, event_ids, error)
            return {"turn_id": turn_id, "ok": False, "error": error, "events": event_ids, **outcome}
        try:
            summary = getattr(self._core, "architecture_summary", None)
            architecture = summary() if callable(summary) else None
            directory = getattr(self._core, "project_summaries", None)
            projects = directory(events) if callable(directory) else None
            bundle = context.build_router_context(
                self._store,
                events,
                thread_messages=int(getattr(self._core, "thread_messages", 12)),
                memory_inline=int(getattr(self._core, "memory_inline", 12)),
                architecture=architecture,
                workspace=getattr(self._core, "workspace", None) or None,
                projects=projects or None,
            )
            messages = prompts.router_messages(context.render_for_prompt(bundle))
            parsed, content, prompt_tokens, completion_tokens = await self._complete_json(
                messages
            )
            # A silent turn must not swallow a client's correction. Retry before any
            # side effects, then let the ordinary event retry/failed queue handle it.
            if (
                len(events) == 1 and events[0]["type"] == models.EVENT_MESSAGE
                and not any(parsed.get(k) for k in ("reply", "replies", "actions"))
            ):
                parsed, content, used_prompt, used_completion = await self._complete_json([
                    *messages,
                    {"role": "user", "content": (
                        "A client message needs a response. Include a short reply; for a "
                        "correction to an assigned task use steer_worker on the original work."
                    )},
                ])
                prompt_tokens += used_prompt
                completion_tokens += used_completion
                if not any(parsed.get(k) for k in ("reply", "replies", "actions")):
                    raise ValueError("unanswered_client_message")
            read_rounds = 0
            while read_rounds < 2:
                read_actions = self._read_actions(parsed)
                if not read_actions:
                    break
                tool_results: list[dict[str, Any]] = []
                for action in read_actions[:4]:
                    result = self._core.read_tool(action, events=events)
                    tool_results.append(result)
                    self._store.record_decision(
                        actor="router",
                        action=models.action_kind(action),
                        args=action,
                        result=result,
                        turn_id=turn_id,
                    )
                parsed, content, used_prompt, used_completion = await self._complete_json(
                    [
                        *messages,
                        {"role": "assistant", "content": content},
                        {
                            "role": "user",
                            "content": "Read-only tool results:\n"
                            + json.dumps(tool_results, ensure_ascii=False),
                        },
                    ]
                )
                prompt_tokens += used_prompt
                completion_tokens += used_completion
                read_rounds += 1
        except Exception as exc:  # noqa: BLE001 - any failure returns events to queue or fails them
            error = f"{type(exc).__name__}: {exc}"
            log.warning("router turn %s failed: %s", turn_id, error)
            outcome = self._store.fail_turn(turn_id, event_ids, error)
            return {"turn_id": turn_id, "ok": False, "error": error, "events": event_ids, **outcome}

        by_id = {str(event["id"]): event for event in events}
        action_results: list[dict[str, Any]] = []
        action_failures: list[dict[str, Any]] = []
        action_successes: list[dict[str, Any]] = []
        side_effect_failed = False
        raw_actions = parsed.get("actions")
        if isinstance(raw_actions, list):
            prepared = [action for action in raw_actions[:20] if isinstance(action, dict)]
            if any(models.action_kind(action) == "ask_user" for action in prepared):
                # A clarification turn must not also perform side effects: block every
                # write regardless of whether it was ordered before or after the question.
                kept: list[dict[str, Any]] = []
                for action in prepared:
                    action_type = models.action_kind(action)
                    if action_type == "ask_user":
                        kept.append(action)
                        continue
                    if action_type in READ_TOOLS:
                        continue
                    self._store.record_decision(
                        actor="router",
                        action=action_type or "unknown",
                        args=action,
                        result={"ok": False, "error": "clarification_required"},
                        turn_id=turn_id,
                    )
                    action_results.append(
                        {"ok": False, "error": "clarification_required",
                         "action": action_type or "unknown"}
                    )
                prepared = kept
            for action in prepared:
                action_type = models.action_kind(action)
                if action_type in READ_TOOLS:
                    self._store.record_decision(
                        actor="router",
                        action=action_type,
                        args=action,
                        result={"ok": False, "error": "read_round_limit"},
                        turn_id=turn_id,
                    )
                    action_results.append(
                        {"ok": False, "error": "read_round_limit", "tool": action_type}
                    )
                    continue
                result = await self._core.apply_router_action(action, events, turn_id=turn_id)
                action_results.append(result)
                if result.get("ok") is False:
                    side_effect_failed = True
                    error = str(result.get("error") or "")
                    if "autonomy_budget_exhausted" not in error:
                        action_failures.append(
                            {
                                "action": action_type or "unknown",
                                "error": error[:300],
                                "args": {
                                    key: str(action[key])[:120]
                                    for key in ("event", "session", "work", "report", "title")
                                    if key in action
                                },
                            }
                        )
                elif action_type not in ("ask_user", "ignore", "remember"):
                    action_successes.append(
                        {
                            "action": action_type or "unknown",
                            "work_code": str(result.get("work_code") or ""),
                            "project": str(result.get("project") or ""),
                            "work_status": str(result.get("work_status") or ""),
                            "resumed": bool(result.get("resumed")),
                        }
                    )
        # Record the reply only after real action results exist. When any side effect
        # failed, defer the reply to the corrective notice turn so the client never sees
        # a claim of success that conflicted with the actual result.
        if side_effect_failed:
            reply_results: list[dict[str, Any]] = []
        else:
            reply_results = self._record_replies(parsed, by_id, events, turn_id=turn_id)
        if action_failures:
            thread_id = next(
                (str(event.get("thread_id") or "") for event in events if event.get("thread_id")),
                "",
            )
            self._store.enqueue_action_failure_notice(
                turn_id=turn_id, thread_id=thread_id, failures=action_failures,
                successes=action_successes,
            )
        self._store.finish_turn(
            turn_id,
            event_ids,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        return {
            "turn_id": turn_id,
            "ok": True,
            "events": event_ids,
            "replies": reply_results,
            "actions": action_results,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "read_rounds": read_rounds,
            "context_truncated": bool(bundle.get("truncated")),
            "focus_sessions": list(bundle.get("focus_sessions") or []),
        }

    @property
    def _model_client(self) -> ChatModel | None:
        return getattr(self._core, "model_client", None)

    def _read_actions(self, parsed: dict[str, Any]) -> list[dict[str, Any]]:
        raw = parsed.get("actions")
        if not isinstance(raw, list):
            return []
        return [
            action
            for action in raw
            if isinstance(action, dict) and models.action_kind(action) in READ_TOOLS
        ]

    async def _complete_json(
        self, messages: list[dict[str, str]]
    ) -> tuple[dict[str, Any], str, int, int]:
        client = self._model_client
        assert client is not None
        model = str(getattr(self._core, "model", "") or self._fallback_model)
        reply = await complete_json(
            client,
            model,
            messages,
            repair=lambda _issue, text: [
                *messages,
                {"role": "assistant", "content": text},
                {
                    "role": "user",
                    "content": (
                        "Return only the JSON object described in the system"
                        " prompt, with replies and actions. No prose."
                    ),
                },
            ],
        )
        return reply.value, reply.text, reply.prompt_tokens, reply.completion_tokens

    def _record_replies(
        self,
        parsed: dict[str, Any],
        by_id: dict[str, dict[str, Any]],
        events: list[dict[str, Any]],
        *,
        turn_id: str,
    ) -> list[dict[str, Any]]:
        raw = parsed.get("replies")
        items: list[dict[str, Any]] = []
        if isinstance(raw, dict):
            items = [{"event": str(key), "text": value} for key, value in raw.items()]
        elif isinstance(raw, list):
            items = [item for item in raw if isinstance(item, dict)]
        elif isinstance(parsed.get("reply"), str) and parsed["reply"].strip():
            message_event = next(
                (event for event in events if event.get("type") in (models.EVENT_MESSAGE, models.EVENT_TICK)),
                None,
            )
            if message_event is not None:
                items = [{"event": message_event["id"], "text": parsed["reply"]}]
        results: list[dict[str, Any]] = []
        for item in items:
            event_id = str(item.get("event") or "").strip()
            text = str(item.get("text") or "").strip()
            event = by_id.get(event_id)
            if event is None or not text:
                error = "unknown_event_in_batch" if event is None else "empty_reply"
                self._store.record_decision(
                    actor="router",
                    action="reply",
                    args={"event": event_id, "text": text[:500]},
                    result={"ok": False, "error": error},
                    turn_id=turn_id,
                    event_id=event_id if event is not None else "",
                )
                results.append({"event": event_id, "ok": False, "error": error})
                continue
            message = self._store.append_message(
                str(event["thread_id"]),
                "assistant",
                text[:16000],
                channel=str(event.get("source") or ""),
                event_id=event_id,
            )
            self._store.record_decision(
                actor="router",
                action="reply",
                args={"event": event_id, "text": text[:1000]},
                result={"ok": True, "message_id": message["id"]},
                turn_id=turn_id,
                event_id=event_id,
            )
            results.append(
                {
                    "event": event_id,
                    "ok": True,
                    "message_id": message["id"],
                    "text": text,
                }
            )
        return results


__all__ = ["RouterLoop"]
