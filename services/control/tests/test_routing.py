"""Tests for skein.routing decision ledger and command parsing."""

from __future__ import annotations

import hashlib
import json
import time

import pytest

from skein import db, routing

DECISION_COLUMNS = {
    "id",
    "turn_id",
    "scope",
    "session_id",
    "trigger_id",
    "thread_id",
    "ticket_id",
    "dispatch_id",
    "source",
    "actor",
    "audience",
    "mode",
    "action",
    "args",
    "reason",
    "confidence",
    "input_digest",
    "input_excerpt",
    "refs",
    "state",
    "validation_error",
    "result",
    "model",
    "replay_key",
    "created_at",
    "validated_at",
    "finished_at",
}


@pytest.fixture()
def conn(tmp_path):
    conn = db.connect(tmp_path / "r.db")
    db.migrate(conn)
    yield conn
    conn.close()


def _seed_session(conn, session_id: str) -> None:
    conn.execute(
        "INSERT INTO router_sessions (id, summary, created_at, updated_at) "
        "VALUES (?, '', 1.0, 1.0)",
        (session_id,),
    )


def _seed_turn(
    conn,
    *,
    session_id: str,
    state: str = "running",
    started_at: float = 1.0,
    client_message_id: str = "",
    trigger_ids: list | None = None,
    tool_calls: list | None = None,
    error: str = "",
    finished_at: float | None = None,
) -> str:
    turn_id = db.new_id()
    conn.execute(
        """
        INSERT INTO router_turns (
            id, session_id, state, batch_size, trigger_ids, tool_calls,
            model, prompt_tokens, completion_tokens, latency_ms, error,
            started_at, finished_at, client_message_id
        ) VALUES (
            ?, ?, ?, 0, ?, ?,
            '', 0, 0, 0, ?,
            ?, ?, ?
        )
        """,
        (
            turn_id,
            session_id,
            state,
            json.dumps(trigger_ids or []),
            json.dumps(tool_calls or []),
            error,
            started_at,
            finished_at,
            client_message_id,
        ),
    )
    return turn_id


def test_input_digest_empty_and_unicode():
    empty = routing.input_digest("")
    assert empty == hashlib.sha256(b"").hexdigest()[:16]
    assert len(empty) == 16
    assert empty == empty.lower()
    text = "路由"
    assert routing.input_digest(text) == hashlib.sha256(text.encode()).hexdigest()[:16]
    assert routing.input_digest("a") != routing.input_digest("b")


def test_input_digest_is_stable():
    assert routing.input_digest("same") == routing.input_digest("same")


def test_excerpt_collapses_whitespace_and_truncates():
    assert routing.excerpt("  a\n\nb\t c  ") == "a b c"
    assert routing.excerpt("abcdef", limit=3) == "abc"
    assert routing.excerpt("abcdef", limit=0) == ""
    assert routing.excerpt("abcdef", limit=-5) == ""
    assert routing.excerpt("") == ""
    assert len(routing.excerpt("x" * 800)) == 500
    long_lines = "a\n" * 600
    collapsed = routing.excerpt(long_lines, limit=10)
    assert collapsed == "a a a a a "
    assert len(collapsed) == 10
    assert "\n" not in routing.excerpt(long_lines)


def test_record_decision_rejects_bad_state_and_blank_action(conn):
    with pytest.raises(ValueError):
        routing.record_decision(conn, action="dispatch", state="DONE")
    with pytest.raises(ValueError):
        routing.record_decision(conn, action="nope", state="bogus")
    with pytest.raises(ValueError):
        routing.record_decision(conn, action="")
    with pytest.raises(ValueError):
        routing.record_decision(conn, action="  \n\t ")
    count = conn.execute("SELECT COUNT(*) FROM routing_decisions").fetchone()[0]
    assert count == 0


def test_record_decision_round_trip(conn):
    before = time.time()
    out = routing.record_decision(
        conn,
        action="dispatch",
        scope="ops",
        args={"repo": "skein", "label": "路由"},
        reason="because",
        refs=["a", "b"],
        state="recorded",
        turn_id="turn-1",
        session_id="sess",
        trigger_id="tr",
        thread_id="th",
        ticket_id="tk",
        dispatch_id="dp",
        source="chat",
        actor="router",
        audience="human",
        mode="auto",
        confidence=0.75,
        input_text="hello  \n world",
        model="m1",
        validation_error="",
    )
    after = time.time()
    assert out["duplicate"] is False
    decision = out["decision"]
    assert set(decision) == DECISION_COLUMNS
    assert decision["action"] == "dispatch"
    assert decision["scope"] == "ops"
    assert decision["args"] == {"repo": "skein", "label": "路由"}
    assert decision["refs"] == ["a", "b"]
    assert decision["result"] == {}
    assert decision["reason"] == "because"
    assert decision["state"] == "recorded"
    assert decision["turn_id"] == "turn-1"
    assert decision["session_id"] == "sess"
    assert decision["trigger_id"] == "tr"
    assert decision["thread_id"] == "th"
    assert decision["ticket_id"] == "tk"
    assert decision["dispatch_id"] == "dp"
    assert decision["source"] == "chat"
    assert decision["actor"] == "router"
    assert decision["audience"] == "human"
    assert decision["mode"] == "auto"
    assert decision["confidence"] == 0.75
    assert decision["model"] == "m1"
    assert decision["replay_key"] == ""
    assert decision["validation_error"] == ""
    assert decision["input_digest"] == routing.input_digest("hello  \n world")
    assert decision["input_excerpt"] == "hello world"
    assert before <= decision["created_at"] <= after
    assert decision["validated_at"] is None
    assert decision["finished_at"] is None
    stored = conn.execute(
        "SELECT args FROM routing_decisions WHERE id = ?",
        (decision["id"],),
    ).fetchone()[0]
    assert "路由" in stored
    assert "\\u" not in stored
    again = routing.get_decision(conn, decision["id"])
    assert again == decision
    assert routing.get_decision(conn, "missing") is None


def test_record_decision_replay_key_dedup(conn):
    first = routing.record_decision(
        conn,
        action="cancel",
        replay_key="rk-1",
        reason="first",
        args={"n": 1},
    )
    second = routing.record_decision(
        conn,
        action="dispatch",
        replay_key="rk-1",
        reason="second",
        args={"n": 2},
    )
    assert second["duplicate"] is True
    assert second["decision"]["id"] == first["decision"]["id"]
    assert second["decision"]["action"] == "cancel"
    assert second["decision"]["reason"] == "first"
    assert second["decision"]["args"] == {"n": 1}
    count = conn.execute("SELECT COUNT(*) FROM routing_decisions").fetchone()[0]
    assert count == 1
    other = routing.record_decision(conn, action="inspect", replay_key="rk-2")
    assert other["duplicate"] is False
    assert other["decision"]["id"] != first["decision"]["id"]
    blank_a = routing.record_decision(conn, action="status", replay_key="")
    blank_b = routing.record_decision(conn, action="help", replay_key="")
    assert blank_a["duplicate"] is False
    assert blank_b["duplicate"] is False
    assert blank_a["decision"]["id"] != blank_b["decision"]["id"]


@pytest.mark.parametrize(
    ("state", "has_validated", "has_finished"),
    [
        ("recorded", False, False),
        ("running", False, False),
        ("done", True, True),
        ("failed", False, True),
        ("rejected", True, True),
        ("pending_human", False, True),
    ],
)
def test_record_decision_timestamps(conn, state, has_validated, has_finished):
    before = time.time()
    decision = routing.record_decision(
        conn,
        action="inspect",
        state=state,
        replay_key=state,
    )["decision"]
    after = time.time()
    if has_validated:
        assert before <= decision["validated_at"] <= after
    else:
        assert decision["validated_at"] is None
    if has_finished:
        assert before <= decision["finished_at"] <= after
    else:
        assert decision["finished_at"] is None
    if has_validated and has_finished:
        assert decision["validated_at"] == decision["finished_at"]


def test_record_decision_defaults_none_args_and_refs(conn):
    decision = routing.record_decision(
        conn,
        action="inspect",
        args=None,
        refs=None,
        input_text="",
    )["decision"]
    assert decision["args"] == {}
    assert decision["refs"] == []
    assert decision["result"] == {}
    assert decision["state"] == "recorded"
    assert decision["input_digest"] == routing.input_digest("")
    assert decision["input_excerpt"] == ""


def test_record_decision_excerpt_capped_at_500(conn):
    text = "word " * 200
    decision = routing.record_decision(
        conn,
        action="inspect",
        input_text=text,
    )["decision"]
    assert len(decision["input_excerpt"]) == 500
    assert decision["input_digest"] == routing.input_digest(text)
    assert "\n" not in decision["input_excerpt"]


def test_finish_decision_happy_path(conn):
    decision = routing.record_decision(
        conn,
        action="dispatch",
        state="running",
        validation_error="old",
    )["decision"]
    before = time.time()
    assert routing.finish_decision(
        conn,
        decision["id"],
        state="done",
        validation_error="bad args",
        result={"ok": True, "label": "完成"},
    ) is True
    after = time.time()
    updated = routing.get_decision(conn, decision["id"])
    assert updated is not None
    assert updated["state"] == "done"
    assert updated["validation_error"] == "bad args"
    assert updated["result"] == {"ok": True, "label": "完成"}
    assert before <= updated["validated_at"] <= after
    assert updated["finished_at"] == updated["validated_at"]
    stored = conn.execute(
        "SELECT result FROM routing_decisions WHERE id = ?",
        (decision["id"],),
    ).fetchone()[0]
    assert "完成" in stored
    assert "\\u" not in stored


def test_finish_decision_unknown_id(conn):
    assert routing.finish_decision(conn, "missing", state="done") is False
    assert routing.get_decision(conn, "missing") is None


def test_finish_decision_rejects_bad_state(conn):
    decision = routing.record_decision(conn, action="inspect")["decision"]
    with pytest.raises(ValueError):
        routing.finish_decision(conn, decision["id"], state="DONE")
    assert routing.get_decision(conn, decision["id"])["state"] == "recorded"


def test_finish_decision_blank_error_keeps_existing(conn):
    decision = routing.record_decision(
        conn,
        action="inspect",
        state="running",
        validation_error="keep-me",
    )["decision"]
    assert routing.finish_decision(
        conn,
        decision["id"],
        state="failed",
        validation_error="",
        result=None,
    ) is True
    updated = routing.get_decision(conn, decision["id"])
    assert updated["validation_error"] == "keep-me"
    assert updated["result"] == {}
    assert updated["state"] == "failed"
    assert updated["validated_at"] is None
    assert isinstance(updated["finished_at"], float)


@pytest.mark.parametrize(
    "state",
    ["done", "failed", "rejected", "pending_human"],
)
def test_finish_decision_terminal_is_noop(conn, state):
    decision = routing.record_decision(
        conn,
        action="inspect",
        state=state,
        replay_key=f"term-{state}",
        validation_error="orig",
        reason="keep",
    )["decision"]
    before = routing.get_decision(conn, decision["id"])
    assert routing.finish_decision(
        conn,
        decision["id"],
        state="failed",
        validation_error="new",
        result={"x": 1},
    ) is False
    assert routing.get_decision(conn, decision["id"]) == before


@pytest.mark.parametrize(
    ("state", "has_validated", "has_finished"),
    [
        ("recorded", False, False),
        ("running", False, False),
        ("done", True, True),
        ("failed", False, True),
        ("rejected", True, True),
        ("pending_human", False, True),
    ],
)
def test_finish_decision_sets_timestamps(conn, state, has_validated, has_finished):
    decision = routing.record_decision(
        conn,
        action="inspect",
        state="recorded",
    )["decision"]
    assert routing.finish_decision(conn, decision["id"], state=state) is True
    updated = routing.get_decision(conn, decision["id"])
    assert updated["state"] == state
    if has_validated:
        assert isinstance(updated["validated_at"], float)
    else:
        assert updated["validated_at"] is None
    if has_finished:
        assert isinstance(updated["finished_at"], float)
    else:
        assert updated["finished_at"] is None


def test_decisions_filters_and_empty_means_all(conn):
    routing.record_decision(
        conn,
        action="a",
        state="running",
        session_id="s1",
        ticket_id="t1",
        trigger_id="g1",
        replay_key="f1",
    )
    routing.record_decision(
        conn,
        action="b",
        state="done",
        session_id="s2",
        ticket_id="t2",
        trigger_id="g2",
        replay_key="f2",
    )
    routing.record_decision(
        conn,
        action="c",
        state="running",
        session_id="s1",
        ticket_id="t2",
        trigger_id="g1",
        replay_key="f3",
    )
    running = routing.decisions(conn, state="running")
    assert {row["action"] for row in running} == {"a", "c"}
    assert {row["action"] for row in routing.decisions(conn, session_id="s2")} == {"b"}
    assert {row["action"] for row in routing.decisions(conn, ticket_id="t1")} == {"a"}
    by_trigger = routing.decisions(conn, trigger_id="g2")
    assert [row["action"] for row in by_trigger] == ["b"]
    both = routing.decisions(
        conn,
        state="running",
        session_id="s1",
        trigger_id="g1",
    )
    assert {row["action"] for row in both} == {"a", "c"}
    assert len(routing.decisions(conn)) == 3
    assert routing.decisions(conn, state="rejected") == []
    assert running[0]["args"] == {}
    assert running[0]["refs"] == []


def test_decisions_orders_by_created_at_then_rowid(conn):
    conn.executemany(
        """
        INSERT INTO routing_decisions (id, state, created_at, action)
        VALUES (?, 'recorded', ?, 'inspect')
        """,
        [("c", 4.0), ("a", 5.0), ("b", 5.0)],
    )
    assert [row["id"] for row in routing.decisions(conn)] == ["b", "a", "c"]


def test_decisions_limit_clamp(conn):
    conn.executemany(
        """
        INSERT INTO routing_decisions (id, state, created_at, action)
        VALUES (?, 'recorded', ?, 'inspect')
        """,
        [(f"id-{index:04d}", float(index)) for index in range(501)],
    )
    capped = routing.decisions(conn, limit=9999)
    assert len(capped) == 500
    assert capped[0]["id"] == "id-0500"
    assert capped[-1]["id"] == "id-0001"
    assert len(routing.decisions(conn, limit=500)) == 500
    one = routing.decisions(conn, limit=0)
    assert [row["id"] for row in one] == ["id-0500"]
    assert [row["id"] for row in routing.decisions(conn, limit=-3)] == ["id-0500"]
    defaulted = routing.decisions(conn)
    assert len(defaulted) == 200
    assert defaulted[0]["id"] == "id-0500"
    assert defaulted[-1]["id"] == "id-0301"


def test_decisions_parses_json_columns(conn):
    conn.execute(
        """
        INSERT INTO routing_decisions (
            id, state, created_at, action, args, refs, result
        ) VALUES ('j1', 'recorded', 1.0, 'inspect', ?, ?, ?)
        """,
        ('{"a": 1}', '["r"]', '{"ok": true}'),
    )
    row = routing.decisions(conn)[0]
    assert row["args"] == {"a": 1}
    assert row["refs"] == ["r"]
    assert row["result"] == {"ok": True}
    assert routing.get_decision(conn, "j1")["refs"] == ["r"]


def test_pending_count(conn):
    assert routing.pending_count(conn) == 0
    routing.record_decision(
        conn,
        action="a",
        state="pending_human",
        replay_key="p1",
    )
    routing.record_decision(
        conn,
        action="b",
        state="pending_human",
        replay_key="p2",
    )
    routing.record_decision(conn, action="c", state="done", replay_key="p3")
    routing.record_decision(conn, action="d", state="running", replay_key="p4")
    assert routing.pending_count(conn) == 2


def test_resolve_pending_only_matching_pending_rows(conn):
    keep = routing.record_decision(
        conn,
        action="a",
        state="pending_human",
        replay_key="keep",
        reason="stay",
    )["decision"]
    clear = routing.record_decision(
        conn,
        action="b",
        state="pending_human",
        replay_key="clear",
        reason="leave-me",
    )["decision"]
    recorded = routing.record_decision(
        conn,
        action="c",
        state="recorded",
        replay_key="other",
        reason="rec",
    )["decision"]
    blank = routing.record_decision(
        conn,
        action="d",
        state="pending_human",
        replay_key="",
        reason="blank",
    )["decision"]
    conn.execute(
        "UPDATE routing_decisions SET result = ? WHERE id = ?",
        ('{"keep": 1}', blank["id"]),
    )
    assert routing.resolve_pending(conn, replay_key="missing") is False
    assert routing.pending_count(conn) == 3
    before = time.time()
    assert routing.resolve_pending(conn, replay_key="clear", note="ok") is True
    after = time.time()
    cleared = routing.get_decision(conn, clear["id"])
    assert cleared["state"] == "done"
    assert cleared["reason"] == "leave-me"
    assert cleared["result"] == {"cleared": "ok"}
    assert before <= cleared["finished_at"] <= after
    assert cleared["validated_at"] is None
    assert routing.get_decision(conn, keep["id"])["state"] == "pending_human"
    assert routing.get_decision(conn, recorded["id"])["state"] == "recorded"
    assert routing.get_decision(conn, recorded["id"])["reason"] == "rec"
    assert routing.get_decision(conn, blank["id"])["state"] == "pending_human"
    assert routing.pending_count(conn) == 2
    assert routing.resolve_pending(conn, replay_key="clear", note="again") is False
    assert routing.resolve_pending(conn, replay_key="", note="") is True
    blank_done = routing.get_decision(conn, blank["id"])
    assert blank_done["state"] == "done"
    assert blank_done["reason"] == "blank"
    assert blank_done["result"] == {"keep": 1}
    assert blank_done["finished_at"] is not None
    assert routing.get_decision(conn, keep["id"])["state"] == "pending_human"
    stored = conn.execute(
        "SELECT result FROM routing_decisions WHERE id = ?",
        (clear["id"],),
    ).fetchone()[0]
    assert stored == json.dumps({"cleared": "ok"}, ensure_ascii=False)


def test_sweep_stale_turns_fails_only_old_running(conn):
    _seed_session(conn, "fresh")
    _seed_session(conn, "old")
    _seed_session(conn, "closed")
    now = 1_000_000.0
    fresh_id = _seed_turn(conn, session_id="fresh", started_at=now - 5)
    stale_id = _seed_turn(conn, session_id="old", started_at=now - 100)
    done_id = _seed_turn(
        conn,
        session_id="closed",
        state="done",
        started_at=now - 100,
        finished_at=1.0,
        error="nope",
    )
    assert routing.sweep_stale_turns(conn, stale_s=30, now=now) == [stale_id]
    fresh = dict(conn.execute(
        "SELECT state, error, finished_at FROM router_turns WHERE id = ?",
        (fresh_id,),
    ).fetchone())
    assert fresh == {"state": "running", "error": "", "finished_at": None}
    stale = dict(conn.execute(
        "SELECT state, error, finished_at FROM router_turns WHERE id = ?",
        (stale_id,),
    ).fetchone())
    assert stale == {"state": "failed", "error": "stale", "finished_at": now}
    closed = dict(conn.execute(
        "SELECT state, error, finished_at FROM router_turns WHERE id = ?",
        (done_id,),
    ).fetchone())
    assert closed == {"state": "done", "error": "nope", "finished_at": 1.0}
    assert routing.sweep_stale_turns(conn, stale_s=30, now=now) == []


def test_sweep_includes_exact_cutoff(conn):
    _seed_session(conn, "edge")
    _seed_session(conn, "newer")
    now = 5000.0
    stale_s = 50.0
    edge = _seed_turn(conn, session_id="edge", started_at=now - stale_s)
    newer = _seed_turn(
        conn,
        session_id="newer",
        started_at=(now - stale_s) + 1,
    )
    assert routing.sweep_stale_turns(conn, stale_s=stale_s, now=now) == [edge]
    edge_row = dict(conn.execute(
        "SELECT state, error, finished_at FROM router_turns WHERE id = ?",
        (edge,),
    ).fetchone())
    assert edge_row == {"state": "failed", "error": "stale", "finished_at": now}
    newer_row = dict(conn.execute(
        "SELECT state, error, finished_at FROM router_turns WHERE id = ?",
        (newer,),
    ).fetchone())
    assert newer_row == {"state": "running", "error": "", "finished_at": None}


@pytest.mark.parametrize("stale_s", [0, 0.0, -1, -0.01])
def test_sweep_rejects_non_positive(conn, stale_s):
    _seed_session(conn, "s")
    turn_id = _seed_turn(conn, session_id="s", started_at=1.0)
    with pytest.raises(ValueError):
        routing.sweep_stale_turns(conn, stale_s=stale_s, now=100)
    state = conn.execute(
        "SELECT state FROM router_turns WHERE id = ?",
        (turn_id,),
    ).fetchone()[0]
    assert state == "running"


def test_sweep_empty(conn):
    assert routing.sweep_stale_turns(conn, stale_s=10, now=100.0) == []


def test_sweep_returns_ids_oldest_first(conn):
    _seed_session(conn, "a")
    _seed_session(conn, "b")
    later = _seed_turn(conn, session_id="b", started_at=40)
    earlier = _seed_turn(conn, session_id="a", started_at=10)
    assert routing.sweep_stale_turns(conn, stale_s=10, now=100.0) == [earlier, later]


def test_find_turn_found_parses_json(conn):
    _seed_session(conn, "s1")
    turn_id = _seed_turn(
        conn,
        session_id="s1",
        state="failed",
        client_message_id="m1",
        trigger_ids=["t1", "t2"],
        tool_calls=[{"name": "inspect", "label": "查看"}],
        error="stale",
        finished_at=2.0,
    )
    found = routing.find_turn_by_client_message(conn, "s1", "m1")
    assert found is not None
    assert found["id"] == turn_id
    assert found["state"] == "failed"
    assert found["session_id"] == "s1"
    assert found["client_message_id"] == "m1"
    assert found["trigger_ids"] == ["t1", "t2"]
    assert found["tool_calls"] == [{"name": "inspect", "label": "查看"}]
    assert found["error"] == "stale"
    assert found["finished_at"] == 2.0


@pytest.mark.parametrize(
    ("session_id", "message_id"),
    [
        ("", "m1"),
        ("s1", ""),
        ("", ""),
        ("s1", "missing"),
        ("other", "m1"),
    ],
)
def test_find_turn_missing_or_empty(conn, session_id, message_id):
    _seed_session(conn, "s1")
    _seed_turn(
        conn,
        session_id="s1",
        client_message_id="m1",
        trigger_ids=["t"],
    )
    assert routing.find_turn_by_client_message(conn, session_id, message_id) is None


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("status", {"kind": "status", "raw": "status"}),
        ("pending", {"kind": "pending", "raw": "pending"}),
        ("help", {"kind": "help", "raw": "help"}),
        (
            "ticket T-1",
            {"kind": "ticket", "ref": "T-1", "raw": "ticket T-1"},
        ),
        (
            "dispatch D-1",
            {
                "kind": "dispatch",
                "ref": "D-1",
                "repo_target": "",
                "raw": "dispatch D-1",
            },
        ),
        (
            "dispatch D-1 repo/name",
            {
                "kind": "dispatch",
                "ref": "D-1",
                "repo_target": "repo/name",
                "raw": "dispatch D-1 repo/name",
            },
        ),
        (
            "cancel C-1",
            {"kind": "cancel", "ref": "C-1", "raw": "cancel C-1"},
        ),
        ("/status", {"kind": "status", "raw": "/status"}),
        ("/pending", {"kind": "pending", "raw": "/pending"}),
        ("/help", {"kind": "help", "raw": "/help"}),
        (
            "/ticket AbC",
            {"kind": "ticket", "ref": "AbC", "raw": "/ticket AbC"},
        ),
        (
            "/dispatch REF tgt",
            {
                "kind": "dispatch",
                "ref": "REF",
                "repo_target": "tgt",
                "raw": "/dispatch REF tgt",
            },
        ),
        ("/cancel Z", {"kind": "cancel", "ref": "Z", "raw": "/cancel Z"}),
        ("STATUS", {"kind": "status", "raw": "STATUS"}),
        ("PENDING", {"kind": "pending", "raw": "PENDING"}),
        ("HELP", {"kind": "help", "raw": "HELP"}),
        (
            "TICKET AbC",
            {"kind": "ticket", "ref": "AbC", "raw": "TICKET AbC"},
        ),
        (
            "DISPATCH ref Repo",
            {
                "kind": "dispatch",
                "ref": "ref",
                "repo_target": "Repo",
                "raw": "DISPATCH ref Repo",
            },
        ),
        ("CANCEL id", {"kind": "cancel", "ref": "id", "raw": "CANCEL id"}),
        ("  /Status  ", {"kind": "status", "raw": "/Status"}),
        ("\n /PENDING \t", {"kind": "pending", "raw": "/PENDING"}),
        ("  help   ", {"kind": "help", "raw": "help"}),
        (
            "  dispatch    ref    repo  ",
            {
                "kind": "dispatch",
                "ref": "ref",
                "repo_target": "repo",
                "raw": "dispatch    ref    repo",
            },
        ),
        (
            "/DISPATCH   AbC   Repo",
            {
                "kind": "dispatch",
                "ref": "AbC",
                "repo_target": "Repo",
                "raw": "/DISPATCH   AbC   Repo",
            },
        ),
        (
            "/dispatch all",
            {"kind": "dispatch_all", "repo_target": "", "raw": "/dispatch all"},
        ),
        (
            "dispatch ALL repo",
            {"kind": "dispatch_all", "repo_target": "repo", "raw": "dispatch ALL repo"},
        ),
        ("ticket", {"kind": None, "raw": "ticket"}),
        ("ticket a b", {"kind": None, "raw": "ticket a b"}),
        ("dispatch", {"kind": None, "raw": "dispatch"}),
        ("dispatch a b c", {"kind": None, "raw": "dispatch a b c"}),
        ("cancel", {"kind": None, "raw": "cancel"}),
        ("cancel a b", {"kind": None, "raw": "cancel a b"}),
        ("status extra", {"kind": None, "raw": "status extra"}),
        ("pending extra", {"kind": None, "raw": "pending extra"}),
        ("help extra", {"kind": None, "raw": "help extra"}),
        ("/status extra", {"kind": None, "raw": "/status extra"}),
        ("unknown", {"kind": None, "raw": "unknown"}),
        ("foo bar", {"kind": None, "raw": "foo bar"}),
        ("", {"kind": None, "raw": ""}),
        ("   ", {"kind": None, "raw": ""}),
        ("/", {"kind": None, "raw": "/"}),
        ("/unknown", {"kind": None, "raw": "/unknown"}),
    ],
)
def test_parse_command(message, expected):
    assert routing.parse_command(message) == expected
