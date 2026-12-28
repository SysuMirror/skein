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


# Reasoning models spend the reply budget on thinking before the answer. When a
# first pass stops at the token limit with no visible content, retry once with a
# larger budget instead of failing every Router turn on the same limit.
_MAX_RETRY_TOKENS = 8192


class OpenAICompatModel:
    def __init__(
        self,
        base: str,
        key: str,
        timeout: float = 90.0,
        max_tokens: int = 1200,
        extra_body: dict | None = None,
    ) -> None:
        base = (base or "").strip().rstrip("/")
        if base.endswith("/chat/completions"):
            base = base[: -len("/chat/completions")].rstrip("/")
        self._base = base
        self._key = key
        self._timeout = timeout
        # A reasoning model spends this budget on its thinking before the answer.
        self._max_tokens = max(1, int(max_tokens))
        self._extra_body = dict(extra_body or {})

    @property
    def configured(self) -> bool:
        return bool(self._base and self._key)

    async def _post(self, payload: dict) -> dict:
        try:
            async with httpx.AsyncClient(timeout=self._timeout, trust_env=False) as client:
                response = await client.post(
                    f"{self._base}/chat/completions",
                    headers={"Authorization": f"Bearer {self._key}"},
                    json=payload,
                )
            if response.status_code >= 400:
                detail = response.text.strip().replace("\n", " ")[:300]
                raise ModelError(
                    f"model gateway returned HTTP {response.status_code}"
                    + (f": {detail}" if detail else "")
                )
            data = response.json()
        except ModelError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise ModelError(str(exc)) from exc
        if not isinstance(data, dict):
            raise ModelError("model gateway returned an invalid response")
        return data

    async def complete(self, model: str, messages: list[dict]) -> ChatResult:
        if not self.configured:
            raise ModelError("no model gateway configured")
        payload = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": self._max_tokens,
            **self._extra_body,
        }
        data = await self._post(payload)
        reply, finish = _first_reply(data)
        if (
            not str(reply.get("content") or "").strip()
            and (
                finish == "length"
                or bool(str(reply.get("reasoning_content") or "").strip())
            )
            and self._max_tokens < _MAX_RETRY_TOKENS
        ):
            budget = min(max(self._max_tokens * 4, 4096), _MAX_RETRY_TOKENS)
            data = await self._post({**payload, "max_tokens": budget})
            reply, _ = _first_reply(data)
        usage = data.get("usage") or {}
        return ChatResult(
            content=str(reply.get("content") or ""),
            prompt_tokens=_tokens(usage, "prompt_tokens", "input_tokens"),
            completion_tokens=_tokens(usage, "completion_tokens", "output_tokens"),
        )


def _first_reply(data: dict) -> tuple[dict, str]:
    choices = data.get("choices") or []
    first = choices[0] if choices and isinstance(choices[0], dict) else {}
    reply = first.get("message") if isinstance(first.get("message"), dict) else {}
    return reply, str(first.get("finish_reason") or "")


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
            candidate, _ = decoder.raw_decode(raw, index)
        except ValueError:
            candidate = None
        if isinstance(candidate, dict) and ("reply" in candidate or "actions" in candidate):
            return candidate
        index = raw.find("{", index + 1)
    return None
