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
