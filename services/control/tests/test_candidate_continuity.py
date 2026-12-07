"""A released worker's follow-up must resume from the last ready candidate."""

import asyncio

from helpers import NODE_ID, NODE_TOKEN, signed_in


def node_result(head: str) -> dict:
    return {
        "ok": True,
        "head_sha": head,
        "branch": "fix/label",
        "pushed": True,
        "verification": {
            "state": "passed",
            "head_sha": head,
            "command": "check",
            "exit_code": 0,
        },
    }


class FakeNotifier:
    def __init__(self):
        self.candidates = []
        self.replies = []

    def ticket_status(self, ticket_id, status):
        return status

    def ticket_candidate(self, ticket_id, candidate_id, head_sha, previous_head_sha):
        self.candidates.append((ticket_id, candidate_id, head_sha, previous_head_sha))
        return candidate_id

    def queue_ticket_reply(self, ticket_id, event, **fields):
        self.replies.append((ticket_id, event, fields))
        return "reply-id"


def test_released_worker_resumes_from_the_current_candidate(rigs):
    notifier = FakeNotifier()
    rig = rigs(notifier=notifier)
    reviewer = signed_in("reviewer", "admin")
    first_head, second_head = "a" * 40, "b" * 40
    trigger = {"source": "community", "thread_key": "label", "mentioned": True}

    with rig.client as client, client.websocket_connect("/api/agent/channel") as node:
        node.send_json(
            {
                "t": "node.register",
                "node_id": NODE_ID,
                "token": NODE_TOKEN,
                "repo_targets": ["app"],
                "capabilities": ["steer"],
            }
        )
        assert node.receive_json()["t"] == "node.registered"
        created = client.post(
            "/internal/triggers",
            headers=reviewer,
            json={**trigger, "external_id": "first", "text": "Update the button label"},
        )
        assert created.status_code == 200
        ticket_id = created.json()["ticket_id"]
        url = f"/internal/tickets/{ticket_id}"
        assert client.post(f"{url}/dispatch?repo_target=app", headers=reviewer).json()["ok"]
        worker = node.receive_json()
        assert worker["t"] == "worker.create"
        first_ids = {"worker_id": worker["worker_id"], "dispatch_id": worker["dispatch_id"]}
        node.send_json({"t": "worker.created", **first_ids, "session_id": "same-session"})
        dispatch = node.receive_json()
        assert dispatch["t"] == "dispatch"
        node.send_json({"t": "result", **first_ids, "result": node_result(first_head)})
        assert node.receive_json()["t"] == "result.ack"

        first = client.get(url, headers=reviewer).json()
        first_candidate = first["review"]["candidate"]
        assert first["ticket"]["status"] == "review"
        assert first_candidate["candidate_id"]
        assert first_candidate["head_sha"] == first_head

        # The worker is gone; the ticket and its current candidate are not.
        hub = client.app.state.hub
        asyncio.run(hub.release_worker(first_ids["worker_id"], "test"))
        release_frame = node.receive_json()
        assert release_frame["t"] == "worker.release"

        followup = client.post(
            "/internal/triggers",
            headers=reviewer,
            json={**trigger, "external_id": "second", "text": "Use the shorter label"},
        )
        assert followup.status_code == 200
        assert followup.json()["state"] == "routed"
        assert followup.json()["reason"] == "resume_dispatched"

        resumed = node.receive_json()
        assert resumed["t"] == "worker.create"
        assert resumed["resume"]["head_sha"] == first_head
        second_ids = {
            "worker_id": resumed["worker_id"],
            "dispatch_id": resumed["dispatch_id"],
        }
        node.send_json({"t": "worker.created", **second_ids, "session_id": "same-session"})
        dispatch = node.receive_json()
        assert dispatch["t"] == "dispatch"
        assert dispatch["ticket"]["resume"]["head_sha"] == first_head

        revising = client.get(url, headers=reviewer).json()
        assert revising["ticket"]["status"] == "revising"
        assert revising["review"]["pending_followup"] is True
        blocked = client.post(
            f"{url}/review",
            headers=reviewer,
            json={
                "decision": "approve",
                "candidate_id": first_candidate["candidate_id"],
                "dispatch_id": first_candidate["dispatch_id"],
                "head_sha": first_candidate["head_sha"],
            },
        )
        assert blocked.status_code == 409
        assert blocked.json()["detail"] == "followup_pending"

        node.send_json({"t": "result", **second_ids, "result": node_result(second_head)})
        assert node.receive_json()["t"] == "result.ack"

        latest = client.get(url, headers=reviewer).json()
        second_candidate = latest["review"]["candidate"]
        assert latest["ticket"]["status"] == "review"
        assert latest["receipt"]["head_sha"] == second_head
        assert second_candidate["candidate_id"] != first_candidate["candidate_id"]
        assert second_candidate["head_sha"] == second_head
        assert notifier.candidates == [
            (ticket_id, second_candidate["candidate_id"], second_head, first_head)
        ]
        states = {
            row["state"]
            for row in rig.conn.execute(
                "SELECT state FROM candidates WHERE ticket_id = ?", (ticket_id,)
            )
        }
        assert states == {"ready", "superseded"}

        stale = client.post(
            f"{url}/review",
            headers=reviewer,
            json={
                "decision": "approve",
                "candidate_id": first_candidate["candidate_id"],
                "dispatch_id": first_candidate["dispatch_id"],
                "head_sha": first_candidate["head_sha"],
            },
        )
        assert stale.status_code == 409
        assert stale.json()["detail"] == "review_changed"

        accepted = client.post(
            f"{url}/review",
            headers=reviewer,
            json={
                "decision": "approve",
                "candidate_id": second_candidate["candidate_id"],
                "dispatch_id": second_candidate["dispatch_id"],
                "head_sha": second_candidate["head_sha"],
            },
        )
        assert accepted.status_code == 200
        assert accepted.json()["status"] == "done"

        trigger_row = rig.conn.execute(
            "SELECT state, reason, worker_id FROM triggers WHERE external_id = 'second'"
        ).fetchone()
        assert (trigger_row["state"], trigger_row["reason"]) == ("routed", "resume_dispatched")
        assert trigger_row["worker_id"] == second_ids["worker_id"]
        assert rig.conn.execute(
            "SELECT COUNT(*) FROM tickets WHERE thread_id = (SELECT thread_id FROM tickets WHERE id = ?)",
            (ticket_id,),
        ).fetchone()[0] == 1
