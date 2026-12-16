<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import {
  fetchLLMCalls,
  fetchLLMSessions,
  type LLMCallRecord,
  type LLMSessionRecord,
} from "../api";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import { formatShort } from "../time";

const sessions = ref<LLMSessionRecord[]>([]);
const calls = ref<LLMCallRecord[]>([]);
const selected = ref("");
const loading = ref(false);
const callsLoading = ref(false);
const error = ref<string | null>(null);
let timer: number | undefined;
let alive = true;
let sessionsInFlight = false;
let openSeq = 0;

async function loadSessions(silent = false) {
  if (sessionsInFlight) return;
  sessionsInFlight = true;
  if (!silent) {
    loading.value = true;
    error.value = null;
  }
  try {
    const body = await fetchLLMSessions(100);
    if (!alive) return;
    sessions.value = body.sessions;
    error.value = null;
    if (!selected.value && sessions.value.length) {
      await open(sessions.value[0].session_id, silent);
    } else if (selected.value) {
      await open(selected.value, true);
    }
  } catch (err) {
    if (alive) error.value = err instanceof Error ? err.message : "会话加载失败";
  } finally {
    sessionsInFlight = false;
    if (!silent) loading.value = false;
  }
}

async function open(sessionId: string, silent = false) {
  const seq = ++openSeq;
  selected.value = sessionId;
  if (!silent) callsLoading.value = true;
  try {
    const body = await fetchLLMCalls(sessionId, 200);
    if (!alive || seq !== openSeq || selected.value !== sessionId) return;
    calls.value = body.calls;
  } catch (err) {
    if (!alive || seq !== openSeq) return;
    error.value = err instanceof Error ? err.message : "调用加载失败";
  } finally {
    if (alive && seq === openSeq) callsLoading.value = false;
  }
}

onMounted(() => {
  void loadSessions(false);
  timer = window.setInterval(() => {
    if (!document.hidden) void loadSessions(true);
  }, 10000);
});

onBeforeUnmount(() => {
  alive = false;
  if (timer !== undefined) window.clearInterval(timer);
});
</script>

<template>
  <section class="calls">
    <header class="page-head">
      <div class="page-head__lead">
        <h2 class="page__title">模型调用</h2>
        <p class="page-sub">每次对话和模型调用的留痕 · {{ sessions.length }} 个会话</p>
      </div>
      <div class="page-head__actions">
        <button type="button" class="ghost" :disabled="loading" @click="loadSessions(false)">
          {{ loading ? "刷新中" : "刷新" }}
        </button>
      </div>
    </header>

    <ErrorBar v-if="error" :message="error" @retry="loadSessions(false)" />

    <div class="split">
      <aside class="pane pane--list" aria-label="调用会话">
        <div v-if="sessions.length" class="rows" role="list">
          <button
            v-for="session in sessions"
            :key="session.session_id"
            type="button"
            class="row"
            role="listitem"
            :class="{ 'is-selected': session.session_id === selected }"
            :aria-pressed="session.session_id === selected"
            @click="open(session.session_id)"
          >
            <span class="row__top">
              <span class="row__id mono">{{ session.session_id.slice(0, 18) }}</span>
              <span class="row__time mono">{{ formatShort(session.last_at, "", { unit: "seconds" }) }}</span>
            </span>
            <span class="row__meta">
              <span>{{ session.source || "chat" }}</span>
              <span>{{ session.calls }} 次</span>
              <span class="mono">{{ session.tokens }} tokens</span>
              <span>{{ session.actor || "匿名" }}</span>
            </span>
          </button>
        </div>
        <EmptyState
          v-else-if="!loading"
          title="还没有调用"
          description="Agent 或外部服务调用过模型之后，这里会出现每一次调用的留痕。"
        />
      </aside>

      <section class="pane pane--detail" aria-label="调用详情">
        <EmptyState v-if="!selected" title="未选择会话" description="从左侧选择一个会话查看调用。" />
        <template v-else>
          <header class="detail__head">
            <h3 class="mono">{{ selected }}</h3>
            <span class="muted">{{ calls.length }} 次调用</span>
          </header>
          <div class="detail__body">
            <article v-for="call in calls" :key="call.id" class="call">
              <div class="call__head">
                <span class="call__model mono">{{ call.model || "unknown" }}</span>
                <span class="tag">{{ call.source || "chat" }}</span>
                <span class="meta"><b class="mono">{{ call.latency_ms }}</b> ms</span>
                <span class="meta"><b class="mono">{{ call.prompt_tokens + call.completion_tokens }}</b> tokens</span>
                <span class="tag" :class="call.status === 'ok' ? 'tag--ok' : 'tag--bad'">{{ call.status }}</span>
                <span class="muted mono call__time">{{ formatShort(call.created_at, "", { unit: "seconds" }) }}</span>
              </div>
              <details>
                <summary>输入</summary>
                <pre>{{ call.prompt || "（空）" }}</pre>
              </details>
              <details>
                <summary>输出</summary>
                <pre>{{ call.response || call.error || "（空）" }}</pre>
              </details>
            </article>
            <p v-if="callsLoading" class="muted pad">加载中…</p>
          </div>
        </template>
      </section>
    </div>
  </section>
</template>

<style scoped>
.calls {
  min-width: 0;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}

.page-head__lead {
  min-width: 0;
}

.page__title {
  margin: 0;
  color: var(--text);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.35;
}

.page-sub {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.ghost {
  flex: 0 0 auto;
  padding: 6px 12px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 13px/1.4 var(--sans);
  white-space: nowrap;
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

.split {
  display: grid;
  grid-template-columns: minmax(240px, 320px) minmax(0, 1fr);
  gap: 14px;
  align-items: start;
}

@media (max-width: 900px) {
  .split {
    grid-template-columns: minmax(0, 1fr);
  }
}

.pane {
  min-width: 0;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  overflow: hidden;
}

.pane--detail {
  overflow: visible;
}

.pane :deep(.empty) {
  padding: 30px 16px;
  text-align: center;
}

.rows {
  display: flex;
  flex-direction: column;
}

.row {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  padding: 9px 14px;
  border: 0;
  border-top: 1px solid var(--line);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.row:first-child {
  border-top: 0;
}

.row:hover {
  background: var(--bg-sunken);
}

.row.is-selected {
  background: var(--accent-soft);
}

.row:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.row__top {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}

.row__id {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text);
  font-size: 12.5px;
  font-weight: 500;
}

.row__time {
  margin-left: auto;
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 11.5px;
}

.row__meta {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 10px;
  color: var(--muted);
  font-size: 12px;
}

.detail__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  padding: 11px 14px 9px;
  border-bottom: 1px solid var(--line);
}

.detail__head h3 {
  margin: 0;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text);
  font-size: 12.5px;
  font-weight: 600;
}

.detail__head .muted {
  flex: 0 0 auto;
  font-size: 11.5px;
}

.detail__body {
  padding: 4px 14px 12px;
}

.call {
  padding: 10px 0;
  border-top: 1px solid var(--line);
}

.call:first-child {
  border-top: 0;
}

.call__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 10px;
  color: var(--muted);
  font-size: 12px;
}

.call__model {
  color: var(--text);
  font-size: 12.5px;
  font-weight: 600;
}

.call__time {
  margin-left: auto;
  font-size: 11.5px;
}

.meta b {
  color: var(--text);
  font-weight: 600;
}

.tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.6;
  white-space: nowrap;
}

.tag::before {
  content: "";
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.85;
}

.tag--ok {
  background: var(--ok-soft);
  color: var(--ok);
}

.tag--bad {
  background: var(--bad-soft);
  color: var(--bad);
}

details {
  margin-top: 6px;
}

summary {
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
}

summary:hover {
  color: var(--text);
}

pre {
  max-height: 260px;
  margin: 6px 0 0;
  padding: 8px 10px;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--bg-sunken);
  color: var(--text);
  font-family: var(--mono);
  font-size: 11.5px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
}

.pad {
  padding: 10px 0;
  margin: 0;
  font-size: 13px;
}

.mono {
  font-family: var(--mono);
  font-variant-numeric: tabular-nums;
}
</style>
