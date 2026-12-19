"""Small domain fixtures for the new core tests."""

from __future__ import annotations

import time

from skein import scheduler, store


def seed(conn, *, ticket_status: str = "staged") -> dict:
    thread_id = store.ensure_thread(conn, "community", "thread-1")
    ticket_id = store.create_ticket(
        conn,
        title="Fix the login button",
        thread_id=thread_id,
        source="community",
        external_id="event-1",
        summary="The button is off screen.",
        requester="user:1",
    )
    if ticket_status != "staged":
        conn.execute(
            "UPDATE tickets SET status = ?, updated_at = ? WHERE id = ?",
            (ticket_status, time.time(), ticket_id),
        )
    now = time.time()
    conn.execute(
        "INSERT INTO triggers"
        " (id, source, external_id, connector_id, thread_id, actor, text, state, ticket_id,"
        "  created_at, updated_at)"
        " VALUES ('trg-1', 'community', 'event-1', 'con-1', ?, 'user:1', 'The button is off screen.',"
        "         'routed', ?, ?, ?)",
        (thread_id, ticket_id, now, now),
    )
    conn.execute(
        "INSERT INTO workers"
        " (id, node_id, repo_target, ticket_id, thread_id, state, last_seen, created_at, updated_at)"
        " VALUES ('w-1', 'n1', 'app', ?, ?, 'idle', ?, ?, ?)",
        (ticket_id, thread_id, now, now, now),
    )
    conn.execute(
        "INSERT INTO dispatches"
        " (id, ticket_id, node_id, worker_id, repo_target, state, result, head_sha, pushed,"
        "  pr_url, created_at, updated_at)"
        " VALUES ('d-1', ?, 'n1', 'w-1', 'app', 'done', ?, 'abc1234', 1,"
        "         'https://github.com/acme/app/pull/1', ?, ?)",
        (
            ticket_id,
            '{"branch":"fix/sk-1","commits":"abc1234 fix","diffstat":"1 file changed"}',
            now,
            now,
        ),
    )
    conn.execute(
        "INSERT INTO verifications"
        " (id, ticket_id, dispatch_id, head_sha, state, command, exit_code, log_tail, created_at)"
        " VALUES ('v-1', ?, 'd-1', 'abc1234', 'passed', 'python -m pytest -q', 0, 'ok', ?)",
        (ticket_id, now),
    )
    candidate_id, _ = store.create_candidate(
        conn,
        ticket_id=ticket_id,
        dispatch_id="d-1",
        worker_id="w-1",
        repo_target="app",
        base_sha="",
        head_sha="abc1234",
        branch="fix/sk-1",
    )
    scheduler.upsert_node(
        conn,
        "n1",
        name="node-1",
        repo_targets=["app"],
        capabilities=["steer"],
        max_workers=2,
    )
    return {
        "thread_id": thread_id,
        "ticket_id": ticket_id,
        "trigger_id": "trg-1",
        "worker_id": "w-1",
        "dispatch_id": "d-1",
        "candidate_id": candidate_id,
    }
