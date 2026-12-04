import pytest
from domain import seed

from skein import db, metrics
from skein.summary import summary


@pytest.fixture()
def conn(tmp_path):
    conn = db.connect(tmp_path / "m.db")
    db.migrate(conn)
    seed(conn)
    yield conn
    conn.close()


def test_metrics_are_counts_only(conn):
    conn.execute(
        "INSERT INTO control_verifications"
        " (id, ticket_id, dispatch_id, head_sha, node_state, state, mismatch, created_at)"
        " VALUES ('cv-1', (SELECT id FROM tickets LIMIT 1), 'd-1', 'abc1234', 'passed',"
        "         'failed', 1, 1)"
    )
    text = metrics.render(conn)
    assert 'skein_triggers{state="routed"} 1' in text
    assert 'skein_tickets{status="staged"} 1' in text
    assert 'skein_workers{state="idle"} 1' in text
    assert 'skein_verifications{state="passed"} 1' in text
    assert 'skein_control_verifications{state="failed"} 1' in text
    assert "skein_verification_mismatch_total 1" in text
    assert 'skein_nodes{status="online"} 1' in text
    assert "Fix the login button" not in text


def test_summary_has_the_new_sections(conn):
    body = summary(conn)
    assert body["triggers"]["total"] == 1
    assert body["tickets"]["by_status"]["staged"] == 1
    assert body["workers"]["by_state"]["idle"] == 1
    assert body["verifications"]["by_state"]["passed"] == 1
    assert "router" in body and "outbox" in body
