"""Context bundles: sourced slices, redaction, budget and the read route."""

from __future__ import annotations

import json
import time

import pytest
from domain import seed
from helpers import machine, make_app

from skein import context, db


@pytest.fixture()
def conn(tmp_path):
    connection = db.connect(tmp_path / "context.db")
    db.migrate(connection)
    yield connection
    connection.close()


def _seed_full(conn) -> dict:
    now = time.time()
    conn.execute(
        "INSERT INTO threads (id, source, thread_key, created_at, updated_at)"
        " VALUES ('th1', 'community', 'issue:42', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO services"
        " (id, name, owner, environment, deploy_ref, repo_target, health_check,"
        "  dependencies, created_at, updated_at)"
        " VALUES ('svc1', 'forum', 'team', 'prod', 'deploy:1', 'app', 'GET /health',"
        "         '[]', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO incidents"
        " (id, service_id, environment, fingerprint, state, title, ticket_id,"
        "  opened_at, updated_at)"
        " VALUES ('inc1', 'svc1', 'prod', 'upload', 'open', 'Upload fails', '', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO tickets"
        " (id, code, thread_id, title, summary, source, external_id, requester, status,"
        "  origin_trigger_id, service_id, reproduction, acceptance, created_at, updated_at)"
        " VALUES ('tk1', 'SK-0001', 'th1', 'Fix upload', ?, 'community', 'event-1', 'user:1',"
        "         'review', 'trg-old', 'svc1', 'open the upload page', ?, ?, ?)",
        (
            "Upload crashes",
            json.dumps(["upload succeeds"]),
            now,
            now,
        ),
    )
    conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, thread_id, actor, text, state, ticket_id, created_at,"
        "  updated_at)"
        " VALUES ('trg-old', 'community', 'event-1', 'th1', 'user:1', 'Upload crashes',"
        "         'accepted', 'tk1', ?, ?)",
        (now - 100, now - 100),
    )
    conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, thread_id, actor, text, state, ticket_id, created_at,"
        "  updated_at)"
        " VALUES ('trg-new', 'community', 'event-2', 'th1', 'user:2', 'still broken',"
        "         'routed', 'tk1', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO thread_links"
        " (id, thread_id, source, repo, kind, number, url, audience, created_at, updated_at)"
        " VALUES ('ln1', 'th1', 'github', 'acme/app', 'issue', 7,"
        "         'https://github.com/acme/app/issues/7', 'public', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO authorization_decisions"
        " (id, work_kind, work_id, kind, decision, actor, actor_kind, candidate_id,"
        "  dispatch_id, head_sha, reason, version, created_at)"
        " VALUES ('dec-1', 'ticket', 'tk1', 'review', 'reject', 'maintainer', 'human',"
        "         'cand-1', 'd-1', 'abc1234', 'needs a test', 1, ?)",
        (now - 10,),
    )
    conn.execute(
        "INSERT INTO authorization_decisions"
        " (id, work_kind, work_id, kind, decision, actor, actor_kind, candidate_id,"
        "  dispatch_id, head_sha, reason, version, created_at)"
        " VALUES ('dec-2', 'ticket', 'tk1', 'review', 'approve', 'maintainer', 'human',"
        "         'cand-1', 'd-1', 'abc1234', 'looks right', 2, ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, head_sha, pushed,"
        "  pr_url, pr_base, created_at, updated_at)"
        " VALUES ('d-1', 'tk1', 'n1', 'w-1', 'app', 'done', 'abc1234', 1,"
        "         'https://github.com/acme/app/pull/9', 'main', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO candidates"
        " (id, ticket_id, dispatch_id, worker_id, repo_target, head_sha, branch, state,"
        "  created_at, updated_at)"
        " VALUES ('cand-1', 'tk1', 'd-1', 'w-1', 'app', 'abc1234', 'fix/upload', 'ready',"
        "         ?, ?)",
        (now, now),
    )
    conn.execute("UPDATE tickets SET current_candidate_id = 'cand-1' WHERE id = 'tk1'")
    conn.execute(
        "INSERT INTO verifications"
        " (id, ticket_id, dispatch_id, head_sha, state, command, exit_code, log_tail, created_at)"
        " VALUES ('v-1', 'tk1', 'd-1', 'abc1234', 'passed', 'pytest', 0, 'ok', ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO routing_decisions"
        " (id, ticket_id, action, state, reason, actor, created_at)"
        " VALUES ('rd-1', 'tk1', 'dispatch', 'done', 'one target online', 'router', ?)",
        (now,),
    )
    return {"ticket_id": "tk1"}


def test_bundle_lists_sourced_slices_in_priority_order(conn):
    ids = _seed_full(conn)
    bundle = context.build_ticket_context(conn, ids["ticket_id"])

    assert bundle["bundle_version"] == context.BUNDLE_VERSION
    assert bundle["audience"] == "internal"
    assert bundle["ticket"]["code"] == "SK-0001"
    assert bundle["thread"]["thread_key"] == "issue:42"
    kinds = [item["kind"] for item in bundle["slices"]]
    assert kinds[0] == "brief"
    for kind in ("brief", "decision", "delivery", "service", "incident", "link", "routing"):
        assert kind in kinds
    assert kinds.index("decision") < kinds.index("delivery") < kinds.index("incident")
    assert kinds.index("incident") < kinds.index("link") < kinds.index("routing")
    assert kinds.index("routing") < kinds.index("discussion")

    for item in bundle["slices"]:
        assert item["audience"] == "internal"
        assert item["source"]
        assert item["id"]
        assert "version" in item
        assert isinstance(item["refs"], dict)
    decisions = [item for item in bundle["slices"] if item["kind"] == "decision"]
    assert [item["id"] for item in decisions] == ["dec-2", "dec-1"]
    brief = bundle["slices"][0]
    assert "Acceptance: upload succeeds" in brief["text"]
    delivery = next(item for item in bundle["slices"] if item["kind"] == "delivery")
    assert "candidate cand-1" in delivery["text"]
    assert "node verification=passed" in delivery["text"]
    discussion = [item for item in bundle["slices"] if item["kind"] == "discussion"]
    assert [item["id"] for item in discussion] == ["trg-old", "trg-new"]
    assert bundle["counts"]["available"] == len(bundle["slices"])
    assert bundle["truncated"] is False
    assert "Context bundle v1 for SK-0001" in context.render_text(bundle)


def test_bundle_redacts_secret_shaped_text(conn):
    ids = _seed_full(conn)
    token = "skein_ct_" + "a" * 40
    conn.execute(
        "UPDATE tickets SET summary = ? WHERE id = 'tk1'",
        (f"leaked {token} accidentally",),
    )
    conn.execute(
        "UPDATE triggers SET text = ? WHERE id = 'trg-new'",
        ("token is sk-" + "b" * 30,),
    )
    bundle = context.build_ticket_context(conn, ids["ticket_id"])
    dumped = json.dumps(bundle, ensure_ascii=False)
    assert token not in dumped
    assert "sk-" + "b" * 30 not in dumped
    assert "[redacted]" in dumped


def test_redact_handles_known_credential_shapes():
    text = "ghp_" + "x" * 30 + " AKIA" + "A" * 16 + " Bearer " + "y" * 30
    cleaned = context.redact(text)
    assert "ghp_" not in cleaned
    assert "AKIA" not in cleaned
    assert "y" * 30 not in cleaned
    assert cleaned.count("[redacted]") == 3


def test_bundle_budget_truncates_and_reports_counts(conn):
    ids = _seed_full(conn)
    by_items = context.build_ticket_context(conn, ids["ticket_id"], max_items=1)
    assert len(by_items["slices"]) == 1
    assert by_items["slices"][0]["kind"] == "brief"
    assert by_items["truncated"] is True
    assert by_items["counts"]["included"] == 1
    assert by_items["counts"]["available"] > 1

    by_chars = context.build_ticket_context(conn, ids["ticket_id"], max_chars=60)
    assert sum(len(item["text"]) for item in by_chars["slices"]) <= 60
    assert by_chars["truncated"] is True
    assert by_chars["budget"] == {"max_items": context.DEFAULT_MAX_ITEMS, "max_chars": 60}


def test_unknown_ticket_has_no_bundle(conn):
    assert context.build_ticket_context(conn, "missing") is None


def test_bundle_includes_the_repo_baseline(conn):
    _seed_full(conn)
    conn.execute(
        "INSERT INTO repo_baselines (repo_target, node_id, base_commit, verify_state,"
        " verify_duration_ms, full_state, full_command, full_duration_ms, probed_at,"
        " created_at, updated_at)"
        " VALUES ('app', 'n1', 'abc1234', 'passed', 1200, 'timeout', 'pytest -q',"
        " 300000, 1, 1, 1)"
    )
    bundle = context.build_ticket_context(conn, "tk1")
    repo = next(item for item in bundle["slices"] if item["kind"] == "repo")
    assert repo["source"] == "repo_baselines"
    assert "verify=passed" in repo["text"]
    assert "full=timeout" in repo["text"]
    assert "full_command=pytest -q" in repo["text"]


def test_context_route_returns_the_bundle_and_requires_read(tmp_path):
    rig = make_app(tmp_path)
    ids = seed(rig.conn)
    path = f"/internal/tickets/{ids['ticket_id']}/context"
    assert rig.client.get(path).status_code == 401
    response = rig.client.get(path, headers=machine())
    assert response.status_code == 200
    bundle = response.json()
    assert bundle["ticket"]["id"] == ids["ticket_id"]
    assert bundle["slices"][0]["kind"] == "brief"
    capped = rig.client.get(f"{path}?max_items=1", headers=machine()).json()
    assert len(capped["slices"]) == 1
    assert rig.client.get("/internal/tickets/missing/context", headers=machine()).status_code == 404


def test_discussion_includes_a_followups_outcome_and_note(conn):
    _seed_full(conn)
    now = time.time()
    conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, thread_id, actor, text, state, ticket_id, outcome,"
        "  outcome_note, created_at, updated_at)"
        " VALUES ('trg-follow', 'console', 'follow-1', 'th1', 'reviewer',"
        " 'No change needed', 'done', 'tk1', 'unchanged',"
        " 'Already covered by the existing rule.', ?, ?)",
        (now, now),
    )
    bundle = context.build_ticket_context(conn, "tk1")
    piece = next(
        item
        for item in bundle["slices"]
        if item["kind"] == "discussion" and item["refs"]["trigger_id"] == "trg-follow"
    )
    assert "[console/done/unchanged]" in piece["text"]
    assert "Already covered by the existing rule." in piece["text"]
    assert piece["refs"]["outcome"] == "unchanged"


def test_search_directory_matches_words_status_and_escapes_wildcards(conn):
    _seed_full(conn)
    hits = context.search_directory(conn, "upload")
    assert [hit["code"] for hit in hits] == ["SK-0001"]
    assert hits[0]["thread_key"] == "issue:42"
    assert hits[0]["trigger_count"] == 2
    assert context.search_directory(conn, "upload", status="staged") == []
    assert context.search_directory(conn, "%") == []
    assert [hit["code"] for hit in context.search_directory(conn, "still broken")] == [
        "SK-0001"
    ]


def test_search_directory_redacts_secret_shaped_text(conn):
    now = time.time()
    conn.execute(
        "INSERT INTO threads (id, source, thread_key, created_at, updated_at)"
        " VALUES ('th2', 'community', 'issue:99', ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO tickets"
        " (id, code, thread_id, title, summary, source, external_id, status,"
        "  created_at, updated_at)"
        " VALUES ('tk2', 'SK-0002', 'th2', 'Leaked key', ?, 'community', 'event-99',"
        "         'staged', ?, ?)",
        ("token ghp_abcdefghijklmnopqrstuvwxyz0123456789", now, now),
    )
    hits = context.search_directory(conn, "leaked")
    assert hits[0]["summary_excerpt"].startswith("token ")
    assert "ghp_abcdefghijklmnopqrstuvwxyz0123456789" not in hits[0]["summary_excerpt"]


def test_bundle_inlines_scoped_memories(conn):
    from skein import memory

    ids = _seed_full(conn)
    memory.remember(conn, "Global note about uploads", tags=["upload"])
    memory.remember(conn, "Ticket note", scope="ticket", scope_id=ids["ticket_id"])
    bundle = context.build_ticket_context(conn, ids["ticket_id"])
    memories = [item for item in bundle["slices"] if item["kind"] == "memory"]
    assert len(memories) == 2
    assert all(item["source"] == "memories" for item in memories)
    assert any("Global note about uploads" in item["text"] for item in memories)
    assert any("Ticket note" in item["text"] for item in memories)
    assert bundle["slices"][0]["kind"] == "brief"


def test_worker_report_slice_redacts_secret_proposal(conn):
    ids = _seed_full(conn)
    token = "skein_ct_" + "b" * 40
    conn.execute(
        "INSERT INTO routing_decisions"
        " (id, scope, ticket_id, dispatch_id, source, actor, action, args, reason, state,"
        "  created_at)"
        " VALUES ('rep-1', 'worker', 'tk1', 'd-1', 'worker', 'w-1', 'worker_report', ?,"
        "         'scope conflict', 'pending_human', ?)",
        (
            json.dumps(
                {
                    "kind": "concern",
                    "severity": "warning",
                    "summary": "scope conflict",
                    "proposal": {"summary": "do not leak " + token},
                    "needs_decision": True,
                },
                ensure_ascii=False,
            ),
            10.0,
        ),
    )
    bundle = context.build_ticket_context(conn, ids["ticket_id"])
    reports = [item for item in bundle["slices"] if item["kind"] == "report"]
    assert len(reports) == 1
    assert token not in reports[0]["text"]
    assert "worker_report concern/warning" in reports[0]["text"]
