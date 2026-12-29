import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { compileFunction } from "node:vm";
import ts from "typescript";
import * as vue from "vue";
import { compileScript, parse } from "vue/compiler-sfc";
import * as review from "../src/review.ts";

// Exercise the real setup, including Vue's route watchers. Leave API responses
// pending until the user has switched projects or selected another submission.
const source = readFileSync(new URL("../src/views/WorksView.vue", import.meta.url), "utf8");
const { descriptor } = parse(source, { filename: "WorksView.vue" });
const { outputText } = ts.transpileModule(compileScript(descriptor, { id: "works" }).content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
});
const load = compileFunction(outputText, ["require", "exports"]);

function work(code, version = "1") {
  return {
    work: { id: "id-" + code, code, title: code, summary: "", scope: { allow: [code + "/**"] } },
    latest_submission: { id: code + version, head_sha: "head-" + version, status: "pending" },
  };
}

async function setup(t, handlers = {}) {
  const route = vue.reactive({ params: {}, query: {} });
  const pushes = [];
  const api = {
    fetchAgentWork: async code => work(code),
    fetchAgentWorks: async () => ({ works: [] }),
    fetchAgentReports: async () => ({ reports: [] }),
    fetchAgentSessions: async () => ({ sessions: [] }),
    fetchWorkArchitecture: async () => ({ diagrams: [] }),
    ...handlers,
  };
  const imports = {
    vue: { ...vue, onMounted() {}, onBeforeUnmount() {} },
    "vue-router": { useRoute: () => route, useRouter: () => ({ push: path => pushes.push(path) }) },
    "naive-ui": { useDialog: () => ({}), useMessage: () => ({ success() {}, warning() {}, error: assert.fail }) },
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
  return { view, open, pushes };
}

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
