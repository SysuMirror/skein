"""Inbox read model: review, decision, blocked, and disclosure cards."""

from __future__ import annotations

import json
import time

import pytest

from skein import db, inbox, store

_BANNED = {"age_s", "generated_at"}


@pytest.fixture()
def conn(tmp_path):
    conn = db.connect(tmp_path / "i.db")
    db.migrate(conn)
    yield conn
    conn.close()


def _review_ticket(
    conn,
    n: int,
    *,
    title: str | None = None,
    updated_at: float | None = None,
    status: str = "review",
) -> str:
    ticket_id = store.create_ticket(
        conn,
        title=title or f"Review {n}",
        thread_id=store.ensure_thread(conn, "community", f"t{n}"),
        source="community",
        external_id=f"e{n}",
    )
    if status != "staged":
        assert store.transition_ticket(conn, ticket_id, ("staged",), status)
    if updated_at is not None:
        conn.execute(
            "UPDATE tickets SET updated_at = ? WHERE id = ?",
            (updated_at, ticket_id),
        )
    return ticket_id


def _decision(
    conn,
    *,
    action: str = "dispatch",
    scope: str = "ticket",
    reason: str = "needs a person",
    ticket_id: str | None = "",
    session_id: str = "sess",
    state: str = "pending_human",
    created_at: float = 1.0,
) -> str:
    decision_id = db.new_id()
    conn.execute(
        "INSERT INTO routing_decisions"
        " (id, action, scope, session_id, ticket_id, reason, state, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (decision_id, action, scope, session_id, ticket_id, reason, state, created_at),
    )
    return decision_id


def _trigger(
    conn,
    n: int,
    *,
    ticket_id: str | None,
    state: str = "routed",
    reason: str = "resume_unavailable",
    updated_at: float = 1.0,
) -> str:
    trigger_id = db.new_id()
    thread_id = store.ensure_thread(conn, "community", f"trig{n}")
    conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, thread_id, state, reason, ticket_id,"
        "  created_at, updated_at)"
        " VALUES (?, 'community', ?, ?, ?, ?, ?, ?, ?)",
        (
            trigger_id,
            f"trig-ext-{n}",
            thread_id,
            state,
            reason,
            ticket_id,
            updated_at,
            updated_at,
        ),
    )
    return trigger_id


def _outbox(
    conn,
    n: int,
    *,
    kind: str = "thread.reply",
    state: str = "failed",
    last_error: str = "timeout",
    attempts: int = 1,
    created_at: float = 1.0,
    updated_at: float = 1.0,
) -> str:
    row_id = db.new_id()
    dedup = f"dedup-{kind}-{n}"
    conn.execute(
        "INSERT INTO outbox"
        " (id, kind, dedup_key, payload, state, attempts, next_attempt_at,"
        "  last_error, created_at, updated_at)"
        " VALUES (?, ?, ?, '{}', ?, ?, 0, ?, ?, ?)",
        (row_id, kind, dedup, state, attempts, last_error, created_at, updated_at),
    )
    return row_id


def _brake(conn, payload: object) -> None:
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    conn.execute(
        "INSERT INTO kv (key, value) VALUES ('router:blocked', ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (raw,),
    )


def _dispatch(
    conn,
    ticket_id: str,
    *,
    head_sha: str,
    pr_url: str,
) -> str:
    dispatch_id = db.new_id()
    now = time.time()
    conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, head_sha, pr_url,"
        "  created_at, updated_at)"
        " VALUES (?, ?, 'n', 'w', 'app', 'done', ?, ?, ?, ?)",
        (dispatch_id, ticket_id, head_sha, pr_url, now, now),
    )
    return dispatch_id


def _candidate(
    conn,
    ticket_id: str,
    dispatch_id: str,
    *,
    head_sha: str,
    state: str = "ready",
    current: bool = True,
) -> str:
    candidate_id = db.new_id()
    now = time.time()
    conn.execute(
        "INSERT INTO candidates"
        " (id, ticket_id, dispatch_id, head_sha, branch, state, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 'feat', ?, ?, ?)",
        (candidate_id, ticket_id, dispatch_id, head_sha, state, now, now),
    )
    if current:
        conn.execute(
            "UPDATE tickets SET current_candidate_id = ? WHERE id = ?",
            (candidate_id, ticket_id),
        )
    return candidate_id


def _verification(
    conn,
    ticket_id: str,
    dispatch_id: str,
    *,
    head_sha: str,
    state: str,
    table: str = "verifications",
) -> None:
    now = time.time()
    conn.execute(
        f"INSERT INTO {table}"
        " (id, ticket_id, dispatch_id, head_sha, state, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (db.new_id(), ticket_id, dispatch_id, head_sha, state, now),
    )


def _walk_banned(value: object) -> None:
    if isinstance(value, dict):
        assert _BANNED.isdisjoint(value)
        for item in value.values():
            _walk_banned(item)
    elif isinstance(value, list):
        for item in value:
            _walk_banned(item)


def _assert_str_ids(card: dict) -> None:
    for key in ("id", "ticket_id", "trigger_id"):
        if key in card:
            assert isinstance(card[key], str)
            assert card[key] != "None"


def test_inbox_groups_constant():
    assert inbox.INBOX_GROUPS == ("review", "changes", "decision", "blocked", "disclosure")


def test_empty_database_returns_empty_groups(conn):
    payload = inbox.build(conn)
    assert tuple(payload) == inbox.INBOX_GROUPS
    for name in inbox.INBOX_GROUPS:
        assert payload[name] == {"count": 0, "cards": []}
        assert isinstance(payload[name]["count"], int)
        assert isinstance(payload[name]["cards"], list)


def test_review_card_fields_and_stored_timestamp(conn):
    stamp = time.time()
    ticket_id = _review_ticket(conn, 1, title="Fix the gate", updated_at=stamp)
    code = conn.execute("SELECT code FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    evidence = store.review_evidence(conn, ticket_id)
    card = inbox.build(conn)["review"]["cards"][0]
    assert card == {
        "ticket_id": ticket_id,
        "code": code["code"],
        "title": "Fix the gate",
        "head_sha": "",
        "verification_state": evidence["state"],
        "control_verification_state": evidence["control_state"],
        "pr_url": "",
        "updated_at": stamp,
    }
    assert isinstance(card["updated_at"], float)


def test_review_integer_timestamp_is_float(conn):
    _review_ticket(conn, 1, updated_at=12)
    card = inbox.build(conn)["review"]["cards"][0]
    assert type(card["updated_at"]) is float
    assert card["updated_at"] == 12.0


def test_review_orders_newest_updated_at_first(conn):
    first = _review_ticket(conn, 1, updated_at=1.0)
    third = _review_ticket(conn, 2, updated_at=3.0)
    second = _review_ticket(conn, 3, updated_at=2.0)
    cards = inbox.build(conn)["review"]["cards"]
    assert [card["ticket_id"] for card in cards] == [third, second, first]


def test_review_ties_break_on_rowid_desc(conn):
    older = _review_ticket(conn, 1, updated_at=5.0)
    newer = _review_ticket(conn, 2, updated_at=5.0)
    cards = inbox.build(conn)["review"]["cards"]
    assert [card["ticket_id"] for card in cards] == [newer, older]


def test_review_excludes_other_statuses(conn):
    kept = _review_ticket(conn, 1, updated_at=2.0)
    others = ("staged", "assigned", "running", "revising", "done", "rejected")
    for offset, status in enumerate(others):
        _review_ticket(conn, offset + 2, status=status, updated_at=9.0)
    group = inbox.build(conn)["review"]
    assert group["count"] == 1
    assert [card["ticket_id"] for card in group["cards"]] == [kept]


def test_review_count_is_full_when_cards_trimmed(conn):
    ids = [_review_ticket(conn, n, updated_at=float(n)) for n in range(1, 4)]
    group = inbox.build(conn, limit=1)["review"]
    assert group["count"] == 3
    assert len(group["cards"]) == 1
    assert group["cards"][0]["ticket_id"] == ids[-1]


def test_review_matches_review_evidence_for_current_head(conn):
    ticket_id = _review_ticket(conn, 1, updated_at=4.0)
    dispatch_id = _dispatch(
        conn, ticket_id, head_sha="bbbb", pr_url="https://example.test/pr/1"
    )
    _candidate(conn, ticket_id, dispatch_id, head_sha="aaaa", state="superseded", current=False)
    _candidate(conn, ticket_id, dispatch_id, head_sha="bbbb", state="ready", current=True)
    _verification(conn, ticket_id, dispatch_id, head_sha="aaaa", state="failed")
    _verification(conn, ticket_id, dispatch_id, head_sha="bbbb", state="passed")
    _verification(
        conn,
        ticket_id,
        dispatch_id,
        head_sha="aaaa",
        state="passed",
        table="control_verifications",
    )
    _verification(
        conn,
        ticket_id,
        dispatch_id,
        head_sha="bbbb",
        state="failed",
        table="control_verifications",
    )
    evidence = store.review_evidence(conn, ticket_id)
    current = store.current_candidate(conn, ticket_id)
    card = inbox.build(conn)["review"]["cards"][0]
    assert current is not None
    assert card["head_sha"] == evidence["head_sha"] == current["head_sha"] == "bbbb"
    assert card["verification_state"] == evidence["state"] == "passed"
    assert card["control_verification_state"] == evidence["control_state"] == "failed"
    assert evidence["dispatch"] is not None
    assert card["pr_url"] == evidence["dispatch"]["pr_url"]


def test_review_without_verification_matches_evidence(conn):
    ticket_id = _review_ticket(conn, 1, updated_at=4.0)
    dispatch_id = _dispatch(conn, ticket_id, head_sha="cccc", pr_url="")
    _candidate(conn, ticket_id, dispatch_id, head_sha="cccc")
    evidence = store.review_evidence(conn, ticket_id)
    card = inbox.build(conn)["review"]["cards"][0]
    assert card["head_sha"] == evidence["head_sha"] == "cccc"
    assert card["verification_state"] == evidence["state"] == "missing"
    assert card["control_verification_state"] == evidence["control_state"] == "missing"
    assert card["pr_url"] == ""


def test_review_without_candidate_has_no_reviewable_evidence(conn):
    ticket_id = _review_ticket(conn, 1, updated_at=4.0)
    _dispatch(conn, ticket_id, head_sha="abc", pr_url="https://example.test/pr/9")
    evidence = store.review_evidence(conn, ticket_id)
    card = inbox.build(conn)["review"]["cards"][0]
    assert evidence["candidate"] is None
    assert evidence["dispatch"] is None
    assert evidence["head_sha"] == ""
    assert card["head_sha"] == ""
    assert card["pr_url"] == ""
    assert card["verification_state"] == evidence["state"] == "missing"
    assert card["control_verification_state"] == evidence["control_state"] == "missing"


def test_decision_card_fields(conn):
    ticket_id = _review_ticket(conn, 1, updated_at=1.0)
    code = store.ticket_ref(conn, ticket_id)["code"]
    decision_id = _decision(
        conn,
        action="ask_human",
        scope="repo",
        reason="two targets",
        ticket_id=ticket_id,
        session_id="sess-9",
        created_at=8.5,
    )
    group = inbox.build(conn)["decision"]
    assert group["count"] == 1
    assert group["cards"] == [
        {
            "id": decision_id,
            "action": "ask_human",
            "scope": "repo",
            "reason": "two targets",
            "ticket_id": ticket_id,
            "ticket_code": code,
            "session_id": "sess-9",
            "args": {},
            "created_at": 8.5,
        }
    ]
    assert type(group["cards"][0]["created_at"]) is float
    assert type(group["cards"][0]["id"]) is str
    assert type(group["cards"][0]["ticket_id"]) is str


def test_decision_card_carries_the_hold_reason_details(conn):
    ticket_id = _review_ticket(conn, 2, status="staged", updated_at=1.0)
    code = store.ticket_ref(conn, ticket_id)["code"]
    args = {
        "ticket": code,
        "failures": 3,
        "last_error": "API Error: gateway down",
        "last_dispatch_id": "d-1",
    }
    conn.execute(
        "INSERT INTO routing_decisions"
        " (id, action, scope, ticket_id, reason, state, args, created_at)"
        " VALUES ('hold-1', 'dispatch', 'tick', ?, 'repeated_dispatch_failures',"
        " 'pending_human', ?, 2.0)",
        (ticket_id, json.dumps(args, ensure_ascii=False)),
    )
    card = inbox.build(conn)["decision"]["cards"][0]
    assert card["ticket_code"] == code
    assert card["args"] == args


def test_decision_orders_newest_created_at_first(conn):
    first = _decision(conn, created_at=1.0)
    third = _decision(conn, created_at=3.0)
    second = _decision(conn, created_at=2.0)
    cards = inbox.build(conn)["decision"]["cards"]
    assert [card["id"] for card in cards] == [third, second, first]


def test_decision_ties_break_on_rowid_desc(conn):
    older = _decision(conn, created_at=4.0)
    newer = _decision(conn, created_at=4.0)
    cards = inbox.build(conn)["decision"]["cards"]
    assert [card["id"] for card in cards] == [newer, older]


def test_decision_null_ticket_id_is_empty_string(conn):
    decision_id = _decision(conn, ticket_id=None, created_at=2.0)
    card = inbox.build(conn)["decision"]["cards"][0]
    assert card["id"] == decision_id
    assert card["ticket_id"] == ""
    assert type(card["ticket_id"]) is str


def test_decision_excludes_other_states(conn):
    kept = _decision(conn, created_at=1.0)
    for state in ("recorded", "running", "done", "failed", "rejected"):
        _decision(conn, state=state, created_at=9.0)
    group = inbox.build(conn)["decision"]
    assert group["count"] == 1
    assert [card["id"] for card in group["cards"]] == [kept]


def test_decision_count_is_full_when_cards_trimmed(conn):
    ids = [_decision(conn, created_at=float(n)) for n in range(1, 4)]
    group = inbox.build(conn, limit=1)["decision"]
    assert group["count"] == 3
    assert len(group["cards"]) == 1
    assert group["cards"][0]["id"] == ids[-1]


def test_blocked_brake_absent(conn):
    assert inbox.build(conn)["blocked"] == {"count": 0, "cards": []}


def test_blocked_unrelated_kv_key_is_ignored(conn):
    conn.execute("INSERT INTO kv (key, value) VALUES ('router:paused', '1')")
    assert inbox.build(conn)["blocked"]["count"] == 0


@pytest.mark.parametrize("raw", ["", "   ", "{", "null", "[]", '"x"', "12", "not-json"])
def test_blocked_malformed_brake_is_skipped(conn, raw):
    _brake(conn, raw)
    assert inbox.build(conn)["blocked"] == {"count": 0, "cards": []}


def test_blocked_non_numeric_at_is_skipped(conn):
    _brake(conn, {"source": "router", "reason": "cap", "at": "nope"})
    assert inbox.build(conn)["blocked"]["count"] == 0


def test_blocked_valid_brake_card_once(conn):
    _brake(conn, {"source": "router", "reason": "daily cap", "at": 42})
    group = inbox.build(conn)["blocked"]
    assert group["count"] == 1
    assert group["cards"] == [
        {
            "kind": "router_blocked",
            "reason": "daily cap",
            "source": "router",
            "at": 42.0,
        }
    ]
    assert type(group["cards"][0]["at"]) is float


def test_blocked_brake_upsert_stays_one_card(conn):
    _brake(conn, {"source": "router", "reason": "first", "at": 1.0})
    _brake(conn, {"source": "budget", "reason": "second", "at": 2.5})
    group = inbox.build(conn)["blocked"]
    assert group["count"] == 1
    assert group["cards"][0]["reason"] == "second"
    assert group["cards"][0]["source"] == "budget"
    assert group["cards"][0]["at"] == 2.5


def test_blocked_brake_defaults_missing_text(conn):
    _brake(conn, {"source": 7, "reason": None, "at": 1.5})
    card = inbox.build(conn)["blocked"]["cards"][0]
    assert card["source"] == "7"
    assert card["reason"] == ""
    assert card["at"] == 1.5


def test_blocked_resume_unavailable_card(conn):
    ticket_id = _review_ticket(conn, 1, updated_at=1.0)
    trigger_id = _trigger(conn, 1, ticket_id=ticket_id, updated_at=8.0)
    group = inbox.build(conn)["blocked"]
    assert group["count"] == 1
    assert group["cards"] == [
        {
            "kind": "resume_unavailable",
            "trigger_id": trigger_id,
            "ticket_id": ticket_id,
            "at": 8.0,
        }
    ]
    assert type(group["cards"][0]["trigger_id"]) is str
    assert type(group["cards"][0]["ticket_id"]) is str


def test_blocked_null_ticket_id_is_empty_string(conn):
    trigger_id = _trigger(conn, 1, ticket_id=None, updated_at=3.0)
    card = inbox.build(conn)["blocked"]["cards"][0]
    assert card["trigger_id"] == trigger_id
    assert card["ticket_id"] == ""


def test_blocked_ignores_other_trigger_states_and_reasons(conn):
    kept = _trigger(conn, 1, ticket_id="tkt", updated_at=2.0)
    _trigger(conn, 2, ticket_id="tkt", state="queued", updated_at=9.0)
    _trigger(conn, 3, ticket_id="tkt", state="done", updated_at=9.0)
    _trigger(conn, 4, ticket_id="tkt", reason="", updated_at=9.0)
    _trigger(conn, 5, ticket_id="tkt", reason="other", updated_at=9.0)
    group = inbox.build(conn)["blocked"]
    assert group["count"] == 1
    assert group["cards"][0]["trigger_id"] == kept


def test_blocked_merges_sources_newest_first(conn):
    _brake(conn, {"source": "router", "reason": "paused work", "at": 50.0})
    older = _trigger(conn, 1, ticket_id="a", updated_at=40.0)
    newer = _trigger(conn, 2, ticket_id="b", updated_at=60.0)
    cards = inbox.build(conn)["blocked"]["cards"]
    assert [card["at"] for card in cards] == [60.0, 50.0, 40.0]
    assert cards[0]["kind"] == "resume_unavailable"
    assert cards[0]["trigger_id"] == newer
    assert cards[1]["kind"] == "router_blocked"
    assert cards[2]["trigger_id"] == older


def test_blocked_equal_timestamp_keeps_brake_before_trigger(conn):
    _brake(conn, {"source": "router", "reason": "cap", "at": 7.0})
    _trigger(conn, 1, ticket_id="a", updated_at=7.0)
    cards = inbox.build(conn)["blocked"]["cards"]
    assert [card["kind"] for card in cards] == ["router_blocked", "resume_unavailable"]


def test_blocked_count_includes_every_fact_before_trim(conn):
    _brake(conn, {"source": "router", "reason": "cap", "at": 0.5})
    ids = [_trigger(conn, n, ticket_id="a", updated_at=float(n)) for n in range(1, 4)]
    group = inbox.build(conn, limit=1)["blocked"]
    assert group["count"] == 4
    assert len(group["cards"]) == 1
    assert group["cards"][0]["trigger_id"] == ids[-1]


def test_disclosure_card_fields(conn):
    row_id = _outbox(
        conn,
        1,
        kind="callback",
        last_error="HTTP 502",
        attempts=4,
        created_at=2.0,
        updated_at=6.5,
    )
    group = inbox.build(conn)["disclosure"]
    assert group["count"] == 1
    assert group["cards"] == [
        {
            "id": row_id,
            "kind": "callback",
            "dedup_key": "dedup-callback-1",
            "last_error": "HTTP 502",
            "attempts": 4,
            "created_at": 2.0,
            "updated_at": 6.5,
        }
    ]
    card = group["cards"][0]
    assert type(card["attempts"]) is int
    assert type(card["id"]) is str
    assert type(card["created_at"]) is float
    assert type(card["updated_at"]) is float


def test_disclosure_empty_last_error_stays_blank(conn):
    _outbox(conn, 1, last_error="", attempts=0, updated_at=1.0)
    card = inbox.build(conn)["disclosure"]["cards"][0]
    assert card["last_error"] == ""
    assert card["attempts"] == 0
    assert type(card["attempts"]) is int


def test_disclosure_orders_newest_first(conn):
    first = _outbox(conn, 1, updated_at=1.0)
    third = _outbox(conn, 2, updated_at=3.0)
    second = _outbox(conn, 3, updated_at=2.0)
    cards = inbox.build(conn)["disclosure"]["cards"]
    assert [card["id"] for card in cards] == [third, second, first]


def test_disclosure_orders_by_updated_at_not_created_at(conn):
    older = _outbox(conn, 1, created_at=10.0, updated_at=1.0)
    newer = _outbox(conn, 2, created_at=2.0, updated_at=9.0)
    cards = inbox.build(conn)["disclosure"]["cards"]
    assert [card["id"] for card in cards] == [newer, older]
    assert cards[0]["created_at"] == 2.0
    assert cards[0]["updated_at"] == 9.0
    assert cards[1]["created_at"] == 10.0
    assert cards[1]["updated_at"] == 1.0


def test_disclosure_ties_break_on_rowid_desc(conn):
    older = _outbox(conn, 1, updated_at=4.0)
    newer = _outbox(conn, 2, updated_at=4.0)
    cards = inbox.build(conn)["disclosure"]["cards"]
    assert [card["id"] for card in cards] == [newer, older]


def test_disclosure_includes_only_failed(conn):
    failed = _outbox(conn, 1, state="failed", updated_at=1.0)
    _outbox(conn, 2, state="pending", updated_at=5.0)
    _outbox(conn, 3, state="done", updated_at=9.0)
    group = inbox.build(conn)["disclosure"]
    assert group["count"] == 1
    assert [card["id"] for card in group["cards"]] == [failed]


def test_disclosure_count_is_full_when_cards_trimmed(conn):
    ids = [_outbox(conn, n, updated_at=float(n)) for n in range(1, 4)]
    group = inbox.build(conn, limit=1)["disclosure"]
    assert group["count"] == 3
    assert len(group["cards"]) == 1
    assert group["cards"][0]["id"] == ids[-1]


def test_limit_applies_inside_each_group(conn):
    review_ids = [_review_ticket(conn, n, updated_at=float(n)) for n in (1, 2)]
    change_ids = [
        _review_ticket(conn, n, status="revising", updated_at=float(n))
        for n in (3, 4)
    ]
    decision_ids = [_decision(conn, created_at=float(n)) for n in (1, 2)]
    trigger_ids = [_trigger(conn, n, ticket_id="a", updated_at=float(n)) for n in (1, 2)]
    outbox_ids = [_outbox(conn, n, updated_at=float(n)) for n in (1, 2)]
    payload = inbox.build(conn, limit=1)
    assert payload["review"]["count"] == 2
    assert payload["changes"]["count"] == 2
    assert payload["decision"]["count"] == 2
    assert payload["blocked"]["count"] == 2
    assert payload["disclosure"]["count"] == 2
    assert payload["review"]["cards"][0]["ticket_id"] == review_ids[-1]
    assert payload["changes"]["cards"][0]["ticket_id"] == change_ids[-1]
    assert payload["decision"]["cards"][0]["id"] == decision_ids[-1]
    assert payload["blocked"]["cards"][0]["trigger_id"] == trigger_ids[-1]
    assert payload["disclosure"]["cards"][0]["id"] == outbox_ids[-1]
    for name in inbox.INBOX_GROUPS:
        assert len(payload[name]["cards"]) == 1


def test_changes_card_fields_and_active_flag(conn):
    ticket_id = _review_ticket(conn, 3, title="Revise the button", status="revising", updated_at=7.0)
    dispatch_id = _dispatch(conn, ticket_id, head_sha="hhh", pr_url="")
    _candidate(conn, ticket_id, dispatch_id, head_sha="hhh")
    conn.execute(
        "INSERT INTO authorization_decisions"
        " (id, work_kind, work_id, kind, decision, actor, actor_kind, head_sha, reason,"
        "  version, created_at)"
        " VALUES ('ad-1', 'ticket', ?, 'review', 'request_changes', 'reviewer', 'human',"
        "         'hhh', 'Please use the shared component', 1, 5.0)",
        (ticket_id,),
    )
    group = inbox.build(conn)["changes"]
    assert group["count"] == 1
    card = group["cards"][0]
    assert card == {
        "ticket_id": ticket_id,
        "code": store.ticket_ref(conn, ticket_id)["code"],
        "title": "Revise the button",
        "head_sha": "hhh",
        "requested_by": "reviewer",
        "reason": "Please use the shared component",
        "active": False,
        "updated_at": 7.0,
    }
    conn.execute(
        "UPDATE dispatches SET state = 'dispatched' WHERE id = ?",
        (dispatch_id,),
    )
    assert inbox.build(conn)["changes"]["cards"][0]["active"] is True


def test_limit_zero_clamps_to_one(conn):
    ids = [_review_ticket(conn, n, updated_at=float(n)) for n in (1, 2)]
    group = inbox.build(conn, limit=0)["review"]
    assert group["count"] == 2
    assert len(group["cards"]) == 1
    assert group["cards"][0]["ticket_id"] == ids[-1]


def test_limit_negative_clamps_to_one(conn):
    _review_ticket(conn, 1, updated_at=1.0)
    _review_ticket(conn, 2, updated_at=2.0)
    group = inbox.build(conn, limit=-30)["review"]
    assert group["count"] == 2
    assert len(group["cards"]) == 1


def test_limit_200_does_not_pad(conn):
    _review_ticket(conn, 1, updated_at=1.0)
    group = inbox.build(conn, limit=200)["review"]
    assert group["count"] == 1
    assert len(group["cards"]) == 1


def test_limit_above_200_clamps_cards_to_200(conn):
    for n in range(1, 202):
        _review_ticket(conn, n, updated_at=float(n))
    group = inbox.build(conn, limit=9999)["review"]
    assert group["count"] == 201
    assert len(group["cards"]) == 200
    assert group["cards"][0]["updated_at"] == 201.0
    assert group["cards"][-1]["updated_at"] == 2.0


def test_default_limit_returns_at_most_50_cards(conn):
    for n in range(1, 56):
        _decision(conn, created_at=float(n))
    group = inbox.build(conn)["decision"]
    assert group["count"] == 55
    assert len(group["cards"]) == 50
    assert group["cards"][0]["created_at"] == 55.0


def test_no_age_or_generated_at_anywhere(conn):
    ticket_id = _review_ticket(conn, 1, updated_at=3.0)
    _review_ticket(conn, 2, status="revising", updated_at=3.5)
    dispatch_id = _dispatch(conn, ticket_id, head_sha="hhh", pr_url="https://example.test/p")
    _candidate(conn, ticket_id, dispatch_id, head_sha="hhh")
    _verification(conn, ticket_id, dispatch_id, head_sha="hhh", state="passed")
    _decision(conn, ticket_id=ticket_id, created_at=3.0)
    _brake(conn, {"source": "router", "reason": "cap", "at": 4.0})
    _trigger(conn, 1, ticket_id=ticket_id, updated_at=2.0)
    _outbox(conn, 1, updated_at=5.0)
    payload = inbox.build(conn)
    _walk_banned(payload)
    for name in inbox.INBOX_GROUPS:
        assert payload[name]["count"] >= 1
        assert payload[name]["cards"]
        for card in payload[name]["cards"]:
            _assert_str_ids(card)


def test_repeated_build_is_identical(conn):
    ticket_id = _review_ticket(conn, 1, updated_at=3.0)
    _decision(conn, ticket_id=ticket_id, created_at=3.0)
    _brake(conn, {"source": "router", "reason": "cap", "at": 4.0})
    _trigger(conn, 1, ticket_id=ticket_id, updated_at=2.0)
    _outbox(conn, 1, updated_at=5.0)
    assert inbox.build(conn) == inbox.build(conn)


def test_build_does_not_invent_cards_for_empty_groups(conn):
    _review_ticket(conn, 1, updated_at=1.0)
    payload = inbox.build(conn)
    assert payload["review"]["count"] == 1
    assert payload["changes"] == {"count": 0, "cards": []}
    assert payload["decision"] == {"count": 0, "cards": []}
    assert payload["blocked"] == {"count": 0, "cards": []}
    assert payload["disclosure"] == {"count": 0, "cards": []}
