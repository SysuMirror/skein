"""Per-ticket execution overrides: verify command, timeouts, token budget, strict tools.

A ticket's ``execution`` column holds a JSON object overriding node-level worker settings for
that one ticket. Empty fields fall back to the node's defaults; the node clamps a requested
timeout down to its own configured ceiling and can only tighten the tool policy, never loosen
it. Normalization and description are pure; the node applies the effective settings.
"""

from __future__ import annotations

import json
from typing import Any

VERIFY_COMMAND_CHARS = 500
TASK_TIMEOUT_MIN_MS = 30_000
TASK_TIMEOUT_MAX_MS = 3_600_000
VERIFY_TIMEOUT_MIN_MS = 10_000
VERIFY_TIMEOUT_MAX_MS = 1_800_000
TOKEN_BUDGET_MIN = 10_000
TOKEN_BUDGET_MAX = 100_000_000

FIELDS = (
    "verify_command",
    "task_timeout_ms",
    "verify_timeout_ms",
    "token_budget",
    "strict_tools",
)
_TIMEOUT_BOUNDS = {
    "task_timeout_ms": (TASK_TIMEOUT_MIN_MS, TASK_TIMEOUT_MAX_MS),
    "verify_timeout_ms": (VERIFY_TIMEOUT_MIN_MS, VERIFY_TIMEOUT_MAX_MS),
}


def normalize(raw: object) -> dict[str, Any]:
    """Validate and normalize an execution object. Raises TypeError/ValueError on a bad shape."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise TypeError("execution must be an object")
    unknown = sorted(set(raw) - set(FIELDS))
    if unknown:
        raise ValueError(f"execution has unknown field: {unknown[0]}")
    rules: dict[str, Any] = {}
    if raw.get("verify_command") is not None:
        value = raw["verify_command"]
        if not isinstance(value, str):
            raise TypeError("execution.verify_command must be a string")
        command = " ".join(value.split())
        if len(command) > VERIFY_COMMAND_CHARS:
            raise ValueError(
                f"execution.verify_command is at most {VERIFY_COMMAND_CHARS} characters"
            )
        if command:
            rules["verify_command"] = command
    for key, (low, high) in _TIMEOUT_BOUNDS.items():
        if raw.get(key) is None:
            continue
        value = raw[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"execution.{key} must be an integer in milliseconds")
        if not low <= value <= high:
            raise ValueError(f"execution.{key} must be between {low} and {high} ms")
        rules[key] = value
    if raw.get("token_budget") is not None:
        value = raw["token_budget"]
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError("execution.token_budget must be an integer")
        if not TOKEN_BUDGET_MIN <= value <= TOKEN_BUDGET_MAX:
            raise ValueError(
                f"execution.token_budget must be between {TOKEN_BUDGET_MIN} and {TOKEN_BUDGET_MAX}"
            )
        rules["token_budget"] = value
    if raw.get("strict_tools") is not None:
        if not isinstance(raw["strict_tools"], bool):
            raise TypeError("execution.strict_tools must be a bool")
        # The node's own strict switch is a ceiling; a ticket can tighten but never loosen.
        if raw["strict_tools"]:
            rules["strict_tools"] = True
    return rules


def load(value: object) -> dict[str, Any]:
    """Tolerant read of a stored execution column; bad JSON or shape means no overrides."""
    raw = value
    if not isinstance(raw, dict):
        try:
            raw = json.loads(str(value or "{}"))
        except ValueError:
            return {}
    try:
        return normalize(raw)
    except (TypeError, ValueError):
        return {}


def describe(rules: object) -> str:
    """One-line rendering for prompts and context bundles ('' when there are no overrides)."""
    loaded = load(rules)
    parts: list[str] = []
    if loaded.get("verify_command"):
        parts.append("verify: " + loaded["verify_command"])
    if loaded.get("task_timeout_ms"):
        parts.append(f"task timeout {loaded['task_timeout_ms'] // 1000}s")
    if loaded.get("verify_timeout_ms"):
        parts.append(f"verify timeout {loaded['verify_timeout_ms'] // 1000}s")
    if loaded.get("token_budget"):
        parts.append(f"token budget {loaded['token_budget']} tokens")
    if loaded.get("strict_tools"):
        parts.append("strict tools")
    return "; ".join(parts)
