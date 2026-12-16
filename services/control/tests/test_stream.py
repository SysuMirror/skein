
import pytest
from domain import seed

from skein import db
from skein.ui_api import StreamState, snapshot


@pytest.fixture()
def conn(tmp_path):
    conn = db.connect(tmp_path / "s.db")
    db.migrate(conn)
    seed(conn)
    yield conn
    conn.close()


def test_snapshot_has_every_section(conn):
    snap = snapshot(conn)
    assert set(snap) == {"summary", "signals", "tickets", "topology", "triggers", "inbox"}
    assert set(snap["topology"]) == {"nodes", "tickets", "dispatches", "workers"}
    assert snap["tickets"][0]["code"].startswith("SK-")


def test_snapshot_embeds_the_inbox_read_model(conn):
    import time

    conn.execute(
        "UPDATE tickets SET status = 'review', updated_at = ?"
        " WHERE id = (SELECT id FROM tickets LIMIT 1)",
        (time.time(),),
    )
    snap = snapshot(conn)
    assert set(snap["inbox"]) == {"review", "changes", "decision", "blocked", "disclosure"}
    for group in snap["inbox"].values():
        assert set(group) == {"count", "cards"}
    # The seeded ticket now sits in review, so its card is there with stable fields only.
    cards = snap["inbox"]["review"]["cards"]
    assert cards and snap["inbox"]["review"]["count"] >= 1
    assert "age_s" not in cards[0] and "generated_at" not in cards[0]


def test_stream_frame_sends_on_change_then_pings(conn):
    state = StreamState(interval=1, ping_after=5)
    snap = snapshot(conn)
    first = state.frame(snap, 100.0)
    assert first.startswith("event: snapshot")
    assert state.frame(snap, 101.0) == ""
    assert state.frame(snap, 110.0).startswith("event: ping")
