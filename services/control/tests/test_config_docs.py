"""Every configuration key is documented, and the docs only list real keys.

``config.py`` is the single place environment keys are read (the CLI's direct
``SKEIN_TOKEN``/``SKEIN_CONTROL_URL`` reads are configuration keys too). A key that an
operator can set must have a line in ``docs/configuration.md`` and an entry in
``.env.example``; the reverse direction keeps the example honest.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
KEY = re.compile(r"SKEIN_[A-Z0-9_]+")


def _keys(path: Path) -> set[str]:
    return set(KEY.findall(path.read_text(encoding="utf-8")))


def _config_keys() -> set[str]:
    return _keys(ROOT / "services" / "control" / "src" / "skein" / "config.py")


def test_the_scan_finds_the_configuration_surface():
    # A silent regex/scanner break would make every other test in this file vacuous.
    assert len(_config_keys()) >= 50
    assert len(_keys(ROOT / ".env.example")) >= 50
    assert len(_keys(ROOT / "docs" / "configuration.md")) >= 50


def test_every_config_key_is_documented():
    missing = sorted(_config_keys() - _keys(ROOT / "docs" / "configuration.md"))
    assert missing == [], f"undocumented in docs/configuration.md: {missing}"


def test_every_config_key_is_in_the_env_example():
    missing = sorted(_config_keys() - _keys(ROOT / ".env.example"))
    assert missing == [], f"missing from .env.example: {missing}"


def test_the_env_example_documents_no_unknown_keys():
    undocumented = sorted(_keys(ROOT / ".env.example") - _keys(ROOT / "docs" / "configuration.md"))
    assert undocumented == [], f"in .env.example but not in docs/configuration.md: {undocumented}"


def test_test_only_switches_never_leak_into_runtime_config():
    assert "SKEIN_E2E_SLOW_GIT" not in _config_keys()


def _mentions(text: str, key: str) -> bool:
    return re.search(rf"\b{re.escape(key)}\b", text) is not None


def _node_docs() -> tuple[str, str]:
    docs = (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
    example = (ROOT / "deploy" / "pod" / "node-agent.env.example").read_text(
        encoding="utf-8"
    )
    return docs, example


def test_every_node_env_key_is_documented():
    source = (
        ROOT / "services" / "node-agent" / "node-agent.mjs"
    ).read_text(encoding="utf-8")
    keys = set(re.findall(r"\benv\.([A-Z][A-Z0-9_]+)", source))
    assert len(keys) >= 10
    docs, example = _node_docs()
    missing_docs = sorted(key for key in keys if not _mentions(docs, key))
    missing_example = sorted(key for key in keys if not _mentions(example, key))
    assert missing_docs == [], f"node env key missing from docs/configuration.md: {missing_docs}"
    assert missing_example == [], f"node env key missing from node-agent.env.example: {missing_example}"


def test_worker_model_gateway_env_keys_are_documented():
    source = (
        ROOT / "services" / "node-agent" / "worker-env.mjs"
    ).read_text(encoding="utf-8")
    keys = set(re.findall(r"'((?:ANTHROPIC|OPENAI|WORKER_MODEL)_[A-Z0-9_]+)'", source))
    assert len(keys) >= 10
    docs, example = _node_docs()
    missing_docs = sorted(key for key in keys if not _mentions(docs, key))
    missing_example = sorted(key for key in keys if not _mentions(example, key))
    assert missing_docs == [], f"gateway env key missing from docs/configuration.md: {missing_docs}"
    assert missing_example == [], f"gateway env key missing from node-agent.env.example: {missing_example}"
