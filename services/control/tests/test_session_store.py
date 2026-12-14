import time

import pytest

from skein import db, store
from skein.session_store import (
    TranscriptStore,
    TurnConflict,
    blob_path,
    put_blob,
)


@pytest.fixture()
def rig(tmp_path):
    conn = db.connect(tmp_path / "s.db")
    db.migrate(conn)
    thread_id = store.ensure_thread(conn, "test", "thread-1")
    ticket_id = store.create_ticket(
        conn,
        title="A ticket",
        thread_id=thread_id,
        source="test",
        external_id="event-1",
    )
    now = time.time()
    conn.execute(
        "INSERT INTO workers"
        " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen, created_at, updated_at)"
        " VALUES ('w1', 'n1', 'app', ?, ?, 'idle', ?, ?, ?)",
        (ticket_id, thread_id, now, now, now),
    )
    yield conn, TranscriptStore(conn, tmp_path / "blobs"), ticket_id, tmp_path
    conn.close()


def test_blob_is_content_addressed(tmp_path):
    sha1, size1 = put_blob(tmp_path, b"hello")
    sha2, size2 = put_blob(tmp_path, b"hello")
    assert sha1 == sha2
    assert size1 == size2 == 5
    assert blob_path(tmp_path, sha1).exists()
    assert blob_path(tmp_path, sha1).read_bytes() == b"hello"


def test_append_turn_writes_blob_and_row(rig):
    _conn, transcripts, ticket_id, root = rig
    turn = transcripts.append_turn("w1", ticket_id, 0, b'{"turn":0}', "abc", "fix/x")
    assert turn.turn_index == 0
    assert blob_path(root / "blobs", turn.sha256).read_bytes() == b'{"turn":0}'
    assert [t.turn_index for t in transcripts.turns("w1")] == [0]


def test_same_turn_same_bytes_is_idempotent(rig):
    _, transcripts, ticket_id, _ = rig
    a = transcripts.append_turn("w1", ticket_id, 0, b"same")
    b = transcripts.append_turn("w1", ticket_id, 0, b"same")
    assert a == b
    assert len(transcripts.turns("w1")) == 1


def test_same_turn_different_bytes_conflicts(rig):
    _, transcripts, ticket_id, _ = rig
    transcripts.append_turn("w1", ticket_id, 0, b"one")
    with pytest.raises(TurnConflict):
        transcripts.append_turn("w1", ticket_id, 0, b"two")
    assert len(transcripts.turns("w1")) == 1


def test_turns_are_ordered(rig):
    _, transcripts, ticket_id, _ = rig
    transcripts.append_turn("w1", ticket_id, 2, b"c")
    transcripts.append_turn("w1", ticket_id, 0, b"a")
    transcripts.append_turn("w1", ticket_id, 1, b"b")
    assert [t.turn_index for t in transcripts.turns("w1")] == [0, 1, 2]
