import asyncio

import pytest
from domain import seed

from skein import db, ui_api
from skein.ui_api import SnapshotFeed, StreamState, snapshot, stream_frames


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


def test_snapshot_feed_polls_once_for_multiple_subscribers(conn, monkeypatch):
    calls = 0
    original = ui_api.snapshot

    def counted(connection):
        nonlocal calls
        calls += 1
        return original(connection)

    monkeypatch.setattr(ui_api, "snapshot", counted)

    async def scenario():
        feed = SnapshotFeed(conn, interval=0.05)
        await feed.subscribe()
        await feed.subscribe()
        try:
            first_version, first_digest, first_body = await asyncio.wait_for(
                feed.wait(0, 1.0), 2.0
            )
            assert first_version >= 1
            assert first_digest
            assert "summary" in first_body
            calls_after_first = calls
            second_version, _, _ = await asyncio.wait_for(
                feed.wait(first_version, 1.0), 2.0
            )
            assert second_version > first_version
            assert calls == calls_after_first + 1
        finally:
            await feed.unsubscribe()
            await feed.unsubscribe()

    asyncio.run(scenario())


def test_stream_frames_emits_retry_then_shared_snapshot(conn):
    async def scenario():
        disconnected = False

        async def is_disconnected():
            return disconnected

        frames = stream_frames(
            conn, is_disconnected=is_disconnected, interval=0.05, ping_after=0.2
        )
        retry = await asyncio.wait_for(anext(frames), 2.0)
        assert retry.startswith("retry:")
        snapshot_frame = await asyncio.wait_for(anext(frames), 2.0)
        assert snapshot_frame.startswith("event: snapshot")
        disconnected = True
        await asyncio.wait_for(frames.aclose(), 2.0)

    asyncio.run(scenario())
