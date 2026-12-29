import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { compileFunction } from "node:vm";
import ts from "typescript";
import * as vue from "vue";
import { compileScript, parse } from "vue/compiler-sfc";
import { renderToString } from "vue/server-renderer";
import * as labels from "../src/labels.ts";
import * as review from "../src/review.ts";

// Exercise the real setup, including Vue's route watchers. Leave API responses
// pending until the user has switched projects or selected another submission.
const source = readFileSync(new URL("../src/views/WorksView.vue", import.meta.url), "utf8");
const { descriptor } = parse(source, { filename: "WorksView.vue" });
const { outputText } = ts.transpileModule(compileScript(descriptor, { id: "works" }).content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
});
const load = compileFunction(outputText, ["require", "exports"]);

test("an open plan lists out-of-scope files and only disables approval", async () => {
  const file = readFileSync(new URL("../src/components/ReportCard.vue", import.meta.url), "utf8");
  const { descriptor } = parse(file, { filename: "ReportCard.vue" });
  const script = compileScript(descriptor, { id: "report", inlineTemplate: true });
  const { outputText } = ts.transpileModule(script.content, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const imports = { vue, "../labels": labels, "../time": { formatShort: () => "" }, "./StatusTag.vue": { default: () => null } };
  const exports = {};
  compileFunction(outputText, ["require", "exports"])(name => imports[name], exports);
  async function render(scope_warning) {
    const report = { kind: "plan", status: "open", scope_warning };
    const app = vue.createSSRApp(exports.default, { report, canReview: true });
    app.component("router-link", () => null);
    return renderToString(app);
  }
  const warning = "方案涉及范围外文件 src/outside.ts，请退回修改。";
  const blocked = await render(warning);
  assert.ok(blocked.includes(warning));
  assert.match(blocked, /<button[^>]* disabled[^>]*>\s*批准方案/);
  assert.match(blocked, /<button[^>]*>\s*退回修改/);
  assert.match(blocked, /<button[^>]*>\s*驳回/);
  assert.equal(blocked.match(/ disabled/g)?.length, 1);
  assert.doesNotMatch(await render(), / disabled|role="alert"/);
});

function work(code, version = "1") {
  return {
    work: { id: "id-" + code, code, title: code, summary: "", scope: { allow: [code + "/**"] } },
    latest_submission: { id: code + version, head_sha: "head-" + version, status: "pending" },
  };
}

function architecture(code, version = "1") {
  return {
    work: { id: "id-" + code, code },
    history: [{ submission_id: code + version, head_sha: "head-" + version }],
    diagrams: [{ path: code + version + ".mmd" }],
  };
}

async function setup(t, handlers = {}) {
  const route = vue.reactive({ params: {}, query: {} });
  const pushes = [];
  const notices = [];
  const api = {
    fetchAgentWork: async code => work(code),
    fetchAgentWorks: async () => ({ works: [] }),
    fetchAgentReports: async () => ({ reports: [] }),
    fetchAgentSessions: async () => ({ sessions: [] }),
    fetchWorkArchitecture: async code => architecture(code),
    ...handlers,
  };
  const imports = {
    vue: { ...vue, onMounted() {}, onBeforeUnmount() {} },
    "vue-router": { useRoute: () => route, useRouter: () => ({ push: path => pushes.push(path) }) },
    "naive-ui": { useDialog: () => ({}), useMessage: () => ({
      success: text => notices.push(["success", text]),
      warning: text => notices.push(["warning", text]),
      error: assert.fail,
    }) },
    "../phone": { usePhone: () => vue.ref(false) },
    "../store": { useConsoleStore: () => ({ can: () => true, projects: [] }) },
    "../labels": { WORK_STATUS_LABEL: {} },
    "../api": { errorText: String },
    "../coreApi": api,
    "../review": review,
  };
  const exports = {};
  load(name => imports[name] ?? {}, exports);
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const view = scope.run(() => exports.default.setup({}, { expose() {} }));
  async function open(code) {
    route.params.ref = code;
    await vue.nextTick();
    await vue.nextTick();
    assert.equal(view.detail.value.work.code, code);
  }
  await open("A");
  return { view, open, pushes, notices };
}

test("old diagrams disappear immediately when switching tasks, including a late response", async t => {
  const pending = Promise.withResolvers();
  const { view, open } = await setup(t, {
    fetchWorkArchitecture: code => code === "B" ? pending.promise : Promise.resolve(architecture(code)),
  });
  assert.equal(view.workArch.value.work.code, "A");
  await open("B");
  assert.equal(view.workArch.value, null);
  assert.equal(view.archLoading.value, true);
  await open("C");
  pending.resolve(architecture("B"));
  await vue.nextTick();
  assert.equal(view.workArch.value.work.code, "C");
});

test("architecture follows the submission, rejects stale evidence and retries on refresh", async t => {
  let calls = 0;
  let version = "1";
  const { view } = await setup(t, {
    fetchAgentWork: async code => work(code, version),
    fetchWorkArchitecture: async code => architecture(code, ++calls < 3 ? "1" : version),
  });
  await view.loadDetail();
  assert.equal(calls, 1);
  version = "2";
  await view.loadDetail();
  assert.equal(view.workArch.value, null);
  assert.match(view.archError.value, /当前提交/);
  await view.refreshAll();
  assert.equal(view.workArch.value.diagrams[0].path, "A2.mmd");
  assert.equal(view.archError.value, null);
});

test("queued plan and submission decisions never claim to have integrated or started", async t => {
  const queued = async () => ({ work_status: "queued", resumed: false });
  const { view, notices } = await setup(t, { reviewAgentWork: queued, decideAgentReport: queued });
  view.detail.value.delivery = { state: "ready", submission_id: "A1", head_sha: "head-1" };
  await view.reviewWork("approve");
  view.reviewNote.value = "retry";
  await view.reviewWork("request_changes");
  await view.decideReport({ id: "p1" }, "approve", "");
  await view.decideReport({ id: "p2" }, "request_changes", "retry");
  assert.equal(notices.length, 4);
  assert.match(notices[0][1], /尚未合入/);
  for (const [, text] of notices) {
    assert.match(text, /排队/);
    assert.doesNotMatch(text, /已合入|已开始/);
  }
});

test("different files can have contradictory goals without claiming a shared path", async t => {
  const { view, open } = await setup(t);
  const reason = "「默认展开说明」与「默认收起说明」可能无法同时满足。";
  view.detail.value.overlaps = [{ code: "B", kind: "intent", reason }];
  const card = view.coordination.value;
  assert.match(card.title, /冲突/);
  assert.match(card.hint, /哪项为准/);
  assert.equal(card.items[0].code, "B");
  assert.equal(card.items[0].reason, reason);
  assert.doesNotMatch(JSON.stringify(card), /重叠|文件/);
  await open("C");
  assert.equal(view.coordination.value, null);
});

test("an unavailable comparison stays distinct from a conflict and from file evidence", async t => {
  const { view } = await setup(t);
  const reason = "未取得有效的需求比对结果。";
  view.detail.value.overlaps = [{ code: "B", kind: "unverified", reason }];
  const unknown = view.coordination.value;
  assert.match(unknown.title, /待核实/);
  assert.equal(unknown.items[0].reason, reason);
  assert.doesNotMatch(JSON.stringify(unknown), /冲突|重叠|文件/);
  view.detail.value.overlaps.push(
    { code: "C", files: ["src/a", "src/b"] },
    { code: "D", kind: "intent", reason: "行为相反", files: ["src/a"] },
    { code: "E" },
  );
  const { items } = view.coordination.value;
  assert.match(items[0].issue, /待核实/);
  assert.equal(items[1].paths, "src/a、src/b");
  assert.match(items[2].issue, /冲突/);
  assert.equal(items[2].reason, "行为相反");
  assert.equal(items[2].paths, "src/a");
  assert.match(items[3].paths, /范围可能重叠/);
});

for (const status of ["active", "queued"]) {
  test(`${status} assignments show the human plan gate before implementation`, async t => {
    const note = "与 B 目标可能冲突。请先核对要求和实施顺序。";
    const { view, notices } = await setup(t, {
      dispatchAgentWork: async () => ({ work_status: status, overlap_with: ["B"], coordination_note: note }),
    });
    await view.dispatchWork(view.detail.value.work);
    const [[type, text]] = notices;
    assert.equal(type, "warning");
    assert.match(text, /出方案.*需你批准/);
    assert.ok(text.includes(note));
    assert.equal(text.includes("排队"), status === "queued");
    assert.doesNotMatch(text, /重叠|自动开工/);
  });
}

test("a previous deployment without a coordination note still shows the scope warning", async t => {
  const { view, notices } = await setup(t, {
    dispatchAgentWork: async () => ({ work_status: "active", overlap_with: ["B", "C"] }),
  });
  await view.dispatchWork(view.detail.value.work);
  assert.match(notices[0][1], /范围与 B、C 重叠/);
});

test("a correction opened on A cannot replace B", async t => {
  const calls = [];
  const { view, open } = await setup(t, {
    correctAgentWork: async code => { calls.push(code); return { code: "new" }; },
  });
  view.openCorrect();
  await open("B");
  await view.submitCorrect();
  assert.deepEqual(calls, []);
  assert.equal(view.correctOpen.value, false);
});

test("a late correction result cannot close B's editor or redirect it to A's replacement", async t => {
  const pending = Promise.withResolvers();
  const { view, open, pushes } = await setup(t, { correctAgentWork: () => pending.promise });
  view.openCorrect();
  const task = view.submitCorrect();
  await open("B");
  view.openCorrect();
  pending.resolve({ code: "new" });
  await task;
  assert.equal(view.correctOpen.value, true);
  assert.deepEqual(pushes, []);
});

test("a background work creation cannot close a new form or redirect another task", async t => {
  const pending = Promise.withResolvers();
  const { view, open, pushes } = await setup(t, { fileAgentWork: () => pending.promise });
  view.createOpen.value = true;
  view.createTitle.value = "first draft";
  const task = view.submitCreate();
  await open("B");
  view.createOpen.value = true;
  view.createTitle.value = "next draft";
  pending.resolve({ code: "created" });
  await task;
  assert.equal(view.createTitle.value, "next draft");
  assert.equal(view.createOpen.value, true);
  assert.deepEqual(pushes, []);
});

test("returning A cannot erase B's draft or carry the override to a new version", async t => {
  const pending = Promise.withResolvers();
  const { view, open } = await setup(t, { reviewAgentWork: () => pending.promise });
  view.reviewNote.value = "revise A";
  const task = view.reviewWork("request_changes");
  await open("B");
  view.reviewNote.value = "revise B";
  view.reviewOverride.value = true;
  pending.resolve({});
  await task;
  assert.equal(view.reviewNote.value, "revise B");
  assert.equal(view.reviewOverride.value, true);
  view.detail.value = work("B", "2");
  await vue.nextTick();
  assert.equal(view.reviewNote.value, "");
  assert.equal(view.reviewOverride.value, false);
});

test("two pending submissions can be returned independently with their own exact versions", async t => {
  const pending = Promise.withResolvers();
  const calls = [];
  const { view, open } = await setup(t, {
    reviewAgentWork: (code, decision, note, override, version) => {
      calls.push([code, note, version?.submission_id, version?.head_sha]);
      return pending.promise;
    },
  });
  view.reviewNote.value = "revise A";
  const first = view.reviewWork("request_changes");
  await open("B");
  view.reviewNote.value = "revise B";
  const second = view.reviewWork("request_changes");
  const duplicate = view.reviewWork("request_changes");
  pending.resolve({});
  await Promise.all([first, second, duplicate]);
  assert.deepEqual(calls, [["A", "revise A", "A1", "head-1"], ["B", "revise B", "B1", "head-1"]]);
});

test("only a duplicate vote on the same plan is blocked", async t => {
  const pending = Promise.withResolvers();
  const calls = [];
  const { view } = await setup(t, {
    decideAgentReport: (...args) => { calls.push(args); return pending.promise; },
  });
  const first = view.decideReport({ id: "p1" }, "approve", "");
  const second = view.decideReport({ id: "p2" }, "request_changes", "revise B");
  const repeat = view.decideReport({ id: "p1" }, "approve", "");
  pending.resolve({});
  await Promise.all([first, second, repeat]);
  assert.deepEqual(calls, [["p1", "approve", ""], ["p2", "request_changes", "revise B"]]);
});

test("a late preview retry cannot unlock a different work's pending review", async t => {
  const retry = Promise.withResolvers();
  const review = Promise.withResolvers();
  const calls = [];
  const { view, open } = await setup(t, {
    deliverAgentWork: (code, action, version) => {
      calls.push([code, action, version.submission_id]);
      return retry.promise;
    },
    reviewAgentWork: (code, decision, note, override, version) => {
      calls.push([code, decision, version.submission_id]);
      return review.promise;
    },
  });
  view.detail.value.delivery = { state: "expired", submission_id: "A1", head_sha: "head-1" };
  const first = view.deliver("preview");
  await open("B");
  view.reviewNote.value = "revise B";
  const second = view.reviewWork("request_changes");
  retry.resolve({});
  await first;
  assert.equal(view.busy.value, "review");
  assert.equal(view.reviewNote.value, "revise B");
  review.resolve({});
  await second;
  assert.deepEqual(calls, [["A", "preview", "A1"], ["B", "request_changes", "B1"]]);
});

test("an outdated sandbox cannot be used to preview or return the current submission", async t => {
  const { view } = await setup(t);
  view.detail.value.delivery = { state: "ready", submission_id: "A0", head_sha: "head-0" };
  view.reviewNote.value = "check the version";
  assert.equal(view.previewLink.value, "");
  assert.equal(view.canIntegrate.value, false);
  await view.deliver("preview");
  await view.reviewWork("request_changes");
  assert.equal(view.reviewNote.value, "check the version");
});

test("returning to the same pending version restores its note but never a prior override", async t => {
  const { view, open } = await setup(t);
  view.reviewNote.value = "for A only";
  view.reviewOverride.value = true;
  await open("B");
  assert.equal(view.reviewNote.value, "");
  view.reviewNote.value = "for B only";
  await open("A");
  assert.equal(view.reviewNote.value, "for A only");
  assert.equal(view.reviewOverride.value, false);
});
