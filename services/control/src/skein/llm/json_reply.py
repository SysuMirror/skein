"""Structured JSON replies from a model, with bounded repair retries."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .clients import ChatModel, ModelError


@dataclass(frozen=True)
class JsonCompletion:
    value: Any
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


def parse_json_object(text: str) -> dict | None:
    """Parse a JSON object from a model reply.

    A Markdown code fence is tolerated. A tool-calling model may also wrap its answer in
    ``<tool_call>`` text or emit several objects: the first object that looks like a
    Router reply (it has ``reply`` or ``actions``) wins.
    """
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:].lstrip()
    try:
        data = json.loads(raw)
    except ValueError:
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            data = json.loads(raw[start : end + 1])
        except ValueError:
            data = None
    if isinstance(data, dict):
        return data
    decoder = json.JSONDecoder()
    index = raw.find("{")
    while index >= 0:
        try:
            candidate, end = decoder.raw_decode(raw, index)
        except ValueError:
            # A broken envelope may contain valid nested examples. Never
            # promote one to a standalone action. Request a complete repair.
            return None
        if isinstance(candidate, dict) and ("reply" in candidate or "actions" in candidate):
            return candidate
        index = raw.find("{", end)
    return None


def _default_repair(messages: list[dict], text: str) -> list[dict]:
    return [
        *messages,
        {"role": "assistant", "content": text},
        {
            "role": "user",
            "content": (
                "Return only the complete JSON object described in the system prompt. "
                "Escape double quotes and newlines inside strings. No prose or code fences."
            ),
        },
    ]


async def complete_json(
    client: ChatModel,
    model: str,
    messages: list[dict],
    *,
    validate: Callable[[dict], Any] | None = None,
    repair: Callable[[str, str], list[dict]] | None = None,
) -> JsonCompletion:
    """Ask for one JSON object; retry an empty reply once and a bad reply once.

    ``validate`` may raise ``ValueError`` to reject a parsed object. ``repair`` builds the
    follow-up messages from the validation issue and the unusable reply text.
    """
    prompt_tokens = 0
    completion_tokens = 0

    async def ask(conversation: list[dict]) -> str:
        nonlocal prompt_tokens, completion_tokens
        result = await client.complete(model, conversation)
        prompt_tokens += int(result.prompt_tokens or 0)
        completion_tokens += int(result.completion_tokens or 0)
        return str(result.content or "")

    text = await ask(messages)
    if not text.strip():
        text = await ask(messages)
    value: Any = None
    issue = ""
    for attempt in range(2):
        parsed = parse_json_object(text)
        if parsed is None:
            issue = "model did not return a JSON object"
        elif validate is None:
            value = parsed
            issue = ""
        else:
            try:
                value = validate(parsed)
                issue = ""
            except ValueError as exc:
                issue = str(exc) or "invalid JSON reply"
        if not issue:
            return JsonCompletion(value, text, prompt_tokens, completion_tokens)
        if attempt:
            break
        follow_up = repair(issue, text) if repair else _default_repair(messages, text)
        try:
            text = await ask(follow_up)
        except ModelError:
            break
    raise ValueError(issue or "model did not return a JSON object")


__all__ = ["JsonCompletion", "complete_json", "parse_json_object"]
