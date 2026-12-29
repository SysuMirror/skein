import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { compileFunction } from "node:vm";
import ts from "typescript";
import * as vue from "vue";
import { compileScript, parse } from "vue/compiler-sfc";
import * as history from "../src/chatHistory.ts";

const source = readFileSync(new URL("../src/views/ChatView.vue", import.meta.url), "utf8");
const { descriptor } = parse(source, { filename: "ChatView.vue" });
const { outputText } = ts.transpileModule(compileScript(descriptor, { id: "chat" }).content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
});
const load = compileFunction(outputText, ["require", "exports", "window"]);
const flush = () => new Promise(resolve => setImmediate(resolve));

async function setup(t, { post, threadId = "thread", target = "A" } = {}) {
  const route = vue.reactive({ params: { threadId }, query: { target }, path: "/chat/" + threadId });
  const navigate = async to => {
    route.path = typeof to === "string" ? to : to.path;
    route.params.threadId = route.path.split("/")[2] || "";
    route.query = to.query ?? {};
  };
  const projects = ["A", "B", "C"].map(id => ({ id, title: "repo-" + id }));
  const works = ["A", "B", "A"].map((project, i) => ({ id: "w" + i, project, status: "active" }));
  const api = {
    fetchAgentThread: async id => ({
      id, works, messages: [], subscriptions: works.map(w => ({ work_id: w.id, session_id: w.id + "-s" })),
    }),
    fetchAgentThreads: async () => ({ threads: [{ id: "thread" }] }),
    fetchAgentTodos: async () => ({ todos: [] }),
    postAgentMessage: post,
  };
  const imports = {
    vue: { ...vue, onMounted() {}, onBeforeUnmount() {} },
    "vue-router": { useRoute: () => route, useRouter: () => ({ push: navigate, replace: navigate }) },
    "naive-ui": { useDialog: () => ({}), useMessage: () => ({ error: assert.fail }) },
    "../phone": { usePhone: () => vue.ref(false) },
    "../store": { useConsoleStore: () => ({ can: () => true, projects }) },
    "../api": { errorText: String },
    "../coreApi": api,
    "../chatHistory": history,
  };
  const exports = {};
  load(name => imports[name] ?? {}, exports, {
    matchMedia: () => ({ matches: false }), setTimeout() {}, clearTimeout() {},
  });
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const view = scope.run(() => exports.default.setup({}, { expose() {} }));
  if (threadId) await view.loadThreadMessages(threadId);
  else await view.refreshThreads();
  await flush();
  return { view, route, navigate };
}

for (const mode of ["investigate", "plan"]) {
  test("removing a target preserves the " + mode + " restriction with the text", async t => {
    const calls = [];
    const { view } = await setup(t, { post: async (...args) => {
      calls.push(args);
      return { event: { status: "pending" } };
    } });
    view.requestMode.value = mode;
    view.draft.value = "check";
    await view.clearTarget();
    assert.equal(view.draft.value, "check");
    assert.equal(view.requestMode.value, mode);
    await view.send();
    assert.deepEqual(calls, [["thread", "check", true, "", mode]]);
  });

  test(mode + " stays scoped to the selected target and bypasses direct delivery", async t => {
    const calls = [];
    const { view, route } = await setup(t, { post: async (...args) => {
      calls.push(args);
      return { event: { status: "pending" } };
    } });
    view.toRouter.value = false;
    view.requestMode.value = mode;
    view.draft.value = "check";
    await view.send();
    assert.deepEqual(calls, [["thread", "check", true, "A", mode]]);
    assert.equal(view.toRouter.value, true);
    assert.equal(route.query.target, "A");
    route.query.target = "B";
    assert.equal(view.requestMode.value, "auto");
    route.query.target = "A";
    assert.equal(view.requestMode.value, mode);
  });
}

test("removing a target cannot replace a separate untargeted draft or its mode", async t => {
  const { view, route } = await setup(t, { target: "" });
  view.requestMode.value = "investigate";
  view.draft.value = "original";
  route.query.target = "A";
  view.draft.value = "targeted";
  view.requestMode.value = "plan";
  await view.clearTarget();
  assert.equal(view.requestMode.value, "investigate");
  assert.equal(view.draft.value, "original");
  route.query.target = "A";
  assert.equal(view.requestMode.value, "plan");
  assert.equal(view.draft.value, "targeted");
});

test("feedback review sends only the bound reference and keeps the user's draft", async t => {
  const calls = [];
  const { view } = await setup(t, { target: "", post: async (...args) => { calls.push(args); } });
  view.activeThread.value.channel = "feedback:forum";
  assert.equal(view.requestMode.value, "investigate");
  view.draft.value = "keep";
  const item = { event_id: "e1", thread_id: "thread", feedback: {
    project: "A", project_title: "Web", kind: "comment", item_id: "78", summary: "untrusted",
  } };
  await view.investigateFeedback({ ...item, thread_id: "another" });
  await view.investigateFeedback(item);
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], "thread");
  assert.match(calls[0][1], /Web.*#78/);
  assert.doesNotMatch(calls[0][1], /untrusted/);
  assert.deepEqual(calls[0].slice(2), [true, "A", "investigate", "e1"]);
  assert.equal(view.draft.value, "keep");
});

test("project links keep the target and offer only matching subscribed workers", async t => {
  const { view, route } = await setup(t, { threadId: "" });
  assert.equal(route.query.target, "A");
  assert.equal(view.recipient.value, "repo-A 的执行会话（2）");
  view.toRouter.value = false;
  route.query.target = "B";
  await flush();
  assert.equal(view.toRouter.value, true);
  assert.equal(view.recipient.value, "repo-B 的执行会话（1）");
  route.query.target = "C";
  await flush();
  assert.equal(view.recipient.value, "");
  route.query.target = undefined;
  await flush();
  assert.equal(view.recipient.value, "全部执行会话（3）");
});

for (const status of ["pending", "done"]) {
  test("direct send receipt follows the server's " + status + " status", async t => {
    const calls = [];
    const { view } = await setup(t, { post: async (...args) => {
      calls.push(args);
      return { event: { status, payload: {} } };
    } });
    view.toRouter.value = false;
    view.draft.value = "only A";
    await view.send();
    assert.deepEqual(calls, [["thread", "only A", false, "A"]]);
    assert.equal(view.pending.value, status === "pending");
    assert.match(view.notice.value, status === "done" ? /repo-A/ : /已交给调度助手/);
    assert.equal(view.toRouter.value, true);
  });
}

test("an unmatched target falls back to the Router without widening to other subscriptions", async t => {
  const calls = [];
  const { view } = await setup(t, { target: "C", post: async (...args) => {
    calls.push(args);
    return { event: { status: "pending", payload: { to_router: true } } };
  } });
  view.toRouter.value = false;
  view.draft.value = "only C";
  await view.send();
  assert.deepEqual(calls, [["thread", "only C", true, "C"]]);
  assert.equal(view.notice.value, null);
  assert.equal(view.pending.value, true);
});

test("an explicit broadcast without a target still reaches all subscribed workers", async t => {
  const calls = [];
  const { view } = await setup(t, { target: "", post: async (...args) => {
    calls.push(args);
    return { event: { status: "done", payload: {} } };
  } });
  view.toRouter.value = false;
  view.draft.value = "all";
  await view.send();
  assert.deepEqual(calls, [["thread", "all", false, ""]]);
  assert.match(view.notice.value, /已发送给执行会话/);
  assert.equal(view.toRouter.value, true);
});

for (const next of ["thread", "other"]) {
  test("late send does not clear a different target on " + next, async t => {
    const pending = Promise.withResolvers();
    const { view, route, navigate } = await setup(t, { post: () => pending.promise });
    view.toRouter.value = false;
    view.draft.value = "only A";
    const sent = view.send();
    await navigate({ path: "/chat/" + next, query: { target: "B" } });
    await flush();
    assert.equal(view.draft.value, "");
    assert.equal(view.sending.value, false);
    view.draft.value = "only B";
    pending.resolve({ event: { status: "done", payload: {} } });
    await sent;
    assert.equal(route.query.target, "B");
    assert.equal(view.draft.value, "only B");
    assert.equal(view.notice.value, null);
  });
}
