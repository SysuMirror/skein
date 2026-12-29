import test from "node:test";
import assert from "node:assert/strict";
import { buildTrace } from "../src/trace.ts";
import { actionErrorLabel, decisionResultLabel } from "../src/labels.ts";

const detail = {
  work: { session_id: "project" },
  sessions: [{ id: "second", created_at: 4 }, { id: "first", created_at: 2 }],
  reports: [],
  decisions: [],
};

test("API and activity log give the same next step for rejected actions", () => {
  for (const [code, expected] of [
    ["work_thread_mismatch", /来源对话/],
    ["target_project_mismatch", /目标仓库/],
    ["plan_choice_required", /审批卡/],
    ["plan_out_of_scope", /范围外/],
  ]) {
    const text = actionErrorLabel(code);
    assert.match(text, expected);
    assert.equal(decisionResultLabel({ result: { ok: false, error: "ConflictError: " + code } }), text);
  }
  assert.equal(actionErrorLabel("unknown"), "unknown");
});

test("goal checks distinguish uncertainty and contradictory outcomes in the activity log", () => {
  const checks = {
    a: { kind: "intent", current: "g1", peer: "g2" },
    b: { kind: "unverified" },
    c: { kind: "no_model" },
    d: { kind: "compatible" },
  };
  const { steps } = buildTrace({
    ...detail,
    events: [],
    decisions: [{ id: "d", action: "compare_goals", args: {}, result: { checks }, created_at: 6 }],
  });
  assert.equal(steps[0].title, "核对同仓任务要求");
  assert.equal(steps[0].body, "1 项可能冲突 · 2 项待核实 · 1 项相容");
});

test("number retries oldest first and keep unrelated project records out of a worker filter", () => {
  const { runs, steps } = buildTrace({
    ...detail,
    events: [{ id: "e", type: "worker_failed", payload: { session_id: "first", error: "超时" }, created_at: 3 }],
    decisions: [
      { id: "c", action: "create_work", args: {}, result: { session_id: "project" }, created_at: 1 },
      { id: "d", action: "worker_failed", event_id: "e", result: { ok: false }, args: {}, created_at: 3 },
      { id: "s", action: "steer_worker", args: {}, result: { worker_session_id: "second" }, created_at: 5 },
    ],
  });
  assert.deepEqual(runs.map(r => r.id), ["first", "second"]);
  assert.deepEqual(steps.map(s => s.run), ["second", "second", "first", "first", undefined]);
  assert.equal(steps[2].tone, "bad");
  assert.equal(steps[2].body, "超时");
});

test("show a report once and use the actual decision, rerun and review timestamps", () => {
  const { steps } = buildTrace({
    ...detail,
    events: [{ id: "e", type: "report", payload: { report_id: "r" }, created_at: 5 }],
    reports: [{ id: "r", kind: "plan", session_id: "second", status: "approved", created_at: 5, decided_at: 6 }],
    decisions: [{ id: "d", action: "worker_report", args: {}, result: { report_id: "r" }, created_at: 5 }],
    latest_submission: {
      id: "s", session_id: "second", status: "approved", created_at: 7, reviewed_at: 9,
      verification: { state: "failed", rerun: { state: "passed", at: 8 } },
    },
  });
  assert.deepEqual(steps.map(s => s.at), [9, 8, 7, 6, 5, 4, 2]);
  assert.deepEqual(steps.slice(0, 3).map(s => s.tone), ["ok", "ok", "bad"]);
});
