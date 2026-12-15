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
    <header class="calls__head">
      <div>
        <h2>模型调用</h2>
        <p class="calls__sub">
          每次对话和模型调用 · {{ sessions.length }} 个会话
        </p>
      </div>
      <button type="button" class="ghost" :disabled="loading" @click="loadSessions(false)">
        {{ loading ? "刷新中" : "刷新" }}
      </button>
    </header>

    <ErrorBar v-if="error" :message="error" @retry="loadSessions(false)" />

    <div class="calls__split">
      <aside class="calls__sessions">
        <button
          v-for="session in sessions"
          :key="session.session_id"
          type="button"
          class="session"
          :class="{ 'session--active': session.session_id === selected }"
          @click="open(session.session_id)"
        >
          <span class="session__id mono">{{ session.session_id.slice(0, 18) }}</span>
          <span class="session__count">
            {{ session.source || "chat" }} · {{ session.calls }} 次 · {{ session.tokens }} tokens
          </span>
          <span class="session__time mono">
            {{ session.actor || "匿名" }} · {{ formatShort(session.last_at, "", { unit: "seconds" }) }}
          </span>
        </button>
        <EmptyState
          v-if="!sessions.length && !loading"
          title="还没有调用"
          description="Agent 或外部服务调用过模型之后，这里会出现每一次调用的留痕。"
        />
      </aside>

      <div class="calls__detail">
        <div v-if="!selected" class="calls__hint">选择左侧会话</div>
        <template v-else>
          <p class="calls__hint mono">{{ selected }} · {{ calls.length }} 次调用</p>
          <article v-for="call in calls" :key="call.id" class="call">
            <div class="call__head">
              <span class="mono">{{ call.model || "unknown" }}</span>
              <span class="tag">{{ call.source || "chat" }}</span>
              <span class="meta"><span class="meta__n">{{ call.latency_ms }}</span>ms</span>
              <span class="meta"><span class="meta__n">{{ call.prompt_tokens + call.completion_tokens }}</span> tokens</span>
              <span class="tag" :class="call.status === 'ok' ? 'tag--ok' : 'tag--bad'">
                {{ call.status }}
              </span>
              <span class="muted">{{ formatShort(call.created_at, "", { unit: "seconds" }) }}</span>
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
          <p v-if="callsLoading" class="calls__hint">加载中…</p>
        </template>
      </div>
    </div>
  </section>
</template>

<style scoped>
.calls {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.calls__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.calls__head h2 {
  margin: 0;
  color: var(--text);
  font-family: var(--serif);
  font-size: 24px;
  font-weight: 600;
  letter-spacing: 0;
  line-height: 1.35;
}

.calls__sub {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.ghost {
  flex: 0 0 auto;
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

.ghost:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.ghost:disabled {
  opacity: 0.45;
  cursor: default;
}

.calls__split {
  display: grid;
  grid-template-columns: minmax(240px, 340px) minmax(0, 1fr);
  gap: 16px;
  min-height: 60vh;
}

.calls__sessions {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 72vh;
  overflow: auto;
  padding-right: 4px;
}

.calls :deep(.empty) {
  padding: 28px 16px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  text-align: center;
}

.session {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  color: var(--text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.session:hover {
  background: var(--bg-sunken);
}

.session:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.session--active,
.session--active:hover {
  background: var(--accent-soft);
  border-color: transparent;
  box-shadow: none;
}

.session__id {
  overflow: hidden;
  color: var(--text);
  font-size: 13px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.session__count {
  color: var(--text);
  font-size: 12.5px;
  line-height: 1.5;
}

.session__time {
  color: var(--muted);
  font-size: 12px;
}

.calls__detail {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  max-height: 72vh;
  overflow: auto;
  padding-right: 4px;
}

.calls__hint {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}

.call {
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.call__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  color: var(--muted);
  font-size: 12px;
}

.call__head > .mono {
  color: var(--text);
  font-size: 12px;
  font-weight: 600;
}

.meta__n {
  color: var(--text);
  font-weight: 600;
}

.tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 9px;
  border: none;
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
  white-space: nowrap;
}

.tag::before {
  content: "";
  width: 6px;
  height: 6px;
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
  margin-top: 8px;
}

summary {
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
}

summary:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

pre {
  max-height: 260px;
  margin: 6px 0 0;
  padding: 10px;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--bg-sunken);
  color: var(--text);
  font-family: var(--mono);
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
}

@media (max-width: 900px) {
  .calls__head {
    flex-wrap: wrap;
  }

  .calls__split {
    grid-template-columns: 1fr;
  }

  .calls__sessions {
    max-height: 32vh;
  }

  .calls__detail {
    max-height: none;
  }
}
</style>
