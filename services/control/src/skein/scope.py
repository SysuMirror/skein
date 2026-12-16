"""Machine-readable change scope: path allow/deny rules on one ticket.

A ticket's ``scope`` column holds a JSON object ``{"allow": [...], "deny": [...]}``
of repo-relative path patterns. Patterns are shell-style globs: ``*`` matches any
characters including ``/``, and a bare directory name covers everything under it.
An empty rule set places no restriction — the behaviour every ticket had before
scope existed. Evaluation is pure: the node reports which files changed, and the
control plane (and only the control plane) decides whether they are in scope.
"""

from __future__ import annotations

import fnmatch
import json

ALLOW = "allow"
DENY = "deny"
LIST_LIMIT = 50
PATTERN_CHARS = 200


def normalize(raw: object) -> dict[str, list[str]]:
    """Validate and normalize a scope object. Raises ValueError on a bad shape."""
    if raw is None:
        return {ALLOW: [], DENY: []}
    if not isinstance(raw, dict):
        raise TypeError("scope must be an object with allow and deny lists")
    unknown = sorted(set(raw) - {ALLOW, DENY})
    if unknown:
        raise ValueError(f"scope has unknown field: {unknown[0]}")
    rules: dict[str, list[str]] = {}
    for key in (ALLOW, DENY):
        value = raw.get(key)
        if value is None:
            value = []
        if not isinstance(value, list):
            raise TypeError(f"scope.{key} must be a list of path patterns")
        patterns: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise TypeError(f"scope.{key} must be a list of path patterns")
            pattern = _clean(item)
            if pattern and pattern not in patterns:
                patterns.append(pattern[:PATTERN_CHARS])
            if len(patterns) >= LIST_LIMIT:
                break
        rules[key] = patterns
    return rules


def load(value: object) -> dict[str, list[str]]:
    """Tolerant read of a stored scope column; bad JSON or shape means no rules."""
    raw = value
    if not isinstance(raw, dict):
        try:
            raw = json.loads(str(value or "{}"))
        except ValueError:
            return {ALLOW: [], DENY: []}
    try:
        return normalize(raw)
    except (TypeError, ValueError):
        return {ALLOW: [], DENY: []}


def restricted(rules: dict[str, list[str]]) -> bool:
    """True when the rules narrow what a change may touch."""
    return bool(rules.get(ALLOW) or rules.get(DENY))


def evaluate(rules: object, files: object) -> dict[str, object]:
    """Whether a candidate's changed files satisfy the ticket's scope rules.

    ``files`` is the list of repo-relative paths the node reported, or None when the
    node did not report any (a restricted ticket then cannot be verified).
    """
    scope_rules = load(rules)
    if not restricted(scope_rules):
        return {
            "restricted": False,
            "ok": True,
            "violations": [],
            "unverified": False,
            "files": 0,
        }
    if not isinstance(files, (list, tuple)):
        return {
            "restricted": True,
            "ok": False,
            "violations": [],
            "unverified": True,
            "files": 0,
        }
    changed = sorted({_clean(str(item)) for item in files if str(item).strip()})
    allow = scope_rules[ALLOW]
    deny = scope_rules[DENY]
    violations = [
        path
        for path in changed
        if any(_matches(pattern, path) for pattern in deny)
        or (allow and not any(_matches(pattern, path) for pattern in allow))
    ]
    return {
        "restricted": True,
        "ok": not violations,
        "violations": violations,
        "unverified": False,
        "files": len(changed),
    }


def describe(rules: object) -> str:
    """One-line rendering for prompts and context bundles ('' when unrestricted)."""
    scope_rules = load(rules)
    parts = []
    if scope_rules[ALLOW]:
        parts.append("allowed: " + ", ".join(scope_rules[ALLOW]))
    if scope_rules[DENY]:
        parts.append("do not change: " + ", ".join(scope_rules[DENY]))
    return "; ".join(parts)


def _clean(value: str) -> str:
    cleaned = value.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    # A trailing slash is only a directory marker; a bare directory covers its subtree.
    return cleaned.strip("/")


def _matches(pattern: str, path: str) -> bool:
    if fnmatch.fnmatchcase(path, pattern):
        return True
    base = pattern.rstrip("/")
    return bool(base) and path.startswith(base + "/")
