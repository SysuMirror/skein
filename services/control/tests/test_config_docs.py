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
