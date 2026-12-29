"""Model protocol adapters behind one ``ChatModel`` interface.

Both adapters share HTTP error mapping, base-URL normalization, usage extraction and
the reasoning-budget retry; only the request shape and response decoding differ.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from .profile import DEFAULT_MAX_TOKENS, DEFAULT_TIMEOUT, ModelProfile, normalize_base_url

# Reasoning models spend the reply budget on thinking before the answer. When a
# first pass stops at the token limit with no visible content, retry once with a
# larger budget instead of failing every turn on the same limit.
_MAX_RETRY_TOKENS = 8192


class ModelError(RuntimeError):
    """The gateway did not return a usable response."""


@dataclass(frozen=True)
class ChatResult:
    content: str
    prompt_tokens: int = 0
    completion_tokens: int = 0


class ChatModel(Protocol):
    async def complete(self, model: str, messages: list[dict]) -> ChatResult: ...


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


def _retry_budget(current: int) -> int | None:
    if current >= _MAX_RETRY_TOKENS:
        return None
    return min(max(current * 4, 4096), _MAX_RETRY_TOKENS)


class _CompatModel:
    """Shared transport: POST one JSON body, map errors, retry reasoning truncation."""

    protocol = "openai"

    def __init__(
        self,
        base: str,
        key: str,
        timeout: float = DEFAULT_TIMEOUT,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        extra_body: dict | None = None,
    ) -> None:
        self._base = normalize_base_url(self.protocol, base)
        self._key = (key or "").strip()
        self._timeout = timeout
        self._max_tokens = max(1, int(max_tokens))
        self._extra_body = dict(extra_body or {})

    @property
    def configured(self) -> bool:
        return bool(self._base and self._key)

    @property
    def base_url(self) -> str:
        return self._base

    def _endpoint(self) -> str:
        raise NotImplementedError

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def _payload(self, model: str, messages: list[dict], max_tokens: int) -> dict[str, Any]:
        raise NotImplementedError

    def _decode(self, data: dict[str, Any]) -> tuple[ChatResult, bool]:
        """Return the reply and whether empty content came from reasoning/truncation."""
        raise NotImplementedError

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self._timeout, trust_env=False) as client:
                response = await client.post(
                    self._endpoint(), headers=self._headers(), json=payload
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
            raise ModelError(str(exc) or type(exc).__name__) from exc
        if not isinstance(data, dict):
            raise ModelError("model gateway returned an invalid response")
        return data

    async def complete(self, model: str, messages: list[dict]) -> ChatResult:
        if not self.configured:
            raise ModelError("no model gateway configured")
        data = await self._post(self._payload(model, messages, self._max_tokens))
        result, reasoning_empty = self._decode(data)
        budget = _retry_budget(self._max_tokens)
        if not result.content.strip() and reasoning_empty and budget is not None:
            data = await self._post(self._payload(model, messages, budget))
            result, _ = self._decode(data)
        return result


class OpenAICompatModel(_CompatModel):
    """OpenAI-compatible chat completions (the default protocol)."""

    protocol = "openai"

    def _endpoint(self) -> str:
        return f"{self._base}/chat/completions"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key}"}

    def _payload(self, model: str, messages: list[dict], max_tokens: int) -> dict[str, Any]:
        return {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": max_tokens,
            **self._extra_body,
        }

    def _decode(self, data: dict[str, Any]) -> tuple[ChatResult, bool]:
        choices = data.get("choices") or []
        first = choices[0] if choices and isinstance(choices[0], dict) else {}
        reply = first.get("message") if isinstance(first.get("message"), dict) else {}
        usage = data.get("usage") or {}
        content = str(reply.get("content") or "")
        thinking = bool(str(reply.get("reasoning_content") or "").strip())
        truncated = str(first.get("finish_reason") or "") == "length"
        return (
            ChatResult(
                content=content,
                prompt_tokens=_tokens(usage, "prompt_tokens", "input_tokens"),
                completion_tokens=_tokens(usage, "completion_tokens", "output_tokens"),
            ),
            bool(thinking or truncated),
        )


def _split_anthropic_messages(messages: list[dict]) -> tuple[str, list[dict[str, str]]]:
    system_parts: list[str] = []
    conversation: list[dict[str, str]] = []
    for message in messages or []:
        role = str(message.get("role") or "user")
        content = message.get("content")
        if isinstance(content, list):
            content = " ".join(
                str(part.get("text") or "") if isinstance(part, dict) else str(part)
                for part in content
            )
        text = str(content if content is not None else "")
        if role == "system":
            if text:
                system_parts.append(text)
            continue
        conversation.append(
            {"role": "assistant" if role == "assistant" else "user", "content": text}
        )
    if not conversation:
        conversation.append({"role": "user", "content": "(no message)"})
    return "\n\n".join(system_parts), conversation


class AnthropicCompatModel(_CompatModel):
    """Anthropic-compatible Messages API (for coding CLIs and gateways that speak it)."""

    protocol = "anthropic"

    def _endpoint(self) -> str:
        return f"{self._base}/v1/messages"

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": self._key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }

    def _payload(self, model: str, messages: list[dict], max_tokens: int) -> dict[str, Any]:
        system, conversation = _split_anthropic_messages(messages)
        payload: dict[str, Any] = {
            "model": model,
            "messages": conversation,
            "temperature": 0.2,
            "max_tokens": max_tokens,
        }
        if system:
            payload["system"] = system
        payload.update(self._extra_body)
        return payload

    def _decode(self, data: dict[str, Any]) -> tuple[ChatResult, bool]:
        blocks = data.get("content")
        thinking = False
        if isinstance(blocks, str):
            text = blocks
        else:
            parts: list[str] = []
            for block in blocks if isinstance(blocks, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
                elif block.get("type") in ("thinking", "reasoning"):
                    thinking = True
            text = "".join(parts)
        usage = data.get("usage") or {}
        truncated = str(data.get("stop_reason") or "") == "max_tokens"
        return (
            ChatResult(
                content=text,
                prompt_tokens=_tokens(usage, "input_tokens", "prompt_tokens"),
                completion_tokens=_tokens(usage, "output_tokens", "completion_tokens"),
            ),
            bool(thinking or truncated),
        )


def build_model_client(profile: ModelProfile) -> ChatModel:
    """Create the protocol adapter for a profile."""
    options = {
        "timeout": profile.timeout,
        "max_tokens": profile.max_tokens,
        "extra_body": profile.extra_body,
    }
    if profile.protocol == "anthropic":
        return AnthropicCompatModel(profile.base_url, profile.api_key, **options)
    if profile.protocol == "openai":
        return OpenAICompatModel(profile.base_url, profile.api_key, **options)
    raise ValueError(f"unknown model protocol: {profile.protocol}")


__all__ = [
    "AnthropicCompatModel", "ChatModel", "ChatResult", "ModelError", "OpenAICompatModel",
    "build_model_client",
]
