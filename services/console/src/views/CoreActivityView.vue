<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { ApiError } from "../api";
import {
  fetchAgentDecisions,
  fetchAgentEvents,
  fetchAgentState,
  type AgentDecision,
  type AgentEvent,
  type AgentState,
} from "../coreApi";
import CoreStateBar from "../components/CoreStateBar.vue";
import ErrorBar from "../components/ErrorBar.vue";
import { coreActionLabel, coreEventTypeLabel } from "../labels";
import { formatShort } from "../time";

const state = ref<AgentState | null>(null);
const events = ref<AgentEvent[]>([]);
const decisions = ref<AgentDecision[]>([]);
const loading = ref(true);
const refreshing = ref(false);
const error = ref<string | null>(null);
const unavailable = ref(false);
const auto = ref(true);

let alive = true;
let seq = 0;
let timer: number | undefined;

function errorText(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  return "请求失败";
}

function isGone(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404;
}

async function load(kind: "load" | "refresh") {
  const token = ++seq;
  if (kind === "load") loading.value = true;
  else refreshing.value = true;
  error.value = null;
  try {
    const [stateBody, eventBody, decisionBody] = await Promise.all([
      fetchAgentState(),
      fetchAgentEvents(80),
      fetchAgentDecisions({ limit: 80 }),
    ]);
    if (!alive || token !== seq) return;
    state.value = stateBody;
    events.value = eventBody.events;
    decisions.value = decisionBody.decisions;
    unavailable.value = false;
  } catch (err) {
    if (!alive || token !== seq) return;
    if (isGone(err)) {
      unavailable.value = true;
      state.value = null;
      events.value = [];
      decisions.value = [];
      return;
    }
    error.value = errorText(err);
  } finally {
    if (alive && token === seq) {
      loading.value = false;
      refreshing.value = false;
    }
  }
}

function toggleAuto() {
  auto.value = !auto.value;
  if (auto.value) void load("refresh");
}

function payloadKeys(event: AgentEvent): string[] {
  return Object.keys(event.payload ?? {});
}

function argsSummary(decision: AgentDecision): string {
  const args = decision.args ?? {};
  const parts: string[] = [];
  for (const key of ["work", "report", "text", "note", "decision", "title", "content", "query"]) {
    const value = args[key];
    if (value == null || value === "") continue;
    const text = typeof value === "string" ? value : JSON.stringify(value);
    parts.push(`${key}: ${text.length > 60 ? `${text.slice(0, 60)}…` : text}`);
  }
  return parts.join(" · ");
}

function resultSummary(decision: AgentDecision): string {
  const result = decision.result ?? {};
  if (result.ok === false) return String(result.error ?? "失败");
  const parts: string[] = [];
  for (const key of ["work_code", "status", "work_status", "session_status"]) {
    if (typeof result[key] === "string" && result[key]) parts.push(String(result[key]));
  }
  if (result.resumed === true) parts.push("重新启动员工");
  if (Array.isArray(result.results)) parts.push(`${result.results.length} 条结果`);
  if (Array.isArray(result.memories)) parts.push(`${result.memories.length} 条记忆`);
  return parts.join(" · ") || "成功";
}

onMounted(() => {
  void load("load");
  timer = window.setInterval(() => {
    if (auto.value) void load("refresh");
  }, 5000);
});

onBeforeUnmount(() => {
  alive = false;
  if (timer !== undefined) window.clearInterval(timer);
});
</script>

<template>
  <section v-if="unavailable" class="core-activity">
    <div class="notice">
      <h3>超级代理核心未启用</h3>
      <p>
        当前控制面没有挂载 <span class="mono">/internal/agent</span>。设置
        <span class="mono">SKEIN_AGENT=1</span> 后，这里会出现事件与决策流水。
      </p>
    </div>
  </section>

  <section v-else class="core-activity">
    <header class="head">
      <div>
        <h2>流水</h2>
        <p class="muted">
          超级代理看到的事件（消息、上报、提交、失败、系统提示）和它/你做过的每一个决定，
          都记在同一个账本里。
        </p>
      </div>
      <div class="head__side">
        <button type="button" class="ghost" @click="toggleAuto">
          {{ auto ? "暂停自动刷新" : "继续自动刷新" }}
        </button>
        <button type="button" class="ghost" :disabled="refreshing" @click="load('refresh')">
          {{ refreshing ? "刷新中" : "刷新" }}
        </button>
      </div>
    </header>

    <core-state-bar :state="state" />

    <error-bar v-if="error" :message="error" @retry="load('refresh')" />

    <div v-if="loading" class="hint" aria-busy="true">正在读取流水…</div>

    <div v-else class="columns">
      <section class="panel" aria-label="最近事件">
        <h3>最近事件 <span class="count mono">{{ events.length }}</span></h3>
        <div v-if="!events.length" class="hint">还没有事件。</div>
        <ul v-else class="events">
          <li v-for="event in events" :key="event.id" class="event">
            <div class="event__head">
              <span class="type">{{ coreEventTypeLabel(event.type) }}</span>
              <span class="src mono">{{ event.source }}</span>
              <span class="muted">{{ event.actor || "—" }}</span>
              <span class="event__status" :class="`is-${event.status}`">{{ event.status }}</span>
              <span class="event__time mono">{{ formatShort(event.created_at) }}</span>
            </div>
            <p class="event__text">{{ event.text || "（无正文）" }}</p>
            <details v-if="payloadKeys(event).length" class="payload">
              <summary>负载（{{ payloadKeys(event).join(", ") }}）</summary>
              <pre>{{ JSON.stringify(event.payload, null, 2) }}</pre>
            </details>
          </li>
        </ul>
      </section>

      <section class="panel" aria-label="决策流水">
        <h3>决策流水 <span class="count mono">{{ decisions.length }}</span></h3>
        <div v-if="!decisions.length" class="hint">还没有决定。</div>
        <ul v-else class="decisions">
          <li
            v-for="item in decisions"
            :key="item.id"
            class="decision"
            :class="{ failed: item.result.ok === false }"
          >
            <div class="decision__head">
              <span class="decision__actor">{{ item.actor || "系统" }}</span>
              <span class="decision__action">{{ coreActionLabel(item.action) }}</span>
              <span class="decision__time mono">{{ formatShort(item.created_at) }}</span>
            </div>
            <p v-if="argsSummary(item)" class="decision__args">{{ argsSummary(item) }}</p>
            <p class="decision__result mono">{{ resultSummary(item) }}</p>
          </li>
        </ul>
      </section>
    </div>
  </section>
</template>

<style scoped>
.core-activity {
  width: 100%;
  max-width: 1200px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
}

.head h2 {
  margin: 0;
  color: var(--text);
  font-family: var(--serif);
  font-size: 24px;
  font-weight: 600;
  line-height: 1.35;
}

.head p {
  margin: 6px 0 0;
  font-size: 13px;
  line-height: 1.6;
}

.head__side {
  display: flex;
  flex: 0 0 auto;
  gap: 8px;
}

.ghost {
  padding: 6px 12px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 13px/1.4 var(--sans);
  cursor: pointer;
}

.ghost:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.ghost:disabled {
  opacity: 0.45;
  cursor: default;
}

.notice {
  max-width: 600px;
  margin: 10vh auto 0;
  padding: 22px 24px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  text-align: center;
}

.notice h3 {
  margin: 0 0 8px;
  color: var(--text);
  font-size: 17px;
  font-weight: 600;
}

.notice p {
  margin: 0;
  color: var(--text);
  font-size: 13px;
  line-height: 1.7;
}

.hint {
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.columns {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
  gap: 14px;
  align-items: start;
}

.panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}

.panel h3 {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
}

.count {
  color: var(--muted);
  font-size: 12px;
  font-weight: 400;
}

.events,
.decisions {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.event,
.decision {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.event__head,
.decision__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  line-height: 1.5;
}

.type {
  padding: 1px 7px;
  border-radius: 4px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 11.5px;
  font-weight: 600;
  white-space: nowrap;
}

.src {
  color: var(--muted);
  font-size: 11.5px;
}

.event__status {
  padding: 1px 7px;
  border-radius: 4px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 11.5px;
  white-space: nowrap;
}

.event__status.is-done {
  background: var(--ok-soft);
  color: var(--ok);
}

.event__status.is-pending,
.event__status.is-processing {
  background: var(--warn-soft);
  color: var(--warn);
}

.event__status.is-failed {
  background: var(--bad-soft);
  color: var(--bad);
}

.event__time,
.decision__time {
  margin-left: auto;
  color: var(--muted);
  font-size: 11.5px;
}

.event__text {
  margin: 0;
  color: var(--text);
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

.payload summary {
  color: var(--accent);
  font-size: 12px;
  cursor: pointer;
}

.payload pre {
  margin: 6px 0 0;
  max-height: 180px;
  overflow: auto;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--bg-sunken);
  color: var(--text);
  font: 11.5px/1.55 var(--mono);
  white-space: pre-wrap;
  word-break: break-word;
}

.decision__actor {
  font-weight: 600;
  color: var(--text);
}

.decision__action {
  color: var(--accent);
}

.decision__args {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.55;
  word-break: break-word;
}

.decision__result {
  margin: 0;
  color: var(--text);
  font-size: 11.5px;
  line-height: 1.5;
  word-break: break-word;
}

.decision.failed {
  border-color: color-mix(in srgb, var(--bad) 35%, var(--line));
  background: var(--bad-soft);
}

.decision.failed .decision__action,
.decision.failed .decision__result {
  color: var(--bad);
}

@media (max-width: 980px) {
  .columns {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 720px) {
  .head {
    flex-direction: column;
  }
}
</style>
