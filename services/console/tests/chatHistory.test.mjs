import test from "node:test";
import assert from "node:assert/strict";
import { chatDestination, chatProjects, collectHistory, filterHistory } from "../src/chatHistory.ts";

const alpha = { id: "alpha", title: "商城", default: true };
const beta = { id: "beta", title: "网站", default: false };
const thread = { id: "shared", title: "搜索", last_message_at: 1, created_at: 1 };

test("default agent is included once with or without static projects", () => {
  assert.deepEqual(chatProjects([alpha]), [alpha]);
  assert.deepEqual(chatProjects([]).map(p => p.id), [""]);
  assert.deepEqual(chatProjects([beta]).map(p => p.id), ["", "beta"]);
});

test("history distinguishes identical thread IDs and filters independently of message routing", async () => {
  const { threads, missing } = await collectHistory([alpha, beta], async project => ({
    threads: project === "alpha"
      ? [thread, { ...thread, id: "old", archived_at: 11 }]
      : [{ ...thread, last_message_at: 4, sessions: [{ title: "接口", code: "S2" }] }],
  }));
  assert.deepEqual(missing, []);
  const match = (query, scope = "*", archived = false) =>
    filterHistory(threads, query, scope, archived).map(t => t.project.id);
  assert.deepEqual(match(""), ["beta", "alpha"]);
  assert.deepEqual(match("搜索", "alpha"), ["alpha"]);
  assert.deepEqual(match("商城", "*", true), ["alpha", "alpha"]);
  assert.deepEqual(match("接口"), ["beta"]);
  assert.deepEqual(match("s2", "alpha"), []);
  assert.deepEqual(match("网站"), ["beta"]);
});

test("one unavailable project does not hide other conversations", async () => {
  const load = async id => {
    if (id === "beta") throw new Error("denied");
    return { threads: [thread] };
  };
  const history = await collectHistory([alpha, beta], load);
  assert.deepEqual(history.missing, [beta]);
  assert.equal(history.threads[0].project.id, "alpha");
  await assert.rejects(collectHistory([beta], load), /denied/);
});

test("opening a thread switches the whole console and can return to the default agent", () => {
  const base = "https://example.com/tools/console/?view=short&project=alpha#/chat/old";
  const next = chatDestination(base, "beta", "new/id");
  assert.equal(next, "https://example.com/tools/console/?view=short&project=beta#/chat/new%2Fid");
  assert.equal(chatDestination(next, "", "one"), "https://example.com/tools/console/?view=short#/chat/one");
});
