import test from "node:test";
import assert from "node:assert/strict";
import { filterHistory, linkedWorks, questionState, useQuestionQueue, questionLabel } from "../src/chatHistory.ts";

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
  assert.equal(questionState(plan, ["A"], "").submitLabel, "确认批准方案");
  assert.equal(questionState(plan, ["A"], "").complete, true);
  assert.deepEqual(questionState(plan, ["B"], " "), {
    complete: false, needsNote: true, submitLabel: "确认退回修改",
  });
  assert.equal(questionState(plan, ["B"], "change").complete, true);
  assert.equal(questionState(plan, ["old"], "text").complete, false);
  assert.equal(questionState({ options: [] }, [], "free text").complete, true);
});

const plan = (id, thread = "conversation") => ({
  id, thread_id: thread, report_id: "report-" + id, work_code: "W-" + id,
  work_title: "同名改动", repository: "org/" + id, question: "W-" + id + " · 方案",
  options: [{ label: "批准", decision: "approve" }, { label: "退回", decision: "request_changes" }],
});

test("a restricted plan can only be returned with a note or rejected, even after polling", async () => {
  const queue = useQuestionQueue();
  const options = [{ label: "退回修改", decision: "request_changes" }, { label: "驳回", decision: "reject" }];
  const calls = [];
  const send = async (...args) => calls.push(args);
  queue.sync("conversation", [plan("A")]);
  queue.pick("批准");
  queue.sync("conversation", [{ ...plan("A"), options }, { ...plan("B"), options }]);
  assert.equal(await queue.submit(send), false);
  queue.pick("退回修改");
  assert.equal(await queue.submit(send), false);
  queue.active.value.text = "移除范围外的文件";
  assert.equal(await queue.submit(send), true);
  queue.pick("驳回");
  assert.equal(queue.state.value.submitLabel, "驳回并取消任务");
  assert.equal(await queue.submit(send), true);
  assert.deepEqual(calls, [
    ["A", { answers: ["退回修改"], text: "移除范围外的文件", thread_id: "conversation" }],
    ["B", { answers: ["驳回"], text: "", thread_id: "conversation" }],
  ]);
});

for (const ids of [["A", "B"], ["A", "B", "C"]]) {
  test("deferring each question leaves chat available with " + ids.length + " pending approvals", () => {
    const queue = useQuestionQueue();
    const refresh = () => queue.sync("conversation", ids.map(id => plan(id)));
    refresh();
    for (const id of ids) {
      assert.equal(queue.active.value.question.id, id);
      queue.defer();
      refresh();
    }
    assert.equal(queue.active.value, null);
    assert.equal(queue.cards.value.length, ids.length);
    assert.equal(queue.open("B"), true);
    assert.equal(queue.active.value.question.id, "B");
    queue.defer();
    assert.equal(queue.active.value, null);
  });
}

test("a delayed answer only clears its own card, even while editing another project", async () => {
  const queue = useQuestionQueue();
  queue.sync("conversation", [plan("A"), plan("B")]);
  queue.pick("批准");
  const calls = [];
  let resolve;
  const send = (...args) => new Promise(done => { calls.push(args); resolve = done; });
  const first = queue.submit(send);
  assert.equal(await queue.submit(send), false);
  queue.open("B");
  queue.pick("退回");
  queue.active.value.text = "仅改 B";
  queue.sync("conversation", [plan("C"), plan("B"), plan("A")]);
  resolve();
  assert.equal(await first, true);
  assert.deepEqual(calls, [["A", { answers: ["批准"], text: "", thread_id: "conversation" }]]);
  assert.equal(queue.active.value.question.id, "B");
  assert.deepEqual(queue.active.value.answers, ["退回"]);
  assert.equal(queue.active.value.text, "仅改 B");
  assert.equal(queue.cards.value.length, 2);
  await assert.rejects(queue.submit(async () => { throw new Error("offline"); }), /offline/);
  assert.equal(queue.active.value.text, "仅改 B");
  assert.equal(queue.active.value.busy, false);
});

test("jumping to a question respects the thread, draft and resolved state", () => {
  const queue = useQuestionQueue();
  queue.sync("conversation", [plan("A"), plan("B")]);
  queue.open("B");
  queue.pick("退回");
  queue.active.value.text = "B only";
  queue.defer(true);
  assert.equal(queue.active.value, null);
  queue.sync("other", [plan("C", "other"), plan("B")]);
  assert.equal(queue.open("B"), false);
  assert.equal(queue.active.value.question.id, "C");
  assert.equal(queue.active.value.text, "");
  queue.sync("conversation", [plan("B")]);
  assert.equal(queue.active.value, null);
  queue.open("B");
  assert.equal(queue.active.value.text, "B only");
  queue.sync("conversation", [plan("D")]);
  assert.equal(queue.open("B"), false);
  assert.equal(queue.active.value.question.id, "D");
  assert.deepEqual(queue.active.value.answers, []);
});

test("the selector labels same-title plans by exact target and work", () => {
  const works = [{ code: "W-A", project_title: "Client" }, { code: "W-B", project_title: "Server" }];
  assert.equal(questionLabel(plan("B"), works), "W-B · Server · 同名改动");
  assert.equal(questionLabel(plan("A"), []), "W-A · org/A · 同名改动");
  assert.equal(questionLabel({ question: "选择目标" }, works), "选择目标");
});
