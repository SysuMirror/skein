"""pytest fixtures. Shared helpers live in helpers.py."""

from __future__ import annotations

import sqlite3

import pytest
from helpers import Rig, make_app


@pytest.fixture()
def rigs(tmp_path):
    """``rigs(**kwargs)`` builds an isolated control plane; see helpers.make_app."""
    made: list[Rig] = []
    counter = {"n": 0}

    def factory(**kwargs) -> Rig:
        counter["n"] += 1
        kwargs.setdefault("name", f"app{counter['n']}.db")
        rig = make_app(tmp_path, **kwargs)
        made.append(rig)
        return rig

    yield factory
    for rig in made:
        try:
            rig.agent.close()
        except sqlite3.Error:
            pass
