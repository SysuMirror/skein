"""Exercise the retained worker and human review together, through HTTP and the node channel."""

import pytest
from helpers import NODE_ID, NODE_TOKEN, signed_in


def node_result(head: str, verification: str) -> dict:
    return {
        "ok": True,
        "head_sha": head,
        "branch": "fix/label",
        "pushed": True,
        "verification": {
            "state": verification,
            "head_sha": head,
            "command": "check",
            "exit_code": 0 if verification == "passed" else 1,
        },
    }


@pytest.mark.parametrize(
    ("second_check", "decision", "expected_status"),
    [("passed", "approve", "done"), ("failed", "reject", "rejected")],
)
def test_retained_delivery_reaches_human_review(rigs, second_check, decision, expected_status):
    rig = rigs()
    reviewer = signed_in("reviewer", "admin")
    first_head, second_head = "a" * 40, "b" * 40
    trigger = {"source": "community", "thread_key": "label", "mentioned": True}

    with rig.client as client, client.websocket_connect("/api/agent/channel") as node:
        node.send_json({
            "t": "node.register", "node_id": NODE_ID, "token": NODE_TOKEN,
            "repo_targets": ["app"], "capabilities": ["steer"],
        })
        assert node.receive_json()["t"] == "node.registered"
        created = client.post(
            "/internal/triggers", headers=reviewer,
            json={**trigger, "external_id": "first", "text": "Update the button label"},
        )
        assert created.status_code == 200
        url = f"/internal/tickets/{created.json()['ticket_id']}"
        assert client.post(f"{url}/dispatch?repo_target=app", headers=reviewer).json()["ok"]
        worker = node.receive_json()
        assert worker["t"] == "worker.create"
        ids = {"worker_id": worker["worker_id"], "dispatch_id": worker["dispatch_id"]}
        node.send_json({"t": "worker.created", **ids, "session_id": "same-session"})
        assert node.receive_json()["t"] == "dispatch"
        node.send_json({"t": "result", **ids, "result": node_result(first_head, "passed")})
        assert node.receive_json()["t"] == "result.ack"
        first = client.get(url, headers=reviewer).json()
        assert first["ticket"]["status"] == "review"
        assert first["receipt"]["head_sha"] == first_head

        followup = client.post(
            "/internal/triggers", headers=reviewer,
            json={**trigger, "external_id": "second", "text": "Use the shorter label"},
        ).json()
        assert followup["direct"]
        steer = node.receive_json()
        assert (steer["t"], steer["worker_id"]) == ("worker.steer", ids["worker_id"])
        ack_fields = {**ids, "trigger_id": followup["trigger_id"]}
        node.send_json({"t": "steer_accepted", **ack_fields})
        applied = {
            "t": "steer_applied", **ack_fields, "result": node_result(second_head, second_check),
        }
        # A result may arrive twice when its first ACK did not reach the node.
        for _ in range(2):
            node.send_json(applied)
            assert node.receive_json()["t"] == "steer.ack"

        latest = client.get(url, headers=reviewer).json()
        assert latest["receipt"]["head_sha"] == second_head
        assert latest["receipt"]["state"] == second_check
        assert sorted(v["head_sha"] for v in latest["verifications"]) == [first_head, second_head]
        review = latest["review"]
        assert review["require_verification"] is True
        assert review["pending_followup"] is False
        assert review["candidate"]["dispatch_id"] == ids["dispatch_id"]
        assert review["candidate"]["head_sha"] == second_head
        candidate = {
            "dispatch_id": review["candidate"]["dispatch_id"],
            "head_sha": review["candidate"]["head_sha"],
        }
        if second_check == "failed":
            blocked = client.post(
                f"{url}/review", headers=reviewer, json={"decision": "approve", **candidate}
            )
            assert blocked.status_code == 409
        reviewed = client.post(
            f"{url}/review", headers=reviewer, json={"decision": decision, **candidate}
        )
        assert reviewed.status_code == 200
        assert reviewed.json()["status"] == expected_status
        assert node.receive_json()["t"] == "worker.release"


def test_request_changes_without_a_retained_worker_resumes_from_the_candidate(rigs):
    rig = rigs(retain_workers=False)
    reviewer = signed_in("reviewer", "admin")
    first_head = "a" * 40
    trigger = {"source": "community", "thread_key": "label", "mentioned": True}
    with rig.client as client, client.websocket_connect("/api/agent/channel") as node:
        node.send_json({
            "t": "node.register", "node_id": NODE_ID, "token": NODE_TOKEN,
            "repo_targets": ["app"], "capabilities": ["steer"],
        })
        assert node.receive_json()["t"] == "node.registered"
        created = client.post(
            "/internal/triggers",
            headers=reviewer,
            json={**trigger, "external_id": "first", "text": "Update the button label"},
        )
        assert created.status_code == 200
        url = f"/internal/tickets/{created.json()['ticket_id']}"
        assert client.post(f"{url}/dispatch?repo_target=app", headers=reviewer).json()["ok"]
        worker = node.receive_json()
        assert worker["t"] == "worker.create"
        ids = {"worker_id": worker["worker_id"], "dispatch_id": worker["dispatch_id"]}
        node.send_json({"t": "worker.created", **ids, "session_id": "same-session"})
        assert node.receive_json()["t"] == "dispatch"
        node.send_json({"t": "result", **ids, "result": node_result(first_head, "passed")})
        assert node.receive_json()["t"] == "result.ack"
        assert node.receive_json()["t"] == "worker.release"

        detail = client.get(url, headers=reviewer).json()
        candidate = detail["review"]["candidate"]
        asked = client.post(
            f"{url}/review",
            headers=reviewer,
            json={
                "decision": "request_changes",
                "comment": "Use the shared label component",
                "dispatch_id": candidate["dispatch_id"],
                "head_sha": candidate["head_sha"],
                "candidate_id": candidate["candidate_id"],
            },
        )
        assert asked.status_code == 200, asked.text
        assert asked.json()["status"] == "revising"
        assert asked.json()["followup"]["reason"] == "resume_dispatched"
        resumed = node.receive_json()
        assert resumed["t"] == "worker.create"
        assert resumed["resume"]["head_sha"] == first_head
        assert resumed["worker_id"] != ids["worker_id"]


def test_request_changes_steers_the_retained_worker_and_returns_to_review(rigs):
    rig = rigs()
    reviewer = signed_in("reviewer", "admin")
    first_head, second_head = "a" * 40, "b" * 40
    trigger = {"source": "community", "thread_key": "label", "mentioned": True}
    with rig.client as client, client.websocket_connect("/api/agent/channel") as node:
        node.send_json({
            "t": "node.register", "node_id": NODE_ID, "token": NODE_TOKEN,
            "repo_targets": ["app"], "capabilities": ["steer"],
        })
        assert node.receive_json()["t"] == "node.registered"
        created = client.post(
            "/internal/triggers",
            headers=reviewer,
            json={**trigger, "external_id": "first", "text": "Update the button label"},
        )
        assert created.status_code == 200
        url = f"/internal/tickets/{created.json()['ticket_id']}"
        assert client.post(f"{url}/dispatch?repo_target=app", headers=reviewer).json()["ok"]
        worker = node.receive_json()
        assert worker["t"] == "worker.create"
        ids = {"worker_id": worker["worker_id"], "dispatch_id": worker["dispatch_id"]}
        node.send_json({"t": "worker.created", **ids, "session_id": "same-session"})
        assert node.receive_json()["t"] == "dispatch"
        node.send_json({"t": "result", **ids, "result": node_result(first_head, "passed")})
        assert node.receive_json()["t"] == "result.ack"

        detail = client.get(url, headers=reviewer).json()
        candidate = detail["review"]["candidate"]
        asked = client.post(
            f"{url}/review",
            headers=reviewer,
            json={
                "decision": "request_changes",
                "comment": "Use the shared label component",
                "dispatch_id": candidate["dispatch_id"],
                "head_sha": candidate["head_sha"],
                "candidate_id": candidate["candidate_id"],
            },
        )
        assert asked.status_code == 200, asked.text
        assert asked.json()["status"] == "revising"
        assert asked.json()["followup"]["direct"] is True
        steer = node.receive_json()
        assert (steer["t"], steer["worker_id"]) == ("worker.steer", ids["worker_id"])
        assert "shared label component" in steer["text"]
        ack_fields = {**ids, "trigger_id": asked.json()["followup"]["trigger_id"]}
        node.send_json({"t": "steer_accepted", **ack_fields})
        node.send_json({
            "t": "steer_applied", **ack_fields,
            "result": node_result(second_head, "passed"),
        })
        assert node.receive_json()["t"] == "steer.ack"

        latest = client.get(url, headers=reviewer).json()
        assert latest["ticket"]["status"] == "review"
        assert latest["receipt"]["head_sha"] == second_head
        next_candidate = latest["review"]["candidate"]
        approved = client.post(
            f"{url}/review",
            headers=reviewer,
            json={
                "decision": "approve",
                "dispatch_id": next_candidate["dispatch_id"],
                "head_sha": next_candidate["head_sha"],
                "candidate_id": next_candidate["candidate_id"],
            },
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "done"
