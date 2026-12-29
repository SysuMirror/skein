"""Model access profile: the single description of how this deployment reaches its AI.

One profile feeds every model consumer: the control-plane clients (Router, reviewers,
summaries, Watchdog, hub intent classification) and the worker coding-agent environment.
The default protocol is OpenAI chat completions; ``anthropic`` selects the Messages
protocol for gateways or coding CLIs that speak it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

PROTOCOLS = ("openai", "anthropic")
DEFAULT_PROTOCOL = "openai"
DEFAULT_MAX_TOKENS = 1200
DEFAULT_TIMEOUT = 90.0

_ENDPOINT_SUFFIXES = {
    "openai": ("/chat/completions",),
    "anthropic": ("/v1/messages", "/messages"),
}


def normalize_model_protocol(raw: object) -> str:
    value = str(raw or DEFAULT_PROTOCOL).strip().lower() or DEFAULT_PROTOCOL
    if value not in PROTOCOLS:
        raise ValueError(f"SKEIN_MODEL_PROTOCOL must be one of {', '.join(PROTOCOLS)}")
    return value


def normalize_base_url(protocol: str, raw: object) -> str:
    """Strip trailing slashes and an explicitly pasted endpoint suffix."""
    base = str(raw or "").strip().rstrip("/")
    if not base:
        return ""
    for suffix in _ENDPOINT_SUFFIXES.get(protocol, ()):
        if base.endswith(suffix):
            base = base[: -len(suffix)].rstrip("/")
            break
    return base


@dataclass(frozen=True)
class ModelProfile:
    """Immutable model connection shared by the control plane and worker agents."""

    protocol: str = DEFAULT_PROTOCOL
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    max_tokens: int = DEFAULT_MAX_TOKENS
    context_tokens: int = 0
    extra_body: dict = field(default_factory=dict)
    timeout: float = DEFAULT_TIMEOUT
    reviewer_model: str = ""
    watchdog_model: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.normalized_base_url and self.api_key)

    @property
    def normalized_base_url(self) -> str:
        return normalize_base_url(self.protocol, self.base_url)

    def model_for(self, role: str = "router") -> str:
        if role == "reviewer":
            return self.reviewer_model or self.model
        if role == "watchdog":
            return self.watchdog_model or self.model
        return self.model


def profile_from_config(config: Any) -> ModelProfile:
    """Build the profile from the parsed control-plane configuration."""
    protocol = normalize_model_protocol(getattr(config, "model_protocol", DEFAULT_PROTOCOL))
    try:
        max_tokens = int(getattr(config, "llm_max_tokens", DEFAULT_MAX_TOKENS) or DEFAULT_MAX_TOKENS)
    except (TypeError, ValueError):
        max_tokens = DEFAULT_MAX_TOKENS
    return ModelProfile(
        protocol=protocol,
        base_url=str(getattr(config, "llm_base", "") or "").strip(),
        api_key=str(getattr(config, "llm_key", "") or "").strip(),
        model=str(getattr(config, "agent_model", "") or "").strip(),
        max_tokens=max(1, max_tokens),
        context_tokens=max(0, int(getattr(config, "llm_context_tokens", 0) or 0)),
        extra_body=dict(getattr(config, "llm_extra_body", {}) or {}),
        reviewer_model=str(getattr(config, "agent_reviewer_model", "") or "").strip(),
        watchdog_model=str(getattr(config, "watchdog_model", "") or "").strip(),
    )


__all__ = [
    "DEFAULT_MAX_TOKENS",
    "DEFAULT_PROTOCOL",
    "DEFAULT_TIMEOUT",
    "PROTOCOLS",
    "ModelProfile",
    "normalize_base_url",
    "normalize_model_protocol",
    "profile_from_config",
]
