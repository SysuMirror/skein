import time

import pytest

from skein import db, memory, store


@pytest.fixture()
def conn(tmp_path):
    conn = db.connect(tmp_path / "mem.db")
    db.migrate(conn)
    yield conn
    conn.close()


def _ticket(conn, title="Fix the button", external="e1"):
    thread_id = store.ensure_thread(conn, "forum", f"thread-{external}")
    ticket_id = store.create_ticket(
        conn,
        title=title,
        thread_id=thread_id,
        source="forum",
        external_id=external,
    )
    return ticket_id, thread_id


def test_remember_upserts_scoped_key_and_redacts(conn):
    ticket_id, thread_id = _ticket(conn)
    first = memory.remember(
        conn,
        "Use verify command pytest for this repo; token ghp_abcdefghijklmnopqrstuvwxyz0123456789",
        scope="ticket",
        scope_id=ticket_id,
        key="verify",
        tags=["repo", "repo", "ci"],
        refs={"ticket": "SK-1"},
        actor="u1",
    )
    assert first["scope"] == "ticket"
    assert first["scope_id"] == ticket_id
    assert first["tags"] == ["repo", "ci"]
    assert "ghp_abcdefghijklmnopqrstuvwxyz0123456789" not in first["content"]
    assert "[redacted]" in first["content"]
    updated = memory.remember(
        conn,
        "Use verify command pytest -q for this repo",
        scope="ticket",
        scope_id=ticket_id,
        key="verify",
        tags=["ci"],
        actor="u1",
    )
    assert updated["id"] == first["id"]
    assert len(memory.list_memories(conn)) == 1
    assert updated["content"].startswith("Use verify command pytest -q")
    # Same key in another scope/thread is a separate memory.
    other = memory.remember(
        conn, "other thread", scope="thread", scope_id=thread_id, key="verify"
    )
    assert other["id"] != first["id"]
    assert memory.resolve_scope_id(conn, "ticket", "SK-" + ticket_id[:8].upper()) == ticket_id


def test_remember_validates_scope_content_and_ttl(conn):
    with pytest.raises(ValueError):
        memory.remember(conn, "")
    with pytest.raises(ValueError):
        memory.remember(conn, "x", scope="planet")
    with pytest.raises(ValueError):
        memory.remember(conn, "x", scope="ticket", scope_id="")
    with pytest.raises(ValueError):
        memory.remember(conn, "x", scope="ticket", scope_id="missing")
    with pytest.raises(ValueError):
        memory.remember(conn, "x", ttl_s=0)
    with pytest.raises(ValueError):
        memory.remember(conn, "x", ttl_s=-5)


def test_recall_matches_words_tags_scope_and_expiry(conn):
    ticket_id, _thread_id = _ticket(conn)
    a = memory.remember(
        conn,
        "Werewolf seer checks must record tonight's result",
        scope="global",
        tags=["werewolf", "seer"],
    )
    b = memory.remember(
        conn,
        "For SK-1 only: prefer backend changes",
        scope="ticket",
        scope_id=ticket_id,
        tags=["scope"],
    )
    expired = memory.remember(
        conn,
        "temporary seer note",
        scope="global",
        ttl_s=0.01,
    )
    time.sleep(0.02)
    hits = memory.recall(conn, "seer werewolf")
    assert [item["id"] for item in hits] == [a["id"]]
    assert "snippet" in hits[0]
    assert [item["id"] for item in memory.recall(conn, "", tag="scope")] == [b["id"]]
    assert [item["id"] for item in memory.recall(conn, "backend", scope="ticket", scope_id=ticket_id)] == [b["id"]]
    assert memory.recall(conn, "backend", scope="ticket", scope_id="missing") == []
    assert memory.recall(conn, "%_") == []
    assert all(item["id"] != expired["id"] for item in memory.recall(conn, "temporary"))
    with pytest.raises(ValueError):
        memory.recall(conn, "", scope="planet")


def test_forget_is_soft_and_allows_reusing_key(conn):
    first = memory.remember(conn, "fact one", key="fact")
    assert memory.forget(conn, first["id"], actor="u1") is True
    assert memory.forget(conn, first["id"], actor="u1") is False
    assert memory.recall(conn, "fact") == []
    assert [item["id"] for item in memory.list_memories(conn, include_deleted=True)] == [
        first["id"]
    ]
    second = memory.remember(conn, "fact two", key="fact")
    assert second["id"] != first["id"]
    assert len(memory.list_memories(conn)) == 1


def test_for_ticket_combines_global_ticket_and_thread_scopes(conn):
    ticket_id, thread_id = _ticket(conn)
    other_id, _ = _ticket(conn, title="Other", external="e2")
    memory.remember(conn, "global note")
    memory.remember(conn, "ticket note", scope="ticket", scope_id=ticket_id)
    memory.remember(conn, "thread note", scope="thread", scope_id=thread_id)
    memory.remember(conn, "other ticket note", scope="ticket", scope_id=other_id)
    snippets = {item["snippet"] for item in memory.for_ticket(conn, ticket_id, thread_id)}
    assert snippets == {"global note", "ticket note", "thread note"}


def test_recall_ranks_partial_multi_word_matches(conn):
    memory.remember(
        conn,
        "Werewolf 默认验证命令是 pytest；改动范围优先 backend",
        key="werewolf-verify",
        tags=["werewolf"],
    )
    memory.remember(conn, "Other note about verification", key="other")
    hits = memory.recall(conn, "werewolf 验证命令 偏好")
    assert hits[0]["key"] == "werewolf-verify"
    assert len(hits) == 1
