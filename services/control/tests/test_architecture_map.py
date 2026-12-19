"""The maintained architecture map and guide must stay in step with the code modules."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ARCH_MAP = (ROOT / "docs" / "architecture-map.html").read_text(encoding="utf-8")
ARCH_GUIDE = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
MODULE_REF = re.compile(r"[A-Za-z0-9_./-]+\.(?:py|mjs|vue|ts)")
MODULE_DIRS = (
    ("services/control/src/skein", (".py",)),
    ("services/node-agent", (".mjs",)),
)


def _module_files() -> list[tuple[Path, tuple[str, ...]]]:
    return [(ROOT / folder, suffixes) for folder, suffixes in MODULE_DIRS]


def test_map_module_references_exist() -> None:
    files = {
        path.relative_to(ROOT).as_posix()
        for path in ROOT.rglob("*")
        if path.is_file()
        and ".git" not in path.parts
        and "node_modules" not in path.parts
        and "dist" not in path.parts
    }
    refs = set(
        MODULE_REF.findall(" ".join(re.findall(r"mod:\s*'([^']*)'", ARCH_MAP)))
    )
    assert refs
    unresolved = sorted(
        ref for ref in refs if not any(f == ref or f.endswith("/" + ref) for f in files)
    )
    assert unresolved == []


def test_map_and_guide_name_every_control_and_node_module() -> None:
    for directory, suffixes in _module_files():
        modules = sorted(
            path.name
            for path in directory.iterdir()
            if path.is_file()
            and path.suffix in suffixes
            and path.name != "__init__.py"
        )
        assert modules
        assert [name for name in modules if name not in ARCH_MAP] == [], directory
        assert [name for name in modules if name not in ARCH_GUIDE] == [], directory


def test_map_edges_only_reference_defined_nodes() -> None:
    nodes = set(re.findall(r"^\s{4}(\w+): \{label:", ARCH_MAP, re.MULTILINE))
    edges = re.findall(r"\{from: '([^']+)', to: '([^']+)'", ARCH_MAP)
    assert nodes and edges
    missing = sorted({ref for edge in edges for ref in edge if ref not in nodes})
    assert missing == []
    assert {"console", "router", "ticket", "nodeagent", "state"} <= nodes
