"""One model client for the Router and any other control-plane model call.

The gateway is OpenAI-compatible. The control plane never stores a model name as a default;
an empty base or key means no model is configured, and the caller must degrade gracefully.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

import httpx


class ModelError(RuntimeError):
    """The gateway did not return a usable response."""


@dataclass(frozen=True)
class ChatResult:
    content: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


class ChatModel(Protocol):
    async def complete(self, model: str, messages: list[dict]) -> ChatResult: ...


class OpenAICompatModel:
    def __init__(self, base: str, key: str, timeout: float = 90.0) -> None:
        self._base = base.rstrip("/")
        self._key = key
        self._timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self._base and self._key)

    async def complete(self, model: str, messages: list[dict]) -> ChatResult:
        if not self.configured:
            raise ModelError("no model gateway configured")
        payload = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": 1200,
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout, trust_env=False) as client:
                response = await client.post(
                    f"{self._base}/chat/completions",
                    headers={"Authorization": f"Bearer {self._key}"},
                    json=payload,
                )
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ModelError(str(exc)) from exc
        choices = data.get("choices") or []
        reply = (
            choices[0].get("message") or {}
            if choices and isinstance(choices[0], dict)
            else {}
        )
        usage = data.get("usage") or {}
        return ChatResult(
            content=str(reply.get("content") or ""),
            prompt_tokens=_tokens(usage, "prompt_tokens", "input_tokens"),
            completion_tokens=_tokens(usage, "completion_tokens", "output_tokens"),
        )


def _tokens(usage: Any, *names: str) -> int:
    if not isinstance(usage, dict):
        return 0
    for name in names:
        try:
            value = int(usage.get(name) or 0)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return 0


def parse_json_object(text: str) -> dict | None:
    """Parse a JSON object from a model reply, tolerating a Markdown code fence."""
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
            return None
    return data if isinstance(data, dict) else None
