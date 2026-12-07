"""install-control.sh must carry every key documented in .env.example.

The installer rewrites /etc/skein/env from scratch, so any documented key it does not
know about is silently dropped on every install — the operator sets it, the service
never sees it, and nothing reports the loss.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_installer_passes_through_every_documented_key():
    example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    documented = set(re.findall(r"(SKEIN_[A-Z0-9_]+)\s*=", example))
    installer = (
        REPO_ROOT / "deploy" / "scripts" / "install-control.sh"
    ).read_text(encoding="utf-8")
    passed = set(re.findall(r'"(SKEIN_[A-Z0-9_]+)"', installer)) | set(
        re.findall(r'echo "(SKEIN_[A-Z0-9_]+)=', installer)
    )
    dropped = sorted(documented - passed)
    assert not dropped, f"documented in .env.example but dropped by the installer: {dropped}"
