"""Secret-pattern redaction at the ingress boundary.

Channel text, event payloads and memory notes are redacted before they are stored, put in the
Router context or written to logs. It is a best-effort pattern filter, not a guarantee: the real
boundary is that credentials never enter these paths to begin with.
"""

from __future__ import annotations

import re
from typing import Any

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-]{8,}"), r"\1[redacted]"),
    (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_\-]{8,}\b"), "[redacted-key]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}\b"), "[redacted-key]"),
    (
        re.compile(
            r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|token|secret|password|passwd|pwd)"
            r"(\s*[=:]\s*)(?!\[redacted)([^\s,;\"'<>]{4,})"
        ),
        r"\1\2[redacted]",
    ),
    (re.compile(r"\b[A-Fa-f0-9]{32,}\b"), "[redacted-hex]"),
)


def redact_text(text: object) -> str:
    value = str(text or "")
    for pattern, replacement in _PATTERNS:
        value = pattern.sub(replacement, value)
    return value


_SENSITIVE_KEY = re.compile(
    r"(?i)(?:^|[_-])(?:api[_-]?key|key|token|secret|password|passwd|pwd|authorization|credential)s?(?:$|[_-])"
)


def _sensitive_key(key: object) -> bool:
    return bool(_SENSITIVE_KEY.search(str(key or "")))


def redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item) for item in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if _sensitive_key(name) and isinstance(item, (str, int, float)):
                out[name] = "[redacted]"
            else:
                out[name] = redact_value(item)
        return out
    return value


__all__ = ["redact_text", "redact_value"]
