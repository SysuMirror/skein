import time
from contextlib import closing

import pytest
from domain import seed
from helpers import machine, make_app

from skein import db, store, ui_api


@pytest.fixture()
def rig(tmp_path):
    rig = make_app(tmp_path)
    seed(rig.conn)
    return rig


def test_missing_token_is_unauthorized(rig):
    assert rig.client.get("/internal/tickets/anything").status_code == 401


def test_ticket_detail_includes_thread_triggers_workers_and_receipt(rig):
    detail = rig.client.get(
        "/internal/tickets/{}".format(
            rig.conn.execute("SELECT id FROM tickets").fetchone()["id"]
        ),
        headers=machine(),
    ).json()
    assert detail["ticket"]["source"] == "community"
    assert detail["thread"]["thread_key"] == "thread-1"
    assert len(detail["triggers"]) == 1
    assert len(detail["dispatches"]) == 1
    assert detail["workers"][0]["id"] == "w-1"
    assert detail["receipt"]["state"] == "passed"
    assert detail["receipt"]["command"] == "python -m pytest -q"


def test_ticket_detail_lists_repo_baselines(rig):
    rig.conn.execute(
        "INSERT INTO repo_baselines (repo_target, node_id, base_commit, verify_state,"
        " full_state, probed_at, created_at, updated_at)"
        " VALUES ('app', 'n1', 'abc1234', 'passed', 'timeout', 5, 5, 5)"
    )
    detail = rig.client.get(f"/internal/tickets/{_ticket_id(rig)}", headers=machine()).json()
    assert detail["repo_baselines"][0]["repo_target"] == "app"
    assert detail["repo_baselines"][0]["full_state"] == "timeout"


def test_ticket_detail_shows_split_parent_and_children(rig):
    parent = _ticket_id(rig)
    thread_id = store.ensure_thread(rig.conn, "community", "thread-child")
    child = store.create_ticket(
        rig.conn,
        title="Child one",
        thread_id=thread_id,
        source="community",
        external_id="event-child",
    )
    store.set_ticket_parent(rig.conn, child, parent)
    detail = rig.client.get(f"/internal/tickets/{parent}", headers=machine()).json()
    assert detail["split"]["parent"] is None
    assert [row["id"] for row in detail["split"]["children"]] == [child]
    assert detail["split"]["children"][0]["title"] == "Child one"
    child_detail = rig.client.get(f"/internal/tickets/{child}", headers=machine()).json()
    assert child_detail["split"]["parent"]["id"] == parent
    assert child_detail["split"]["children"] == []


def test_trigger_and_thread_queries(rig):
    triggers = rig.client.get("/internal/triggers", headers=machine()).json()["triggers"]
    assert triggers[0]["external_id"] == "event-1"
    thread_id = rig.conn.execute("SELECT id FROM threads").fetchone()["id"]
    thread = rig.client.get(f"/internal/threads/{thread_id}", headers=machine()).json()
    assert len(thread["tickets"]) == 1
    assert len(thread["triggers"]) == 1


def test_worker_detail(rig):
    worker = rig.client.get("/internal/workers/w-1", headers=machine()).json()
    assert worker["worker"]["state"] == "idle"
    assert worker["dispatch"]["id"] == "d-1"
    assert worker["turns"] == []


def test_topology(rig):
    topo = rig.client.get("/internal/topology", headers=machine()).json()
    assert set(topo) == {"nodes", "tickets", "dispatches", "workers"}
    assert topo["nodes"][0]["id"] == "n1"


def _ticket_id(rig) -> str:
    return rig.conn.execute("SELECT id FROM tickets").fetchone()["id"]


def _detail(rig) -> dict:
    return rig.client.get(f"/internal/tickets/{_ticket_id(rig)}", headers=machine()).json()


def test_ticket_detail_reports_the_review_policy_and_candidate(rig):
    ticket_id = _ticket_id(rig)
    detail = _detail(rig)

    assert detail["review"]["require_verification"] is True
    assert detail["review"]["pending_followup"] is False
    assert detail["review"]["verification_state"] == "passed"
    candidate_id = rig.conn.execute(
        "SELECT current_candidate_id FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()["current_candidate_id"]
    assert detail["review"]["candidate"] == {
        "ticket_id": ticket_id,
        "candidate_id": candidate_id,
        "dispatch_id": detail["receipt"]["dispatch_id"],
        "head_sha": detail["receipt"]["head_sha"],
    }


def test_ticket_detail_reports_the_configured_review_policy(tmp_path):
    rig = make_app(tmp_path, review_require_verification=False)
    seed(rig.conn)

    assert _detail(rig)["review"]["require_verification"] is False


@pytest.mark.parametrize("in_memory", [False, True])
def test_ticket_detail_uses_one_snapshot_during_a_followup(tmp_path, monkeypatch, in_memory):
    with closing(db.connect(":memory:" if in_memory else tmp_path / "snapshot.db")) as writer:
        db.migrate(writer)
        ticket_id = seed(writer, ticket_status="review")["ticket_id"]
        read_evidence = store.review_evidence

        def finish_followup_then_read(reader, ticket_id):
            # History has already been read. Finish B before reading the review candidate.
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE dispatches SET head_sha = 'B' WHERE id = 'd-1'")
            writer.execute("UPDATE verifications SET head_sha = 'B' WHERE id = 'v-1'")
            writer.execute("UPDATE candidates SET head_sha = 'B' WHERE dispatch_id = 'd-1'")
            writer.execute("COMMIT")
            return read_evidence(reader, ticket_id)

        with monkeypatch.context() as patch:
            patch.setattr(store, "review_evidence", finish_followup_then_read)
            first = ui_api.ticket_detail(writer, ticket_id)
        second = ui_api.ticket_detail(writer, ticket_id)

    for detail, expected in ((first, "abc1234"), (second, "B")):
        assert detail["dispatches"][0]["head_sha"] == expected
        assert detail["verifications"][0]["head_sha"] == expected
        assert detail["review"]["candidate"]["head_sha"] == detail["receipt"]["head_sha"] == expected


def test_ticket_detail_reports_a_pending_followup_for_this_ticket(rig):
    ticket_id = _ticket_id(rig)
    thread_id = rig.conn.execute("SELECT thread_id FROM tickets").fetchone()["thread_id"]
    now = time.time()
    store.bind_thread(rig.conn, thread_id, "ticket", ticket_id)
    store.claim_writer(
        rig.conn, thread_id=thread_id, ticket_id=ticket_id, worker_id="w-1"
    )
    rig.conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, thread_id, state, ticket_id, worker_id, created_at, updated_at)"
        " VALUES ('trg-pending', 'community', 'follow-1', ?, 'delivering', ?, 'w-1', ?, ?)",
        (thread_id, ticket_id, now, now),
    )

    assert _detail(rig)["review"]["pending_followup"] is True


def test_receipt_ignores_a_verification_recorded_for_another_ticket(rig):
    ticket_id = _ticket_id(rig)
    thread_id = rig.conn.execute("SELECT thread_id FROM tickets").fetchone()["thread_id"]
    now = time.time()
    rig.conn.execute(
        "INSERT INTO tickets"
        " (id, code, thread_id, title, source, external_id, status, created_at, updated_at)"
        " VALUES ('t-foreign', 'SK-FOREIGN', ?, 'Other', 'community', 'event-foreign',"
        " 'staged', ?, ?)",
        (thread_id, now, now),
    )
    rig.conn.execute("DELETE FROM verifications WHERE ticket_id = ?", (ticket_id,))
    rig.conn.execute(
        "INSERT INTO verifications"
        " (id, ticket_id, dispatch_id, head_sha, state, command, exit_code, log_tail, created_at)"
        " VALUES ('v-foreign', 't-foreign', 'd-1', 'abc1234', 'passed', 'make test', 0, 'ok', ?)",
        (now,),
    )

    detail = rig.client.get(f"/internal/tickets/{ticket_id}", headers=machine()).json()
    assert detail["receipt"]["state"] == "missing"
    assert detail["review"]["verification_state"] == "missing"


def test_receipt_follows_the_current_candidate_not_the_newest_dispatch(rig):
    ticket_id = _ticket_id(rig)
    rig.conn.execute("UPDATE dispatches SET created_at = 1 WHERE id = 'd-1'")
    rig.conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, head_sha, created_at, updated_at)"
        " VALUES ('d-2', ?, 'n1', 'w-2', 'app', 'done', 'def5678', 2, 2)",
        (ticket_id,),
    )

    detail = _detail(rig)
    assert detail["dispatches"][0]["id"] == "d-2"
    # A dispatch alone is not evidence until it becomes the ticket's candidate.
    assert detail["receipt"]["dispatch_id"] == "d-1"
    store.create_candidate(
        rig.conn,
        ticket_id=ticket_id,
        dispatch_id="d-2",
        worker_id="w-2",
        repo_target="app",
        base_sha="",
        head_sha="def5678",
        branch="fix/sk-2",
    )
    detail = _detail(rig)
    assert detail["receipt"]["dispatch_id"] == "d-2"
    assert detail["receipt"]["head_sha"] == "def5678"
    assert detail["receipt"]["state"] == "missing"


def test_unpushed_followup_does_not_offer_the_previous_pr_as_its_delivery(rig):
    rig.conn.execute(
        "UPDATE dispatches SET head_sha = 'local-b', pushed = 0, push_error = 'offline',"
        " pr_url = 'https://example.com/pull/1', pr_base = 'main' WHERE id = 'd-1'"
    )
    detail = _detail(rig)
    assert detail["dispatches"][0]["pr_url"] == "https://example.com/pull/1"
    assert (detail["receipt"]["pr_url"], detail["receipt"]["pr_base"]) == ("", "")
    assert detail["receipt"]["push_error"] == "offline"


def test_receipt_does_not_mask_a_failed_latest_verification(rig):
    ticket_id = _ticket_id(rig)
    rig.conn.execute("UPDATE verifications SET created_at = 1 WHERE id = 'v-1'")
    rig.conn.execute(
        "INSERT INTO verifications"
        " (id, ticket_id, dispatch_id, head_sha, state, command, exit_code, log_tail, created_at)"
        " VALUES ('v-2', ?, 'd-1', 'abc1234', 'failed', 'make test', 1, 'boom', 2)",
        (ticket_id,),
    )

    detail = _detail(rig)
    assert detail["receipt"]["state"] == "failed"
    assert detail["receipt"]["exit_code"] == 1


def test_receipt_ignores_a_verification_for_another_head(rig):
    ticket_id = _ticket_id(rig)
    rig.conn.execute("UPDATE dispatches SET created_at = 1 WHERE id = 'd-1'")
    rig.conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, head_sha, created_at, updated_at)"
        " VALUES ('d-2', ?, 'n1', 'w-2', 'app', 'done', 'new-sha', 2, 2)",
        (ticket_id,),
    )
    rig.conn.execute(
        "INSERT INTO verifications"
        " (id, ticket_id, dispatch_id, head_sha, state, command, exit_code, log_tail, created_at)"
        " VALUES ('v-2', ?, 'd-2', 'old-sha', 'passed', 'make test', 0, 'ok', 2)",
        (ticket_id,),
    )
    store.create_candidate(
        rig.conn,
        ticket_id=ticket_id,
        dispatch_id="d-2",
        worker_id="w-2",
        repo_target="app",
        base_sha="",
        head_sha="new-sha",
        branch="fix/sk-2",
    )

    detail = _detail(rig)
    assert detail["receipt"]["dispatch_id"] == "d-2"
    assert detail["receipt"]["head_sha"] == "new-sha"
    assert detail["receipt"]["state"] == "missing"


def test_ticket_detail_carries_the_thread_dossier(rig):
    ticket_id = _ticket_id(rig)
    thread_id = rig.conn.execute(
        "SELECT thread_id FROM tickets WHERE id = ?", (ticket_id,)
    ).fetchone()["thread_id"]
    other = store.create_ticket(
        rig.conn,
        title="The login button crashes Safari",
        thread_id=thread_id,
        source="community",
        external_id="event-2",
        summary="The button crashes Safari on tap.",
        requester="user:2",
    )
    now = time.time()
    rig.conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, connector_id, thread_id, actor, text, state, created_at, updated_at)"
        " VALUES ('trg-2', 'community', 'event-2', 'con-1', ?, 'user:2', 'Safari crashes.',"
        "         'recorded', ?, ?)",
        (thread_id, now, now),
    )

    # Ask for the seeded ticket explicitly; a plain "LIMIT 1" now matches either row.
    detail = rig.client.get(f"/internal/tickets/{ticket_id}", headers=machine()).json()
    context = detail["thread_context"]
    # Same-thread tickets are listed newest-first, this ticket excluded.
    assert [t["id"] for t in context["tickets"]] == [other]
    assert context["tickets"][0]["code"].startswith("SK-")
    # Thread-level triggers include the new one plus the seeded one, newest-first.
    assert [t["id"] for t in context["triggers"]][:2] == ["trg-2", "trg-1"]
    # The remaining dossier groups stay present even when empty.
    assert detail["links"] == []
    assert detail["bindings"] == []
    assert detail["decisions"] == []
