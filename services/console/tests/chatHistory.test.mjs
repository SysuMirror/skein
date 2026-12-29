import test from "node:test";
import assert from "node:assert/strict";
import { filterHistory, linkedWorks, questionState } from "../src/chatHistory.ts";

test("one conversation is searchable by title, summary and any linked project session", () => {
  const thread = {
    id: "t", title: "搜索", summary: "联调", sessions: [
      { code: "S1", title: "商城" }, { code: "S2", title: "接口" },
    ],
  };
  const history = [thread, { id: "other", title: "网站" }, { ...thread, id: "old", archived_at: 11 }];
  for (const query of ["搜索", " 联调 ", "商城", "接口", "s2"]) {
    assert.deepEqual(filterHistory(history, query, false), [thread]);
  }
  assert.deepEqual(filterHistory(history, "", true), history);
  assert.deepEqual(filterHistory(history, "网站", false), [history[1]]);
  assert.deepEqual(filterHistory(history, "s2", true), [thread, history[2]]);
});

test("request and reply sharing an event render each distinct work only once", () => {
  const messages = [{ id: "user", event_id: "e" }, { id: "reply", event_id: "e" }];
  const original = { origin_event_id: "e", title: "修改", code: "W-1", status: "cancelled" };
  const revision = { ...original, code: "W-2", status: "active" };
  const links = linkedWorks({ messages, works: [revision, original, { origin_event_id: "other" }] });
  assert.deepEqual([...links], [["reply", [revision, original]]]);
  assert.equal(linkedWorks(null).size, 0);
});

test("a plan requires an explicit choice, and returning it requires a nonblank note", () => {
  const plan = { report_id: "r", options: [
    { label: "A", decision: "approve" }, { label: "B", decision: "request_changes" },
  ] };
  assert.equal(questionState(plan, [], "text").complete, false);
  assert.equal(questionState(plan, ["A"], "").complete, true);
  assert.deepEqual(questionState(plan, ["B"], " "), { complete: false, needsNote: true });
  assert.equal(questionState(plan, ["B"], "change").complete, true);
  assert.equal(questionState(plan, ["old"], "text").complete, false);
  assert.equal(questionState({ options: [] }, [], "free text").complete, true);
});
