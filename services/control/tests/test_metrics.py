"""Read-only pilot snapshot and the gated GET /internal/metrics/pilot route."""

from __future__ import annotations

from fastapi.testclient import TestClient
from helpers import signed_in

from skein import db
from skein.config import Config
from skein.metrics import pilot_snapshot

MEMBER = signed_in("u2", "member")


def _open(tmp_path, name: str = "metrics.db"):
    connection = db.connect(tmp_path / name)
    db.migrate(connection)
    return connection


def _thread(conn, thread_id: str) -> None:
    conn.execute(
        "INSERT INTO threads (id, source, thread_key, created_at, updated_at)"
        " VALUES (?, 'test', ?, 1, 1)",
        (thread_id, thread_id),
    )


def _trigger(conn, trigger_id: str, source: str, thread_id: str) -> None:
    conn.execute(
        "INSERT INTO triggers (id, source, external_id, thread_id, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, 1, 1)",
        (trigger_id, source, trigger_id, thread_id),
    )


def _ticket(conn, ticket_id: str, thread_id: str, status: str) -> None:
    conn.execute(
        "INSERT INTO tickets (id, code, thread_id, title, source, external_id, status,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, 'manual', ?, ?, 1, 1)",
        (ticket_id, ticket_id, thread_id, ticket_id, ticket_id, status),
    )


def _service(conn, service_id: str) -> None:
    conn.execute(
        "INSERT INTO services (id, name, created_at, updated_at) VALUES (?, ?, 1, 1)",
        (service_id, service_id),
    )


def _incident(
    conn,
    incident_id: str,
    service_id: str,
    environment: str,
    fingerprint: str,
    state: str,
    opened_at: float,
    recovered_at: float | None,
) -> None:
    conn.execute(
        "INSERT INTO incidents (id, service_id, environment, fingerprint, state,"
        " opened_at, updated_at, recovered_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            incident_id,
            service_id,
            environment,
            fingerprint,
            state,
            opened_at,
            opened_at,
            recovered_at,
        ),
    )


def _action(conn, action_id: str, incident_id: str, state: str) -> None:
    conn.execute(
        "INSERT INTO recovery_actions (id, incident_id, runbook_id, runbook_version,"
        " action_kind, target, mode, state, idempotency_key, created_at, updated_at)"
        " VALUES (?, ?, 'rb', 1, 'restart', ?, 'observe', ?, ?, 1, 1)",
        (action_id, incident_id, action_id, state, action_id),
    )


def _seed(conn) -> None:
    """Hand-counted rows. Expected figures are asserted in the seeded test.

    Feedback denominator is 9 and the numerator is 5 (ratio 0.5556):
    t1 review, t2 staged plus an audit review, t3 staged plus a done dispatch,
    t4 revising, t5 done. t6, t8, t9 and t11 are feedback tickets with no
    progress. t7 and t10 progressed, but their triggers are github, so they
    stay out of both counts. t1 has two forum triggers and still counts once.
    t8 sits on th-01, which already has forum and console triggers.

    Channel switches are th-01..th-07 (7). Examples keep the first five ids.
    Impact durations are 100, 500, 200 and 600. Sorted, the even median is
    (200 + 500) / 2 = 350 and the max is 600. inc-p1 has two actions so it
    still contributes one duration. inc-x1 has no action, inc-x2 is not
    recovered, inc-x3 has a null recovered_at.
    Reopened groups are (svc-1, prod, fp-a), (svc-1, prod, fp-c) and
    (svc-2, prod, fp-a). Empty fingerprints and a lone staging fp-a do not.
    """
    switches = {
        "th-01": ("forum", "console"),
        "th-02": ("community", "github"),
        "th-03": ("forum", "community", "console"),
        "th-04": ("email", "manual"),
        "th-05": ("forum", "webhook"),
        "th-06": ("console", "github"),
        "th-07": ("email", "forum"),
    }
    for thread_id, sources in switches.items():
        _thread(conn, thread_id)
        for source in sources:
            _trigger(conn, f"{thread_id}-{source}", source, thread_id)

    tickets = (
        ("t1", "tk-01", "review", ("forum", "forum")),
        ("t2", "tk-02", "staged", ("community",)),
        ("t3", "tk-03", "staged", ("console",)),
        ("t4", "tk-04", "revising", ("forum",)),
        ("t5", "tk-05", "done", ("community",)),
        ("t6", "tk-06", "staged", ("forum",)),
        ("t7", "tk-07", "review", ("github",)),
        ("t9", "tk-09", "staged", ("forum",)),
        ("t10", "tk-10", "staged", ("github",)),
        ("t11", "tk-11", "staged", ("forum",)),
    )
    for ticket_id, thread_id, status, sources in tickets:
        _thread(conn, thread_id)
        for index, source in enumerate(sources):
            _trigger(conn, f"{ticket_id}-{source}-{index}", source, thread_id)
        _ticket(conn, ticket_id, thread_id, status)
    _ticket(conn, "t8", "th-01", "staged")

    conn.execute(
        "INSERT INTO audit (actor, action, ticket_id, created_at) VALUES"
        " ('op', 'review', 't1', 1), ('op', 'review', 't2', 1),"
        " ('op', 'comment', 't6', 1), ('op', 'review', 't7', 1)"
    )
    for dispatch_id, ticket_id, state in (
        ("d1", "t1", "done"),
        ("d3", "t3", "done"),
        ("d9", "t9", "pending"),
        ("d10", "t10", "done"),
    ):
        conn.execute(
            "INSERT INTO dispatches (id, ticket_id, node_id, worker_id, repo_target,"
            " state, created_at, updated_at) VALUES (?, ?, 'n', 'w', 'app', ?, 1, 1)",
            (dispatch_id, ticket_id, state),
        )

    _service(conn, "svc-1")
    _service(conn, "svc-2")
    impact = (
        ("inc-p1", "svc-1", "prod", "fp-p1", 1000, 1100),
        ("inc-p2", "svc-1", "prod", "fp-p2", 2000, 2500),
        ("inc-p3", "svc-1", "staging", "fp-p3", 3000, 3200),
        ("inc-p4", "svc-1", "prod", "fp-p4", 4000, 4600),
    )
    for incident_id, service_id, environment, fingerprint, opened, recovered in impact:
        _incident(
            conn, incident_id, service_id, environment, fingerprint,
            "recovered", opened, recovered,
        )
        _action(conn, f"act-{incident_id}", incident_id, "authorized")
    _action(conn, "act-p1-extra", "inc-p1", "authorized")

    _incident(conn, "inc-x1", "svc-1", "prod", "fp-x1", "recovered", 9000, 9900)
    _incident(conn, "inc-x2", "svc-1", "prod", "fp-x2", "open", 4000, 5000)
    _action(conn, "act-x2", "inc-x2", "authorized")
    _incident(conn, "inc-x3", "svc-1", "prod", "fp-x3", "recovered", 7000, None)
    _action(conn, "act-x3", "inc-x3", "authorized")

    _incident(conn, "inc-a1", "svc-1", "prod", "fp-a", "open", 1, None)
    _incident(conn, "inc-a2", "svc-1", "prod", "fp-a", "closed", 2, None)
    _action(conn, "act-esc-a", "inc-a1", "escalated")
    for incident_id, state in (("inc-c1", "open"), ("inc-c2", "closed"), ("inc-c3", "recovered")):
        _incident(conn, incident_id, "svc-1", "prod", "fp-c", state, 1, None)
    _action(conn, "act-esc-c", "inc-c1", "escalated")
    _incident(conn, "inc-d1", "svc-2", "prod", "fp-a", "open", 1, None)
    _incident(conn, "inc-d2", "svc-2", "prod", "fp-a", "recovered", 1, None)
    _incident(conn, "inc-e1", "svc-1", "staging", "fp-a", "open", 1, None)
    _incident(conn, "inc-z1", "svc-1", "prod", "", "open", 1, None)
    _incident(conn, "inc-z2", "svc-1", "prod", "", "open", 1, None)

    for event_id, kind in (
        ("ev-1", "ambiguous"),
        ("ev-2", "ambiguous"),
        ("ev-3", "ambiguous"),
        ("ev-4", "note"),
        ("ev-5", "signal"),
    ):
        conn.execute(
            "INSERT INTO incident_events (id, incident_id, kind, created_at)"
            " VALUES (?, 'inc-a1', ?, 1)",
            (event_id, kind),
        )

    for pr_id, number in (("pr-1", 1), ("pr-2", 2)):
        conn.execute(
            "INSERT INTO external_prs (id, repo_slug, number, created_at, updated_at)"
            " VALUES (?, 'org/app', ?, 1, 1)",
            (pr_id, number),
        )
    reviews = (("rv-1", "pr-1", "aaa"), ("rv-2", "pr-1", "bbb"), ("rv-3", "pr-2", "ccc"))
    for review_id, pr_id, head in reviews:
        conn.execute(
            "INSERT INTO pr_reviews (id, external_pr_id, head_sha, verdict, actor, created_at)"
            " VALUES (?, ?, ?, 'approve', 'op', 1)",
            (review_id, pr_id, head),
        )


def test_empty_snapshot_is_all_zero_and_read_only(tmp_path):
    conn = _open(tmp_path)
    before = conn.total_changes
    snap = pilot_snapshot(conn)
    assert conn.total_changes == before
    assert snap["samples"] == {
        "tickets": 0,
        "triggers": 0,
        "incidents": 0,
        "recovery_actions": 0,
        "external_prs": 0,
        "pr_reviews": 0,
    }
    assert snap["feedback_to_progress"] == {
        "numerator": 0,
        "denominator": 0,
        "ratio": None,
        "small_sample": True,
    }
    assert snap["channel_switches"] == {
        "threads_with_multiple_sources": 0,
        "examples": [],
    }
    assert snap["ambiguous_merges"] == 0
    assert snap["recovery_escalations"] == 0
    assert snap["reopened_incidents"] == 0
    assert snap["impact_to_probe"] == {
        "n": 0,
        "median_s": None,
        "max_s": None,
        "small_sample": True,
    }
    assert snap["small_sample_threshold"] == 20
    conn.close()


def test_seeded_snapshot_matches_the_hand_count(tmp_path):
    conn = _open(tmp_path)
    _seed(conn)
    before = conn.total_changes
    snap = pilot_snapshot(conn)
    again = pilot_snapshot(conn)
    assert conn.total_changes == before
    assert snap == again
    assert snap["samples"] == {
        "tickets": 11,
        "triggers": 26,
        "incidents": 17,
        "recovery_actions": 9,
        "external_prs": 2,
        "pr_reviews": 3,
    }
    assert snap["feedback_to_progress"] == {
        "numerator": 5,
        "denominator": 9,
        "ratio": 0.5556,
        "small_sample": True,
    }
    assert snap["channel_switches"]["threads_with_multiple_sources"] == 7
    assert snap["channel_switches"]["examples"] == [
        {"thread_id": "th-01", "sources": ["console", "forum"]},
        {"thread_id": "th-02", "sources": ["community", "github"]},
        {"thread_id": "th-03", "sources": ["community", "console", "forum"]},
        {"thread_id": "th-04", "sources": ["email", "manual"]},
        {"thread_id": "th-05", "sources": ["forum", "webhook"]},
    ]
    assert "th-06" not in {row["thread_id"] for row in snap["channel_switches"]["examples"]}
    assert snap["ambiguous_merges"] == 3
    assert snap["recovery_escalations"] == 2
    assert snap["reopened_incidents"] == 3
    assert snap["impact_to_probe"] == {
        "n": 4,
        "median_s": 350,
        "max_s": 600,
        "small_sample": True,
    }
    conn.close()


def test_impact_sample_at_the_threshold_is_not_marked_small(tmp_path):
    conn = _open(tmp_path, "threshold.db")
    _service(conn, "svc")
    for index in range(20):
        incident_id = f"inc-{index:02d}"
        _incident(conn, incident_id, "svc", "prod", f"fp-{index}", "recovered", 0, index + 1)
        _action(conn, f"act-{index:02d}", incident_id, "authorized")
    snap = pilot_snapshot(conn)
    impact = snap["impact_to_probe"]
    assert impact["n"] == 20
    assert impact["median_s"] == 10.5
    assert impact["max_s"] == 20
    assert "small_sample" not in impact
    assert impact["n"] >= snap["small_sample_threshold"]
    conn.close()


def test_pilot_metrics_defaults_off():
    assert Config.from_env({}).pilot_metrics_enabled is False
    assert Config.from_env({"SKEIN_PILOT_METRICS": "0"}).pilot_metrics_enabled is False
    assert Config.from_env({"SKEIN_PILOT_METRICS": "1"}).pilot_metrics_enabled is True
    assert Config.from_env({"SKEIN_PILOT_METRICS": "yes"}).pilot_metrics_enabled is True


def test_pilot_route_is_404_while_off(rigs):
    rig = rigs()
    response = rig.client.get("/internal/metrics/pilot", headers=MEMBER)
    assert response.status_code == 404


def test_pilot_route_requires_read_when_on(rigs):
    rig = rigs(pilot_metrics_enabled=True)
    anonymous = rig.client.get("/internal/metrics/pilot")
    assert anonymous.status_code == 401
    allowed = rig.client.get("/internal/metrics/pilot", headers=MEMBER)
    assert allowed.status_code == 200
    assert allowed.json() == pilot_snapshot(rig.conn)


def test_build_registers_pilot_metrics_from_the_config_flag(tmp_path):
    from skein.__main__ import build

    def assembled(name: str, flag: str):
        cfg = Config.from_env(
            {
                "SKEIN_DB": str(tmp_path / f"{name}.db"),
                "SKEIN_BLOB_ROOT": str(tmp_path / name),
                "SKEIN_AUTH_PROVIDER": "headers",
                "SKEIN_TOKEN": "t",
                "SKEIN_PILOT_METRICS": flag,
            }
        )
        return build(cfg)

    off_app, _, off_conn = assembled("off", "0")
    try:
        client = TestClient(off_app)
        assert client.get("/internal/metrics/pilot", headers=MEMBER).status_code == 404
        client.close()
    finally:
        off_conn.close()

    on_app, on_cfg, on_conn = assembled("on", "1")
    try:
        assert on_cfg.pilot_metrics_enabled is True
        client = TestClient(on_app)
        assert client.get("/internal/metrics/pilot").status_code == 401
        allowed = client.get("/internal/metrics/pilot", headers=MEMBER)
        assert allowed.status_code == 200
        assert allowed.json()["small_sample_threshold"] == 20
        client.close()
    finally:
        on_conn.close()
