"""Architecture model helpers over ``.arch/*.mmd`` (ADD / arch-model conventions).

The living architecture model is a set of plain Mermaid diagrams under ``.arch/``:
the architecture layer (``context`` / ``domain`` / ``flow``) states boundaries and
intent, the implementation layer (``impl/``) states state machines, protocols,
contracts and data shapes. Review discussion lives in ``%% @review`` / ``%% @reply``
Mermaid comments at the end of each diagram. This module reads those files, parses
annotations, extracts entities, computes structural + line diffs between revisions
and builds the bounded context a worker brief embeds once modeling is complete.

Pure standard library. It only reads files and git object contents; it never
executes repository code.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Any

ARCH_DIR = ".arch"
EVOLVE_DIR = ".evolve"

MAX_DIAGRAMS = 200
MAX_DIAGRAM_CHARS = 64 * 1024
MAX_SNAPSHOT_CHARS = 2 * 1024 * 1024
MAX_BRIEF_CHARS = 6000
_DIFF_GUARD = 360_000

DIAGRAM_KINDS = ("OVERVIEW", "DOMAIN", "CLASS", "DATA", "FLOW", "SEQUENCE", "STATE", "OTHER")
ANNOTATION_KINDS = ("proposal", "impl", "question", "design", "commonality", "accidental", "drift")

REVIEW_LINE = re.compile(r"^\s*%%\s*@review\b(.*)$", re.IGNORECASE)
REPLY_LINE = re.compile(r"^\s*%%\s*@reply\b(.*)$", re.IGNORECASE)

_KIND_ALIASES = {
    "proposal": "proposal", "intent": "proposal", "rationale": "proposal",
    "tradeoff": "proposal", "decision": "proposal", "change": "proposal",
    "design-intent": "proposal",
    "impl": "impl", "todo": "impl", "pending-impl": "impl", "implement": "impl",
    "code-todo": "impl", "handoff": "impl",
    "drift": "drift", "mismatch": "drift", "bug": "drift", "code-drift": "drift",
    "blocker": "drift", "impl-blocker": "drift",
    "commonality": "commonality", "duplicate": "commonality", "duplication": "commonality",
    "reuse": "commonality", "abstract": "commonality",
    "accidental": "accidental", "bloat": "accidental", "overdesign": "accidental",
    "over-abstraction": "accidental", "shallow": "accidental", "wrapper": "accidental",
    "shuffling": "accidental", "complexity-shift": "accidental",
    "question": "question", "note": "question", "ask": "question",
    "design": "design", "warning": "design", "suggestion": "design",
}


# ---------------------------------------------------------------------------
# Paths and diagram classification
# ---------------------------------------------------------------------------


def normalize_path(raw: str) -> str:
    """Validate a path relative to ``.arch/``; only ``.mmd`` files are accepted."""
    text = str(raw or "").strip().replace("\\", "/")
    if not text or "\0" in text:
        raise ValueError("diagram path must not be empty")
    text = text.removeprefix("./")
    if text == ARCH_DIR:
        text = ""
    else:
        text = text.removeprefix(ARCH_DIR + "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:/", text):
        raise ValueError("diagram path must be relative to .arch/")
    parts = [part for part in text.split("/") if part]
    if not parts or any(part in (".", "..") for part in parts):
        raise ValueError("diagram path escapes .arch/")
    clean = "/".join(parts)
    if not clean.lower().endswith(".mmd"):
        raise ValueError("only .mmd diagrams are supported")
    return clean


def diagram_kind(relative_path: str) -> str:
    """Infer the diagram kind from its file name (directory carries structure).

    English names stay supported for existing repositories; new architecture-layer
    models use the Chinese names (全景边界 / 领域概念 / 业务流-<场景>).
    """
    base = str(relative_path).split("/")[-1].lower()
    stem = base.removesuffix(".mmd")
    if stem in ("context", "overview") or stem.startswith(("context-", "overview-")) or (
        stem in ("全景边界", "全景", "上下文", "上下文边界", "总览")
        or stem.startswith(("全景边界-", "全景-", "上下文-", "上下文边界-"))
    ):
        return "OVERVIEW"
    if stem == "domain" or stem.startswith("domain-") or (
        stem in ("领域概念", "领域", "领域模型") or stem.startswith(("领域概念-", "领域-"))
    ):
        return "DOMAIN"
    if stem == "class" or stem.startswith("class-") or (
        stem in ("组件契约", "类图") or stem.startswith(("组件契约-", "类图-"))
    ):
        return "CLASS"
    if stem in ("dto", "schema", "er", "data") or stem.startswith(
        ("dto-", "schema-", "er-", "data-")
    ) or (
        stem in ("数据契约", "表结构", "存储结构", "数据结构", "数据模型")
        or stem.startswith(("数据契约-", "表结构-", "存储结构-", "数据结构-", "数据模型-"))
    ):
        return "DATA"
    if stem == "flow" or stem.startswith("flow-") or (
        stem in ("业务流", "业务流程", "流程") or stem.startswith(("业务流-", "业务流程-", "流程-"))
    ):
        return "FLOW"
    if stem in ("seq", "sequence") or stem.startswith(("seq-", "sequence-")) or (
        stem in ("时序", "时序图", "协议时序", "交互时序")
        or stem.startswith(("时序-", "时序图-", "协议时序-", "交互时序-"))
    ):
        return "SEQUENCE"
    if stem == "state" or stem.startswith("state-") or (
        stem in ("状态机", "状态") or stem.startswith(("状态机-", "状态-"))
    ):
        return "STATE"
    return "OTHER"


def diagram_layer(relative_path: str) -> str:
    """``impl`` when any directory segment is ``impl``; otherwise ``architecture``."""
    parts = PurePosixPath(str(relative_path)).parts
    return "impl" if "impl" in parts[:-1] else "architecture"


# ---------------------------------------------------------------------------
# Inline review annotations (`%% @review` / `%% @reply`)
# ---------------------------------------------------------------------------


def _tokens(meta: str) -> tuple[dict[str, str], list[str]]:
    fields: dict[str, str] = {}
    bare: list[str] = []
    for token in meta.split():
        if "=" in token and token.index("=") > 0:
            key, _, value = token.partition("=")
            fields[key.strip().lower()] = value.strip()
        else:
            bare.append(token)
    return fields, bare


def _clean_message(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.replace("\r", " ").replace("\n", " ")).strip()


def _sanitize_id(raw: str | None) -> str | None:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "", str(raw or "").strip())
    return cleaned or None


def _sanitize_author(raw: str | None) -> str:
    cleaned = re.sub(r"[\s|=,\r\n\t\x00-\x1f]", "", str(raw or "human").strip())[:64]
    return cleaned or "human"


def _sanitize_targets(items: Iterable[str]) -> list[str]:
    seen: list[str] = []
    for item in items:
        token = re.sub(r"[\r\n|,]", "", str(item).strip().lstrip("@")).strip()
        if not token:
            continue
        if token.lower() == "diagram":
            return ["diagram"]
        if token not in seen:
            seen.append(token)
    return seen or ["diagram"]


def normalize_kind(raw: str | None) -> str:
    value = (raw or "").strip().lower()
    return _KIND_ALIASES.get(value, "design")


def normalize_status(raw: str | None) -> str:
    value = (raw or "").strip().lower()
    return "resolved" if value in ("resolved", "done", "closed") else "open"


def is_annotation_line(line: str) -> bool:
    return bool(REVIEW_LINE.match(line) or REPLY_LINE.match(line))


def strip_annotations(mermaid: str) -> str:
    """Remove annotation comment lines so body diffs ignore review chatter."""
    text = str(mermaid or "")
    if "@review" not in text and "@reply" not in text:
        return re.sub(r"[ \t]*(\r?\n)*$", "", text)
    kept = [line for line in re.split(r"\r?\n", text) if not is_annotation_line(line)]
    while kept and kept[-1].strip() == "":
        kept.pop()
    return "\n".join(kept)


def _parse_annotation(line: str, line_number: int) -> dict[str, Any] | None:
    match = REVIEW_LINE.match(line)
    if match is None:
        return None
    body = (match.group(1) or "").strip()
    if not body:
        return None
    meta, _, raw_message = body.partition("|")
    fields, bare = _tokens(meta)
    raw_targets = (
        fields.get("targets") or fields.get("target") or fields.get("nodes")
        or fields.get("node") or next((t for t in bare if t.startswith("@")), "diagram")
    )
    message = _clean_message(raw_message if raw_message.strip() else " ".join(
        t for t in bare if not t.startswith("@")
    ))
    return {
        "id": _sanitize_id(fields.get("id")) or f"line-{line_number}",
        "author": _sanitize_author(fields.get("author") or "ai"),
        "kind": normalize_kind(fields.get("kind") or fields.get("type")),
        "status": normalize_status(fields.get("status")),
        "targets": _sanitize_targets(raw_targets.split(",")),
        "message": message,
        "replies": [],
        "line": line_number,
    }


def _parse_reply(line: str, line_number: int) -> dict[str, Any] | None:
    match = REPLY_LINE.match(line)
    if match is None:
        return None
    body = (match.group(1) or "").strip()
    if not body:
        return None
    meta, _, raw_message = body.partition("|")
    fields, bare = _tokens(meta)
    to = _sanitize_id(fields.get("to") or fields.get("id") or fields.get("parent") or (
        bare[0] if bare else None
    ))
    if to is None:
        return None
    message = _clean_message(raw_message if raw_message.strip() else " ".join(bare[1:]))
    if not message:
        return None
    return {"to": to, "author": _sanitize_author(fields.get("author") or "human"),
            "message": message, "line": line_number}


def parse_annotations(mermaid: str) -> list[dict[str, Any]]:
    """Parse all ``%% @review`` annotations with threaded ``%% @reply`` children."""
    text = str(mermaid or "")
    if "@review" not in text:
        return []
    annotations: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for number, line in enumerate(re.split(r"\r?\n", text), start=1):
        parsed = _parse_annotation(line, number)
        if parsed is not None:
            annotations.append(parsed)
            by_id.setdefault(parsed["id"], parsed)
            continue
        reply = _parse_reply(line, number)
        if reply is not None:
            parent = by_id.get(reply["to"])
            if parent is not None:
                parent["replies"].append(
                    {"author": reply["author"], "message": reply["message"], "line": reply["line"]}
                )
    return annotations


def annotation_counts(mermaid: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in parse_annotations(mermaid):
        if item["status"] == "open":
            counts[item["kind"]] = counts.get(item["kind"], 0) + 1
    return counts


# ---------------------------------------------------------------------------
# Structural entity extraction (flowchart / class / state / sequence / er)
# ---------------------------------------------------------------------------


def _clean_label(raw: str) -> str:
    text = re.sub(r"<br\s*/?>", " ", raw, flags=re.IGNORECASE)
    text = re.sub(r'^["\'`]+|["\'`]+$', "", text)
    return re.sub(r"\s+", " ", text).strip()


def _diagram_family(body: str) -> str:
    for line in body.splitlines():
        trimmed = line.strip()
        if not trimmed or trimmed.startswith("%%"):
            continue
        if re.match(r"^(?:flowchart|graph)\b", trimmed, re.IGNORECASE):
            return "flowchart"
        if re.match(r"^classDiagram\b", trimmed, re.IGNORECASE):
            return "class"
        if re.match(r"^stateDiagram(?:-v2)?\b", trimmed, re.IGNORECASE):
            return "state"
        if re.match(r"^sequenceDiagram\b", trimmed, re.IGNORECASE):
            return "sequence"
        if re.match(r"^erDiagram\b", trimmed, re.IGNORECASE):
            return "er"
        return "other"
    return "other"


def _upsert(
    table: dict[str, dict[str, str]],
    entity_id: str,
    label: str,
    signature: str | None = None,
) -> None:
    clean_id = entity_id.strip()
    if not clean_id:
        return
    clean_lbl = _clean_label(label) or clean_id
    sig = (signature if signature is not None else clean_lbl).strip()
    bare_ref = clean_lbl == clean_id and signature is None
    existing = table.get(clean_id)
    if existing is None:
        table[clean_id] = {"id": clean_id, "label": clean_lbl, "signature": sig}
        return
    if bare_ref:
        return
    if (existing["label"] == existing["id"] and clean_lbl != clean_id) or len(sig) > len(
        existing["signature"]
    ):
        table[clean_id] = {"id": clean_id, "label": clean_lbl, "signature": sig}


_FLOW_KEYWORDS = {
    "flowchart", "graph", "subgraph", "end", "direction", "style", "classDef", "class",
    "click", "linkStyle",
}
_FLOW_SHAPES = [
    re.compile(r"\b([A-Za-z_][A-Za-z0-9_-]*)\s*\[\(([^)]*)\)\]"),
    re.compile(r"\b([A-Za-z_][A-Za-z0-9_-]*)\s*\(\[([^\]]*)\]\)"),
    re.compile(r"\b([A-Za-z_][A-Za-z0-9_-]*)\s*\(\(([^)]*)\)\)"),
    re.compile(r"\b([A-Za-z_][A-Za-z0-9_-]*)\s*\[\[([^\]]*)\]\]"),
    re.compile(r"\b([A-Za-z_][A-Za-z0-9_-]*)\s*\{\{([^}]*)\}\}"),
    re.compile(r"\b([A-Za-z_][A-Za-z0-9_-]*)\s*\[\/([^/\]]*)\/\]"),
    re.compile(r"\b([A-Za-z_][A-Za-z0-9_-]*)\s*\[([^\]]*)\]"),
    re.compile(r"\b([A-Za-z_][A-Za-z0-9_-]*)\s*\{([^}]*)\}"),
    re.compile(r"\b([A-Za-z_][A-Za-z0-9_-]*)\s*\(([^)]*)\)"),
]


def _extract_flowchart(body: str) -> dict[str, dict[str, str]]:
    table: dict[str, dict[str, str]] = {}
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith("%%"):
            continue
        if re.match(
            r"^(?:flowchart|graph|direction|style|classDef|class|click|linkStyle|end)\b",
            line,
            re.IGNORECASE,
        ):
            continue
        sub = re.match(
            r'^subgraph\s+([A-Za-z_][A-Za-z0-9_-]*)(?:\s*\[([^\]]*)\]|\s+"([^"]*)")?',
            line,
            re.IGNORECASE,
        )
        if sub is not None:
            sub_id = sub.group(1)
            sub_label = sub.group(2) or sub.group(3) or sub_id
            _upsert(table, sub_id, sub_label, f"subgraph:{_clean_label(sub_label)}")
            continue
        for pattern in _FLOW_SHAPES:
            for match in pattern.finditer(line):
                entity = match.group(1)
                if entity in _FLOW_KEYWORDS:
                    continue
                _upsert(table, entity, match.group(2) or entity)
        parts = re.split(r"\s*(?:<-->|-->|-\.->|==>|---|-\.-)\s*(?:\|[^|]*\|\s*)?", line)
        if len(parts) >= 2:
            for part in parts:
                bare = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*)\b", part.strip())
                if bare is not None and bare.group(1) not in _FLOW_KEYWORDS:
                    _upsert(table, bare.group(1), bare.group(1))
    return table


def _extract_class(body: str) -> dict[str, dict[str, str]]:
    table: dict[str, dict[str, str]] = {}
    active: tuple[str, list[str]] | None = None
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith("%%"):
            continue
        if active is not None:
            if line == "}":
                member_text = " ; ".join(active[1])
                _upsert(table, active[0], active[0],
                        f"{active[0]} {{ {member_text} }}" if member_text else active[0])
                active = None
            else:
                active[1].append(line)
            continue
        block = re.match(
            r'^class\s+([A-Za-z_][A-Za-z0-9_-]*)(?:\s*~[^~]*~)?(?:\s+"([^"]*)")?\s*\{', line
        )
        if block is not None:
            if line.endswith("}"):
                _upsert(table, block.group(1), block.group(2) or block.group(1), block.group(1))
            else:
                active = (block.group(1), [])
            continue
        single = re.match(r'^class\s+([A-Za-z_][A-Za-z0-9_-]*)(?:\s+"([^"]*)")?', line)
        if single is not None:
            _upsert(table, single.group(1), single.group(2) or single.group(1))
            continue
        member = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.+)$", line)
        if member is not None:
            entity, rest = member.group(1), member.group(2)
            previous = table.get(entity)
            sig = f"{previous['signature']} ; {rest}" if previous else f"{entity} : {rest}"
            _upsert(table, entity, previous["label"] if previous else entity, sig)
    return table


def _extract_state(body: str) -> dict[str, dict[str, str]]:
    table: dict[str, dict[str, str]] = {}
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith("%%"):
            continue
        if re.match(
            r"^(?:stateDiagram(?:-v2)?|direction|note|end\s+note|\}|style|classDef|class)\b",
            line,
            re.IGNORECASE,
        ):
            continue
        alias = re.match(r'^state\s+"([^"]+)"\s+as\s+([A-Za-z_][A-Za-z0-9_-]*)', line)
        if alias is not None:
            _upsert(table, alias.group(2), alias.group(1))
            continue
        composite = re.match(r"^state\s+([A-Za-z_][A-Za-z0-9_-]*)\s*\{", line)
        if composite is not None:
            _upsert(table, composite.group(1), composite.group(1))
            continue
        desc = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.+)$", line)
        if desc is not None:
            _upsert(table, desc.group(1), desc.group(2))
            continue
        trans = re.match(r"^(\[\*\]|[A-Za-z_][A-Za-z0-9_-]*)\s*-->\s*(\[\*\]|[A-Za-z_][A-Za-z0-9_-]*)", line)
        if trans is not None:
            for name in (trans.group(1), trans.group(2)):
                if name != "[*]":
                    _upsert(table, name, name)
    return table


def _extract_sequence(body: str) -> dict[str, dict[str, str]]:
    table: dict[str, dict[str, str]] = {}
    step = 0
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith("%%"):
            continue
        if re.match(
            r"^(?:sequenceDiagram|autonumber|activate|deactivate|Note|alt|else|opt|loop|par"
            r"|and|critical|option|break|rect|end)\b",
            line,
            re.IGNORECASE,
        ):
            continue
        part = re.match(
            r"^(?:participant|actor)\s+([A-Za-z_][A-Za-z0-9_-]*)(?:\s+as\s+(.+))?$",
            line,
            re.IGNORECASE,
        )
        if part is not None:
            _upsert(table, part.group(1), part.group(2) or part.group(1))
            continue
        msg = re.match(
            r"^([A-Za-z_][A-Za-z0-9_-]*)\s*(?:->>|-->>|->|-->|-x|--x|-\)|--\))\s*[+-]?"
            r"([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.*)$",
            line,
        )
        if msg is not None:
            step += 1
            _upsert(table, msg.group(1), msg.group(1))
            _upsert(table, msg.group(2), msg.group(2))
            step_text = _clean_label(msg.group(3) or "")
            _upsert(table, f"#{step}", step_text or f"#{step}",
                    f"{msg.group(1)}->{msg.group(2)}:{step_text}")
    return table


def _extract_er(body: str) -> dict[str, dict[str, str]]:
    table: dict[str, dict[str, str]] = {}
    active: tuple[str, list[str]] | None = None
    for raw in body.splitlines():
        line = raw.strip()
        if not line or line.startswith("%%"):
            continue
        if re.match(r"^(?:erDiagram|direction)\b", line, re.IGNORECASE):
            continue
        if active is not None:
            if line == "}":
                fields = " ; ".join(active[1])
                _upsert(table, active[0], active[0],
                        f"{active[0]} {{ {fields} }}" if fields else active[0])
                active = None
            else:
                active[1].append(re.sub(r"\s+", " ", line))
            continue
        block = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*\{$", line)
        if block is not None:
            active = (block.group(1), [])
            continue
        rel = re.match(
            r"^([A-Za-z_][A-Za-z0-9_-]*)\s+[|}o][|o-]--[|o-][|{o]\s+"
            r"([A-Za-z_][A-Za-z0-9_-]*)\s*:",
            line,
        )
        if rel is not None:
            _upsert(table, rel.group(1), rel.group(1))
            _upsert(table, rel.group(2), rel.group(2))
    return table


def extract_entities(mermaid: str) -> dict[str, dict[str, str]]:
    """Extract diagram entities (id -> {id, label, signature}) for structural diffs."""
    body = strip_annotations(mermaid)
    family = _diagram_family(body)
    extractors = {
        "flowchart": _extract_flowchart, "class": _extract_class, "state": _extract_state,
        "sequence": _extract_sequence, "er": _extract_er,
    }
    extractor = extractors.get(family)
    return extractor(body) if extractor else {}


# ---------------------------------------------------------------------------
# Diffs
# ---------------------------------------------------------------------------


def compute_line_diff(base_text: str, current_text: str) -> dict[str, Any]:
    a = base_text.splitlines() if base_text else []
    b = current_text.splitlines() if current_text else []
    if len(a) * len(b) > _DIFF_GUARD:
        lines = [
            *({"type": "del", "text": text, "old_line": i + 1} for i, text in enumerate(a)),
            *({"type": "add", "text": text, "new_line": j + 1} for j, text in enumerate(b)),
        ]
        return {"lines": lines, "added_lines": len(b), "removed_lines": len(a)}
    m, n = len(a), len(b)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m - 1, -1, -1):
        row, next_row = dp[i], dp[i + 1]
        for j in range(n - 1, -1, -1):
            row[j] = next_row[j + 1] + 1 if a[i] == b[j] else max(next_row[j], row[j + 1])
    lines: list[dict[str, Any]] = []
    added = removed = 0
    i = j = 0
    while i < m and j < n:
        if a[i] == b[j]:
            lines.append({"type": "context", "text": a[i], "old_line": i + 1, "new_line": j + 1})
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            lines.append({"type": "del", "text": a[i], "old_line": i + 1})
            removed += 1
            i += 1
        else:
            lines.append({"type": "add", "text": b[j], "new_line": j + 1})
            added += 1
            j += 1
    while i < m:
        lines.append({"type": "del", "text": a[i], "old_line": i + 1})
        removed += 1
        i += 1
    while j < n:
        lines.append({"type": "add", "text": b[j], "new_line": j + 1})
        added += 1
        j += 1
    return {"lines": lines, "added_lines": added, "removed_lines": removed}


def _annotation_changes(base: str | None, current: str | None) -> dict[str, list[dict[str, Any]]]:
    before = {item["id"]: item for item in parse_annotations(base or "")}
    after = {item["id"]: item for item in parse_annotations(current or "")}
    added = [_public_annotation(item) for key, item in after.items() if key not in before]
    resolved = [
        _public_annotation(item)
        for key, item in after.items()
        if key in before and before[key]["status"] == "open" and item["status"] == "resolved"
    ]
    removed = [_public_annotation(item) for key, item in before.items() if key not in after]
    return {"added": added, "resolved": resolved, "removed": removed}


def _public_annotation(item: dict[str, Any]) -> dict[str, Any]:
    return {k: item[k] for k in ("id", "author", "kind", "status", "targets", "message")}


def compute_diagram_diff(
    base: str | None, current: str | None, base_ref: str = "HEAD"
) -> dict[str, Any]:
    """Structural + line diff between two versions of one diagram.

    ``base`` is the older revision (``None`` for a new diagram), ``current`` the
    newer one (``None`` for a deleted diagram). Annotation comment lines are
    ignored for status, entity and body diffs, and summarized separately.
    """
    changes = _annotation_changes(base, current)
    if base is None and current is None:
        return {
            "file_status": "unchanged", "base_ref": base_ref, "nodes": [],
            "removed_nodes": [], "lines": [], "added_lines": 0, "removed_lines": 0,
            "annotation_changes": changes,
        }
    if base is None:
        body = strip_annotations(current or "")
        nodes = [
            {"id": entity["id"], "status": "added", "after_label": entity["label"]}
            for entity in extract_entities(body).values()
        ]
        line_diff = compute_line_diff("", body)
        return {
            "file_status": "added", "base_ref": base_ref, "nodes": nodes,
            "removed_nodes": [], **line_diff, "annotation_changes": changes,
        }
    if current is None:
        body = strip_annotations(base)
        removed = [
            {"id": entity["id"], "label": entity["label"]}
            for entity in extract_entities(body).values()
        ]
        line_diff = compute_line_diff(body, "")
        return {
            "file_status": "deleted", "base_ref": base_ref, "nodes": [],
            "removed_nodes": removed, **line_diff, "annotation_changes": changes,
        }
    base_body = strip_annotations(base)
    current_body = strip_annotations(current)
    if base_body == current_body:
        return {
            "file_status": "unchanged", "base_ref": base_ref, "nodes": [],
            "removed_nodes": [], "lines": [], "added_lines": 0, "removed_lines": 0,
            "annotation_changes": changes,
        }
    before = extract_entities(base_body)
    after = extract_entities(current_body)
    nodes: list[dict[str, Any]] = []
    removed_nodes: list[dict[str, str]] = []
    for entity_id, entity in after.items():
        previous = before.get(entity_id)
        if previous is None:
            nodes.append({"id": entity_id, "status": "added", "after_label": entity["label"]})
        elif previous["signature"] != entity["signature"] or previous["label"] != entity["label"]:
            nodes.append({
                "id": entity_id, "status": "modified",
                "before_label": previous["label"], "after_label": entity["label"],
            })
    for entity_id, previous in before.items():
        if entity_id not in after:
            removed_nodes.append({"id": entity_id, "label": previous["label"]})
    line_diff = compute_line_diff(base_body, current_body)
    return {
        "file_status": "modified", "base_ref": base_ref, "nodes": nodes,
        "removed_nodes": removed_nodes, **line_diff, "annotation_changes": changes,
    }


# ---------------------------------------------------------------------------
# Snapshots, context and checkout reading
# ---------------------------------------------------------------------------


def _valid_relative_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return not any(part.startswith(".") for part in parts)


def build_snapshot(files: dict[str, str]) -> dict[str, Any]:
    """Build a normalized architecture snapshot from ``{path: mermaid}``."""
    if len(files) > MAX_DIAGRAMS:
        raise ValueError("too many architecture diagrams")
    diagrams: list[dict[str, Any]] = []
    open_by_kind: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    layers = {"architecture": 0, "impl": 0}
    total_chars = 0
    for raw_path in sorted(files):
        path = normalize_path(raw_path)
        if not _valid_relative_path(path):
            raise ValueError(f"hidden architecture path is not allowed: {path}")
        content = files[raw_path]
        if not isinstance(content, str):
            raise TypeError("diagram content must be text")
        if len(content) > MAX_DIAGRAM_CHARS:
            raise ValueError(f"diagram exceeds size limit: {path}")
        total_chars += len(content)
        if total_chars > MAX_SNAPSHOT_CHARS:
            raise ValueError("architecture snapshot exceeds size limit")
        kind = diagram_kind(path)
        layer = diagram_layer(path)
        annotations = parse_annotations(content)
        for item in annotations:
            if item["status"] == "open":
                open_by_kind[item["kind"]] = open_by_kind.get(item["kind"], 0) + 1
        by_kind[kind] = by_kind.get(kind, 0) + 1
        layers[layer] += 1
        diagrams.append({
            "path": path,
            "kind": kind,
            "layer": layer,
            "mermaid": content,
            "annotations": annotations,
            "entities": len(extract_entities(content)),
        })
    digest = sha256(
        "\0".join(f"{item['path']}\0{item['mermaid']}" for item in diagrams).encode("utf-8")
    ).hexdigest()[:16]
    return {
        "revision": digest,
        "diagrams": diagrams,
        "summary": {
            "total": len(diagrams),
            "architecture": layers["architecture"],
            "impl": layers["impl"],
            "by_kind": by_kind,
            "open_annotations": sum(open_by_kind.values()),
            "open_by_kind": open_by_kind,
        },
    }


def brief_for(snapshot: dict[str, Any], limit: int = MAX_BRIEF_CHARS) -> str:
    """Render a bounded architecture context block for a worker brief."""
    diagrams = snapshot.get("diagrams") or []
    if not diagrams:
        return ""
    ordered = sorted(
        (item for item in diagrams if isinstance(item, dict) and item.get("mermaid")),
        key=lambda item: (0 if item.get("layer") == "architecture" else 1, item.get("path") or ""),
    )
    header = (
        f"The living architecture model under .arch/ is complete ({len(ordered)} diagrams). "
        "It is the shared structural source of truth for people, the Router and every worker; "
        "treat it as authoritative intent before and while you change code.\n"
        "How to work with it:\n"
        "1. Read the relevant diagrams first. Respect module boundaries, dependency directions, "
        "domain concepts, state machines and cross-boundary contracts shown there; never add "
        "layer-skipping dependencies or hidden persistence/state the model does not declare.\n"
        "2. When your change alters structure, contracts, states or flows, update the affected "
        ".arch/*.mmd diagrams in the SAME commit as the code (diagram intent first, then code). "
        "Keep diagrams language-agnostic and low-entropy: business/mechanism intent only, no "
        "function signatures, struct/JSON literals, if-expressions or private helper names.\n"
        "3. If the diagram leads the code (a staged refactor), mark the affected nodes/steps "
        "with a Mermaid comment: `%% @review id=r1 author=ai:<role> kind=impl status=open "
        "targets=<NodeIds> | <what code must change>`; mark it `status=resolved` once done.\n"
        "4. If code and diagram disagree, or the design cannot be implemented without inventing "
        "undocumented state, add `kind=drift` and explain instead of silently bypassing the model.\n"
        "5. Do not copy parallel flows or structures: if the same skeleton appears twice, extract "
        "one shared protocol/diagram (Rule of Two). Keep one living model under .arch/; "
        ".arch/.evolve/ is a temporary sandbox and must not be committed.\n"
        "6. Other workers may be changing other diagrams on parallel branches: touch only the "
        "diagrams your change needs and do not rewrite unrelated nodes.\n"
    )
    budget = max(0, limit - len(header))
    used = 0
    blocks: list[str] = []
    for item in ordered:
        block = f"\n### .arch/{item['path']} ({item.get('kind', 'OTHER')})\n{item['mermaid'].strip()}\n"
        if used + len(block) > budget:
            remaining = budget - used
            if remaining > 200 and not blocks:
                blocks.append(block[:remaining] + "\n…（截断）\n")
            break
        blocks.append(block)
        used += len(block)
    return (header + "".join(blocks)).strip()


def _diagram_index(snapshot: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {"path": str(item.get("path") or ""), "kind": str(item.get("kind") or "OTHER"),
         "layer": str(item.get("layer") or "architecture")}
        for item in (snapshot.get("diagrams") or [])
        if isinstance(item, dict) and item.get("path")
    ][:MAX_DIAGRAMS]


def context_from_files(files: dict[str, str], *, source: str) -> dict[str, Any] | None:
    """Worker context dict from ``{path: mermaid}``; ``None`` when nothing is modeled."""
    if not files:
        return None
    snapshot = build_snapshot(files)
    if not snapshot["diagrams"]:
        return None
    return {
        "status": "ready",
        "source": source,
        "revision": snapshot["revision"],
        "summary": snapshot["summary"],
        "diagrams": _diagram_index(snapshot),
        "text": brief_for(snapshot),
    }


def context_from_snapshot(snapshot: dict[str, Any] | None, *, source: str) -> dict[str, Any] | None:
    if not isinstance(snapshot, dict) or not snapshot.get("diagrams"):
        return None
    return {
        "status": "ready",
        "source": source,
        "revision": str(snapshot.get("revision") or ""),
        "summary": snapshot.get("summary") or {},
        "diagrams": _diagram_index(snapshot),
        "text": brief_for(snapshot),
    }


def read_arch_files(root: Path) -> dict[str, str]:
    """Read ``.arch/**/*.mmd`` from a checkout without following symlinks."""
    base = Path(root) / ARCH_DIR
    files: dict[str, str] = {}
    try:
        if base.is_symlink() or not base.is_dir():
            return files
    except OSError:
        return files
    stack: list[tuple[Path, str]] = [(base, "")]
    while stack and len(files) < MAX_DIAGRAMS:
        directory, prefix = stack.pop()
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith(".") or entry.is_symlink():
                continue
            relative = f"{prefix}{entry.name}"
            if entry.is_dir():
                stack.append((entry, relative + "/"))
            elif entry.is_file() and entry.name.lower().endswith(".mmd"):
                try:
                    if entry.stat().st_size > MAX_DIAGRAM_CHARS:
                        continue
                    files[relative] = entry.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
    return files


def context_from_checkout(repo_path: str) -> dict[str, Any] | None:
    """Architecture context read directly from a checkout's ``.arch/`` (fallback path)."""
    if not repo_path:
        return None
    try:
        files = read_arch_files(Path(repo_path))
        return context_from_files(files, source="checkout")
    except (OSError, ValueError):
        return None


def make_provider(
    *,
    repo: str = "",
    resolver: Callable[[], dict[str, Any] | None] | None = None,
) -> Callable[[dict[str, Any]], dict[str, Any] | None]:
    """Worker-brief architecture provider: a current model first, then the checkout's ``.arch/``.

    A model built for an older commit is marked ``stale``; the checkout's ``.arch/*.mmd``
    (synced to the branch tip) then wins, and a stale snapshot is used only without one.
    Returns ``None`` whenever no architecture model is complete, so workers keep
    working from the original code exactly as before modeling existed.
    """

    def provide(_work: dict[str, Any]) -> dict[str, Any] | None:
        context: dict[str, Any] | None = None
        if resolver is not None:
            try:
                context = resolver()
            except Exception:  # noqa: BLE001 - never block dispatch on the registry
                context = None
            if context and not context.get("stale"):
                return context
        fallback = context_from_checkout(repo) if repo else None
        return fallback if fallback is not None else context

    return provide


# ---------------------------------------------------------------------------
# Per-work git change collection
# ---------------------------------------------------------------------------

GitRunner = Callable[..., Awaitable[str]]


def _is_arch_file(path: str) -> bool:
    if not (path.startswith(ARCH_DIR + "/") and path.lower().endswith(".mmd")):
        return False
    relative = path[len(ARCH_DIR) + 1 :]
    return _valid_relative_path(relative)


async def tree_revision(git: GitRunner, revision: str) -> str:
    """Content revision of the whole ``.arch/`` tree at one commit (empty when absent)."""
    if not revision:
        return ""
    try:
        raw = await git("ls-tree", "-r", "--name-only", "-z", revision, "--", ARCH_DIR)
    except Exception:  # noqa: BLE001 - missing commit or no .arch tree
        return ""
    paths = sorted(
        path.replace("\\", "/") for path in raw.split("\0")
        if path and _is_arch_file(path.replace("\\", "/"))
    )[:MAX_DIAGRAMS]
    parts: list[str] = []
    for path in paths:
        try:
            content = await git("cat-file", "-p", f"{revision}:{path}")
        except Exception:  # noqa: BLE001, S112 - unreadable blob is skipped
            continue
        parts.append(f"{path[len(ARCH_DIR) + 1 :]}\0{content}")
    if not parts:
        return ""
    return sha256("\0".join(parts).encode("utf-8")).hexdigest()[:16]


async def collect_git_changes(
    git: GitRunner, base: str, head: str, *, modeled: bool = False
) -> dict[str, Any]:
    """Collect ``.arch`` changes between two commits of a worktree.

    ``git`` is the driver's async git runner (arguments only, no shell). Returns
    a submission-level evidence record: ``{modeled, base, head, base_revision,
    after_revision, diagrams, changed, added_lines, removed_lines,
    annotations}``. Diagram entries carry the same structural + line diff as
    :func:`compute_diagram_diff` plus the annotation-stripped ``after`` body.
    """
    result: dict[str, Any] = {
        "modeled": bool(modeled),
        "base": base,
        "head": head,
        "base_revision": "",
        "after_revision": "",
        "diagrams": [],
        "changed": 0,
        "added_lines": 0,
        "removed_lines": 0,
        "annotations": {"added": 0, "resolved": 0, "removed": 0},
    }
    if not base or not head or base == head:
        if base and head:
            result["base_revision"] = result["after_revision"] = await tree_revision(git, head)
        return result
    result["base_revision"] = await tree_revision(git, base)
    result["after_revision"] = await tree_revision(git, head)
    raw = await git("diff", "--name-status", "-z", "--no-renames", base, head, "--", ARCH_DIR)
    tokens = [token for token in raw.split("\0") if token]
    entries: list[tuple[str, str]] = []
    for index in range(0, len(tokens) - 1, 2):
        entries.append((tokens[index].strip()[:1].upper(), tokens[index + 1]))

    async def show(revision: str, path: str) -> str | None:
        try:
            return await git("cat-file", "-p", f"{revision}:{path}")
        except Exception:  # noqa: BLE001 - missing object means the file is absent
            return None

    for status, path in entries:
        path = path.replace("\\", "/")
        if not _is_arch_file(path):
            continue
        base_text = None if status == "A" else await show(base, path)
        head_text = None if status == "D" else await show(head, path)
        diff = compute_diagram_diff(base_text, head_text, base_ref=base[:12])
        annotation_changed = any(
            diff["annotation_changes"][key] for key in ("added", "resolved", "removed")
        )
        if diff["file_status"] == "unchanged" and not annotation_changed:
            continue
        status = diff["file_status"]
        if status == "unchanged":
            # Review annotations are part of the living model too: an annotation-only
            # edit still counts as a change to this diagram.
            status = "modified"
        relative = path[len(ARCH_DIR) + 1 :]
        result["diagrams"].append({
            "path": relative,
            "kind": diagram_kind(relative),
            "layer": diagram_layer(relative),
            **diff, "file_status": status,
            "after": strip_annotations(head_text) if head_text is not None else "",
        })
        result["changed"] += 1
        result["added_lines"] += diff["added_lines"]
        result["removed_lines"] += diff["removed_lines"]
        for key in ("added", "resolved", "removed"):
            result["annotations"][key] += len(diff["annotation_changes"][key])
    return result


def summarize_changes(architecture: dict[str, Any] | None) -> dict[str, Any]:
    """Small summary of one architecture evidence record."""
    data = architecture if isinstance(architecture, dict) else {}
    diagrams = data.get("diagrams") if isinstance(data.get("diagrams"), list) else []
    annotations = data.get("annotations") if isinstance(data.get("annotations"), dict) else {}
    return {
        "modeled": bool(data.get("modeled")),
        "base_revision": str(data.get("base_revision") or ""),
        "after_revision": str(data.get("after_revision") or ""),
        "diagrams": len(diagrams),
        "added_lines": int(data.get("added_lines") or 0),
        "removed_lines": int(data.get("removed_lines") or 0),
        "annotations_added": int(annotations.get("added") or 0),
        "annotations_resolved": int(annotations.get("resolved") or 0),
        "annotations_removed": int(annotations.get("removed") or 0),
    }


__all__ = [
    "ANNOTATION_KINDS",
    "ARCH_DIR",
    "DIAGRAM_KINDS",
    "MAX_BRIEF_CHARS",
    "MAX_DIAGRAMS",
    "annotation_counts",
    "brief_for",
    "build_snapshot",
    "collect_git_changes",
    "compute_diagram_diff",
    "compute_line_diff",
    "context_from_checkout",
    "context_from_files",
    "context_from_snapshot",
    "diagram_kind",
    "diagram_layer",
    "extract_entities",
    "make_provider",
    "normalize_path",
    "parse_annotations",
    "read_arch_files",
    "strip_annotations",
    "summarize_changes",
    "tree_revision",
]
