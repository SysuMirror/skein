"""Unified model access layer.

Layers: ``profile`` describes the connection (protocol, URL, key, model, role models),
``clients`` adapts the wire protocols behind one ``ChatModel`` interface, ``json_reply``
extracts structured JSON replies with bounded repair, and ``worker_env`` projects the same
profile into the environment of external worker coding agents. Every control-plane model
consumer and every worker resolves its model access through this package.
"""

from __future__ import annotations

from .clients import (
    AnthropicCompatModel,
    ChatModel,
    ChatResult,
    ModelError,
    OpenAICompatModel,
    build_model_client,
)
from .json_reply import JsonCompletion, complete_json, parse_json_object
from .profile import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_PROTOCOL,
    PROTOCOLS,
    ModelProfile,
    normalize_base_url,
    normalize_model_protocol,
    profile_from_config,
)
from .worker_env import worker_model_env

__all__ = [
    "DEFAULT_MAX_TOKENS",
    "DEFAULT_PROTOCOL",
    "PROTOCOLS",
    "AnthropicCompatModel",
    "ChatModel",
    "ChatResult",
    "JsonCompletion",
    "ModelError",
    "ModelProfile",
    "OpenAICompatModel",
    "build_model_client",
    "complete_json",
    "normalize_base_url",
    "normalize_model_protocol",
    "parse_json_object",
    "profile_from_config",
    "worker_model_env",
]
