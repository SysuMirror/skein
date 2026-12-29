"""Worker coding-agent environment derived from the unified model profile.

The Router, reviews, summaries and every worker use the same AI connection. Workers that
run an external coding-agent CLI receive the connection through standard protocol
environment names unless the operator forwards or configures an explicit override.
"""

from __future__ import annotations

from .profile import ModelProfile


def worker_model_env(profile: ModelProfile) -> dict[str, str]:
    """Environment variables exposing the model profile to a worker coding agent."""
    base = profile.normalized_base_url
    if not (base and profile.api_key):
        return {}
    env = {
        "SKEIN_MODEL_PROTOCOL": profile.protocol,
        "SKEIN_MODEL_BASE_URL": base,
        "SKEIN_MODEL_API_KEY": profile.api_key,
    }
    if profile.model:
        env["SKEIN_MODEL_MODEL"] = profile.model
    if profile.context_tokens > 0:
        # Gateways with custom model IDs: tell Claude Code the real window instead of
        # letting it assume 1M tokens for an unrecognized ID.
        env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = str(profile.context_tokens)
    if profile.protocol == "anthropic":
        env["ANTHROPIC_BASE_URL"] = base
        env["ANTHROPIC_AUTH_TOKEN"] = profile.api_key
        env["ANTHROPIC_API_KEY"] = profile.api_key
        if profile.model:
            env["ANTHROPIC_MODEL"] = profile.model
    else:
        env["OPENAI_BASE_URL"] = base
        env["OPENAI_API_KEY"] = profile.api_key
        if profile.model:
            env["OPENAI_MODEL"] = profile.model
    return env


__all__ = ["worker_model_env"]
