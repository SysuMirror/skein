"""Shared model-turn mechanics for the single Router brain.

Chat turns, semantic intake and proactive manager ticks all use the same completion,
empty-reply retry, optional prose-to-JSON repair and read-only planning loop. Keeping
that machinery here means the Router behaves as one manager loop with different prompts
and action permissions, instead of three drifting model-call implementations.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from skein.llm import ChatModel, ChatResult, ModelError, parse_json_object
from skein.router_prompts import tool_call

log = logging.getLogger("skein.router")


@dataclass
class TurnReply:
    content: str
    parsed: dict[str, Any]
    actions: list[dict[str, Any]]
    reply: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    read_results: list[dict[str, Any]] = field(default_factory=list)


def parse_turn_content(content: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    parsed = parse_json_object(content) or {}
    raw_actions = parsed.get("actions")
    actions = (
        [action for action in raw_actions if isinstance(action, dict)]
        if isinstance(raw_actions, list)
        else []
    )
    return parsed, actions


def _turn_from_result(result: ChatResult, prompt_tokens: int, completion_tokens: int) -> TurnReply:
    parsed, actions = parse_turn_content(result.content)
    return TurnReply(
        content=str(result.content or ""),
        parsed=parsed,
        actions=actions,
        reply=str(parsed.get("reply") or "").strip(),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )


async def complete_turn(
    client: ChatModel,
    model: str,
    messages: list[dict[str, Any]],
    *,
    repair_prose: bool = False,
) -> TurnReply:
    """One Router model call with the standard empty-reply retry and prose repair."""
    result = await client.complete(model, messages)
    prompt_tokens = result.prompt_tokens
    completion_tokens = result.completion_tokens
    if not str(result.content or "").strip():
        result = await client.complete(model, messages)
        prompt_tokens += result.prompt_tokens
        completion_tokens += result.completion_tokens
    if (
        repair_prose
        and str(result.content or "").strip()
        and parse_json_object(result.content) is None
    ):
        try:
            corrected = await client.complete(
                model,
                [
                    *messages,
                    {"role": "assistant", "content": str(result.content or "")},
                    {
                        "role": "user",
                        "content": (
                            "Return only the JSON object described in the system prompt,"
                            " with reply and actions. No prose."
                        ),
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
    return _turn_from_result(result, prompt_tokens, completion_tokens)


async def run_read_planning(
    client: ChatModel,
    model: str,
    messages: list[dict[str, Any]],
    turn: TurnReply,
    *,
    read_tools: set[str],
    execute_read: Callable[[list[dict[str, Any]]], Awaitable[list[dict[str, Any]]]],
    prefetched_results: list[dict[str, Any]] | None = None,
    max_rounds: int = 2,
    max_per_round: int = 2,
    action_window: int = 8,
    cumulative_results: bool = False,
) -> tuple[TurnReply, list[dict[str, Any]]]:
    """Feed read-only tool results back to the model for bounded planning rounds.

    Two callers:
    - chat (``prefetched_results`` given): the caller already executed the read actions
      from the first reply; each round asks the model again, then executes the new read
      actions it requested.
    - proactive tick (``prefetched_results`` None): each round executes read actions from
      the current reply, then asks the model again.
    Side-effecting actions are never executed here; the caller enforces that separately.
    """
    current = turn
    read_results = list(prefetched_results or [])
    conversation: list[dict[str, Any]] | None = None
    if prefetched_results:
        conversation = [
            *messages,
            {"role": "assistant", "content": current.content},
            {
                "role": "user",
                "content": "Tool results:\n" + json.dumps(read_results, ensure_ascii=False),
            },
        ]

    def select_reads() -> list[dict[str, Any]]:
        selected = [
            action
            for action in current.actions[:action_window]
            if tool_call(action)[0] in read_tools
        ]
        return selected[:max_per_round]

    async def followup(prompt_messages: list[dict[str, Any]]) -> bool:
        try:
            result = await client.complete(model, prompt_messages)
        except ModelError:
            log.warning("router read-planning follow-up failed; keeping prior reply")
            return False
        current.prompt_tokens += result.prompt_tokens
        current.completion_tokens += result.completion_tokens
        parsed, actions = parse_turn_content(result.content)
        current.content = str(result.content or "")
        current.parsed = parsed
        current.actions = actions
        reply = str(parsed.get("reply") or "").strip()
        if reply:
            current.reply = reply
        return True

    for _round in range(max_rounds):
        if conversation is not None:
            if not await followup(conversation):
                break
            actions = select_reads()
            if not actions:
                break
            executed = await execute_read(actions)
            new_results = [
                item
                for item in executed
                if item.get("tool") in read_tools and not item.get("error")
            ]
            if not new_results:
                break
            read_results = new_results
            conversation = [
                *conversation,
                {"role": "assistant", "content": current.content},
                {
                    "role": "user",
                    "content": "Tool results:\n"
                    + json.dumps(new_results, ensure_ascii=False),
                },
            ]
            continue
        actions = select_reads()
        if not actions:
            break
        executed = await execute_read(actions)
        new_results = [
            item
            for item in executed
            if item.get("tool") in read_tools and not item.get("error")
        ]
        if not new_results:
            break
        read_results = (read_results + new_results) if cumulative_results else new_results
        if not await followup(
            [
                *messages,
                {"role": "assistant", "content": current.content},
                {
                    "role": "user",
                    "content": "Tool results:\n"
                    + json.dumps(read_results, ensure_ascii=False),
                },
            ]
        ):
            break
    current.read_results = read_results
    return current, read_results


__all__ = [
    "TurnReply",
    "complete_turn",
    "parse_turn_content",
    "run_read_planning",
]
