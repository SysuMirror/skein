import test from "node:test";
import assert from "node:assert/strict";
import { previewVerified, reviewStatus } from "../src/review.ts";

const audit = { state: "failed", tests_state: "passed", items: [{ id: 1, state: "met" }] };
const incomplete = {
  state: "failed", exit_code: 0,
  acceptance: { ...audit, reason: "代码审查未完成，无法确认规范与维护风险，请重新验证。" },
};

test("incomplete code review blocks acceptance without invalidating covered requirements", () => {
  const { blocker, gaps, testState } = reviewStatus(incomplete);
  assert.equal(blocker.title, incomplete.acceptance.reason);
  assert.equal(gaps.length, 0);
  assert.equal(testState, "passed");
});

test("the latest completed rerun replaces both the blocker and its evidence", () => {
  const quality = { state: "failed", checks: [{ verdict: "block", reason: "焦点不正确" }] };
  const rerun = { state: "failed", acceptance: { ...audit, quality } };
  const { blocker, latest } = reviewStatus({ ...incomplete, rerun });
  assert.equal(latest, rerun);
  assert.match(blocker.title, /代码审查未通过.*焦点不正确/);
  assert.equal(reviewStatus({ ...incomplete, rerun: { state: "passed" } }).blocker, null);
  assert.equal(reviewStatus({ ...incomplete, rerun: {} }).blocker.title, incomplete.acceptance.reason);
});

test("test failures on rerun take precedence over stale successful test evidence", () => {
  const rerun = { ...incomplete, exit_code: 1 };
  const { testState, blocker } = reviewStatus({ ...incomplete, rerun });
  assert.equal(testState, "failed");
  assert.equal(blocker.title, "测试检查未通过");
});

test("missing requirements, independent checks, scope and follow-ups have distinct causes", () => {
  const missing = { ...audit, items: [{ id: 1, state: "missing", evidence: "没有键盘操作" }] };
  const result = reviewStatus({ state: "failed", acceptance: missing });
  assert.deepEqual(result.gaps, missing.items);
  assert.match(result.blocker.title, /需求复核/);
  assert.equal(result.blocker.hint, "没有键盘操作");
  const uncertain = { ...audit, independent: [{ state: "uncertain" }] };
  assert.match(reviewStatus({ state: "failed", acceptance: uncertain }).blocker.title, /独立测试/);
  assert.match(reviewStatus(incomplete, "violated").blocker.title, /范围/);
  assert.match(reviewStatus({ state: "passed" }, "passed", 2).blocker.title, /2 条补充/);
});

test("preview confirmation requires the current revision, submission, state and open time", () => {
  const sub = { id: "candidate", head_sha: "head" };
  const delivery = {
    state: "ready", submission_id: sub.id, head_sha: sub.head_sha, preview_opened_at: 42,
    preview_opened_submission: sub.id, preview_opened_sha: sub.head_sha,
  };
  assert.equal(previewVerified(delivery, sub), true);
  for (const patch of [
    { state: "expired" }, { preview_opened_at: undefined }, { preview_opened_at: 0 },
    { preview_opened_sha: "old" }, { preview_opened_submission: "previous" },
    { head_sha: "old" }, { submission_id: "previous" },
  ]) {
    assert.equal(previewVerified({ ...delivery, ...patch }, sub), false);
  }
  assert.equal(previewVerified(delivery, { ...sub, id: "resubmitted" }), false);
  assert.equal(previewVerified(delivery, null), false);
});
