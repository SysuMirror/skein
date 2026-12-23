"""The single Router loop for the Super Agent core.

There is no separate chat/intake/tick loop: all events are claimed from one durable
queue, rendered into one bounded context bundle, and handled by one model turn with one
JSON envelope. Replies and actions are recorded against the same turn and event ids.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from skein.agent import context, models, prompts
from skein.agent.store import AgentStore
from skein.llm import ChatModel, ModelError, parse_json_object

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
            abandoned = self._store.fail_turn(turn_id, event_ids, error)
            for event in abandoned:
                self._escalate_failed_event(event, error)
            return {"turn_id": turn_id, "ok": False, "error": error, "events": event_ids}
        try:
            bundle = context.build_router_context(self._store, events)
            messages = prompts.router_messages(context.render_for_prompt(bundle))
            parsed, content, prompt_tokens, completion_tokens = await self._complete_json(
                messages
            )
            read_rounds = 0
            while read_rounds < 2:
                read_actions = self._read_actions(parsed)
                if not read_actions:
                    break
                tool_results: list[dict[str, Any]] = []
                for action in read_actions[:4]:
                    result = self._core.read_tool(action)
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
        except Exception as exc:  # noqa: BLE001 - any failure returns events to queue
            error = f"{type(exc).__name__}: {exc}"
            log.warning("router turn %s failed: %s", turn_id, error)
            abandoned = self._store.fail_turn(turn_id, event_ids, error)
            for event in abandoned:
                self._escalate_failed_event(event, error)
            return {"turn_id": turn_id, "ok": False, "error": error, "events": event_ids}

        by_id = {str(event["id"]): event for event in events}
        reply_results = self._record_replies(
            parsed, by_id, events, turn_id=turn_id
        )
        action_results: list[dict[str, Any]] = []
        raw_actions = parsed.get("actions")
        if isinstance(raw_actions, list):
            for action in raw_actions[:20]:
                if not isinstance(action, dict):
                    continue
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
                action_results.append(
                    await self._core.apply_router_action(
                        action, events, turn_id=turn_id
                    )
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
        }

    def _escalate_failed_event(self, event: dict[str, Any], error: str) -> None:
        """Post one notice for an event that used up its attempts and record the failure."""
        if str(event.get("type") or "") == models.EVENT_NOTICE:
            return
        event_id = str(event["id"])
        attempts = int(event.get("attempts") or 0)
        payload = event.get("payload") or {}
        _, created = self._store.enqueue_event(
            source="system",
            external_id=f"event-failed:{event_id}",
            event_type=models.EVENT_NOTICE,
            thread_id=str(event["thread_id"]),
            actor="system",
            text=(
                f"Event {event_id} ({event.get('type')} from {event.get('source')}) could"
                f" not be processed after {attempts} attempts: {error[:500]}. Tell the"
                " client it failed and what they can do next; do not claim it was handled."
            ),
            payload={
                "reason": "event_attempts_exhausted",
                "event_id": event_id,
                "event_type": str(event.get("type") or ""),
                "attempts": attempts,
                "error": error[:1000],
            },
        )
        self._store.record_decision(
            actor="system",
            action="event_failed",
            args={
                "event_id": event_id,
                "type": str(event.get("type") or ""),
                "source": str(event.get("source") or ""),
                "attempts": attempts,
            },
            result={"ok": False, "error": error[:500]},
            event_id=event_id,
            work_id=str(payload.get("work_id") or ""),
            session_id=str(payload.get("session_id") or ""),
        )
        if created:
            self._core.wake()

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
        prompt_tokens = 0
        completion_tokens = 0
        result = await client.complete(model, messages)
        prompt_tokens += int(result.prompt_tokens or 0)
        completion_tokens += int(result.completion_tokens or 0)
        if not str(result.content or "").strip():
            result = await client.complete(model, messages)
            prompt_tokens += int(result.prompt_tokens or 0)
            completion_tokens += int(result.completion_tokens or 0)
        parsed = parse_json_object(result.content)
        if parsed is None:
            try:
                corrected = await client.complete(
                    model,
                    [
                        *messages,
                        {"role": "assistant", "content": str(result.content or "")},
                        {
                            "role": "user",
                            "content": (
                                "Return only the JSON object described in the system"
                                " prompt, with replies and actions. No prose."
                            ),
                        },
                    ],
                )
            except ModelError:
                corrected = None
            if corrected is not None:
                prompt_tokens += int(corrected.prompt_tokens or 0)
                completion_tokens += int(corrected.completion_tokens or 0)
                parsed = parse_json_object(corrected.content)
                if parsed is not None:
                    result = corrected
        if parsed is None:
            raise ValueError("model did not return a JSON object")
        return parsed, str(result.content or ""), prompt_tokens, completion_tokens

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
                (event for event in events if event.get("type") == "message"),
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
