<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { ApiError, isNotFound } from "../api";
import {
  fetchAgentReports,
  fetchAgentState,
  fetchAgentThreadMessages,
  fetchAgentThreads,
  fetchAgentWorks,
  sendAgentChat,
  type AgentReport,
  type AgentState,
  type AgentWork,
} from "../coreApi";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import StateBar from "../components/StateBar.vue";
import StatusTag from "../components/StatusTag.vue";
import { reportKindLabel, workStatusLabel, workTone } from "../labels";
import { useConsoleStore } from "../store";
import { formatShort } from "../time";

interface ChatMessage {
  role: string;
  content: string;
  created_at?: number;
}

const SUGGESTIONS = [
  "现在有哪些工作项，各在什么状态？",
  "有什么方案或提交在等我决定？",
  "把最近卡住的工作项情况汇报给我",
];

const store = useConsoleStore();
const canChat = computed(() => store.can("agent.chat"));

const state = ref<AgentState | null>(null);
const unavailable = ref(false);
const openReports = ref<AgentReport[]>([]);
const works = ref<AgentWork[]>([]);
const messages = ref<ChatMessage[]>([]);
const draft = ref("");
const pending = ref(false);
const loading = ref(true);
const error = ref<string | null>(null);
const notice = ref<string | null>(null);
const scroller = ref<HTMLElement | null>(null);

let alive = true;
let threadSeq = 0;
let primaryThreadId = "";
let pollTimer: number | undefined;
let railTimer: number | undefined;

function stopReplyPoll() {
  if (pollTimer !== undefined) {
    window.clearTimeout(pollTimer);
    pollTimer = undefined;
  }
}

async function scrollBottom() {
  await nextTick();
  if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight;
}

async function loadRail() {
  try {
    const [stateBody, reportBody, workBody] = await Promise.all([
      fetchAgentState(),
      fetchAgentReports(),
      fetchAgentWorks({ limit: 6 }),
    ]);
    if (!alive) return;
    state.value = stateBody;
    openReports.value = reportBody.reports;
    works.value = workBody.works;
    unavailable.value = false;
  } catch (err) {
    if (!alive) return;
    if (isNotFound(err)) unavailable.value = true;
  }
}

async function findPrimaryThread(): Promise<string> {
  if (primaryThreadId) return primaryThreadId;
  const body = await fetchAgentThreads(50);
  const primary = body.threads.find(
    (item) => item.channel === "console" && item.external_key === "primary",
  );
  primaryThreadId = primary?.id ?? "";
  return primaryThreadId;
}

function toMessages(items: { role: string; content: string; created_at: number }[]): ChatMessage[] {
  return items.map((item) => ({
    role: item.role,
    content: item.content,
    created_at: item.created_at,
  }));
}

async function loadThread() {
  const seq = ++threadSeq;
  try {
    const threadId = await findPrimaryThread();
    if (!alive || seq !== threadSeq) return;
    if (!threadId) {
      messages.value = [];
      return;
    }
    const history = await fetchAgentThreadMessages(threadId, 200);
    if (!alive || seq !== threadSeq) return;
    messages.value = toMessages(history.messages);
    await scrollBottom();
  } catch (err) {
    if (!alive) return;
    if (isNotFound(err)) unavailable.value = true;
  } finally {
    if (alive && seq === threadSeq) loading.value = false;
  }
}

async function pollForReply() {
  const started = Date.now();
  const tick = async () => {
    if (!alive) return;
    if (Date.now() - started > 150000) {
      pollTimer = undefined;
      notice.value = "还没等到回复，稍后可以点“刷新”再看。";
      return;
    }
    if (document.hidden) {
      pollTimer = window.setTimeout(() => void tick(), 5000);
      return;
    }
    try {
      const threadId = await findPrimaryThread();
      if (threadId) {
        const latest = await fetchAgentThreadMessages(threadId, 1);
        const last = latest.messages[latest.messages.length - 1];
        if (last && last.role === "assistant") {
          await loadThread();
          notice.value = null;
          pollTimer = undefined;
          return;
        }
      }
    } catch {
      // keep polling; a transient failure should not hide the reply
    }
    pollTimer = window.setTimeout(() => void tick(), 5000);
  };
  pollTimer = window.setTimeout(() => void tick(), 4000);
}

async function send(text?: string) {
  const message = (text ?? draft.value).trim();
  if (!message || pending.value || !canChat.value) return;
  error.value = null;
  notice.value = null;
  stopReplyPoll();
  messages.value.push({ role: "user", content: message });
  draft.value = "";
  pending.value = true;
  await scrollBottom();
  try {
    const result = await sendAgentChat(message, "primary");
    if (!alive) return;
    primaryThreadId = result.thread_id || primaryThreadId;
    await loadThread();
    if (!result.reply && alive) {
      notice.value = "Router 处理了这条消息，但没有留下文字回复；可以到「工作项」或「流水」看它做了什么。";
    }
    void loadRail();
  } catch (err) {
    if (!alive) return;
    if (err instanceof ApiError && err.status === 503) {
      notice.value = "Router 还在处理这条消息，回复稍后会自动出现在对话里。";
      void pollForReply();
    } else if (isNotFound(err)) {
      unavailable.value = true;
    } else {
      error.value = err instanceof Error && err.message ? err.message : "发送失败";
    }
  } finally {
    if (alive) {
      pending.value = false;
      await scrollBottom();
    }
  }
}

function refresh() {
  error.value = null;
  notice.value = null;
  loading.value = messages.value.length === 0;
  void loadRail();
  void loadThread();
}

onMounted(() => {
  void loadRail();
  if (canChat.value) void loadThread();
  else loading.value = false;
  railTimer = window.setInterval(() => {
    if (!document.hidden) void loadRail();
  }, 8000);
});

onBeforeUnmount(() => {
  alive = false;
  stopReplyPoll();
  if (railTimer !== undefined) window.clearInterval(railTimer);
});
</script>

<template>
  <section v-if="unavailable" class="page">
    <div class="notice-card">
      <h3>控制面未就绪</h3>
      <p>读取超级代理状态失败：控制面可能正在重启，稍后刷新即可。</p>
    </div>
  </section>

  <section v-else class="page chat-page">
    <div class="chat-main">
      <header class="page-head">
        <div>
          <h1>超级代理</h1>
          <p class="page-sub">
            Router 是你的经理：接活、拆活、审方案、向上汇报；员工在隔离的 worktree 里干活，
            方案与提交都要等你点头。
          </p>
        </div>
        <div class="page-head__side">
          <button type="button" class="btn" :disabled="loading" @click="refresh">
            {{ loading ? "读取中" : "刷新" }}
          </button>
        </div>
      </header>

      <div v-if="!canChat" class="card">
        <EmptyState
          title="没有对话权限"
          description="与超级代理对话只对管理员及以上开放（agent.chat）。工作项与待决定的方案仍然可以查看。"
        >
          <router-link to="/works" class="btn btn--sm">去工作项 →</router-link>
        </EmptyState>
      </div>

      <template v-else>
        <div ref="scroller" class="chat-body">
          <div class="chat-thread">
            <div v-if="!messages.length && !loading" class="welcome">
              <div class="welcome__mark" aria-hidden="true">
                <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M4 6.5h16a1.5 1.5 0 0 1 1.5 1.5v7.5A1.5 1.5 0 0 1 20 17h-7.5L8 20.5V17H4a1.5 1.5 0 0 1-1.5-1.5V8A1.5 1.5 0 0 1 4 6.5z" />
                  <path d="M8 10.5h8M8 13.5h5" />
                </svg>
              </div>
              <h2>有什么要交给超级代理的？</h2>
              <p>说清要做什么、怎么算做完。复杂的事它会先出方案等你批准，再让员工动手。</p>
              <div class="welcome__suggestions">
                <button v-for="item in SUGGESTIONS" :key="item" type="button" @click="send(item)">
                  {{ item }}
                </button>
              </div>
            </div>

            <article
              v-for="(message, index) in messages"
              :key="index"
              class="bubble"
              :class="message.role === 'user' ? 'bubble--user' : 'bubble--agent'"
            >
              <div v-if="message.role !== 'user'" class="bubble__avatar" aria-hidden="true">雁</div>
              <div class="bubble__body">
                <div class="bubble__meta">
                  <span>{{ message.role === "user" ? "你" : "超级代理 Router" }}</span>
                  <span v-if="message.created_at" class="mono">
                    {{ formatShort(message.created_at, "", { blankZero: true, unit: "seconds" }) }}
                  </span>
                </div>
                <div class="bubble__text">{{ message.content }}</div>
              </div>
            </article>

            <article v-if="pending" class="bubble bubble--agent">
              <div class="bubble__avatar" aria-hidden="true">雁</div>
              <div class="bubble__body">
                <div class="bubble__meta"><span>超级代理 Router</span></div>
                <div class="typing" aria-label="正在处理"><i></i><i></i><i></i></div>
              </div>
            </article>
          </div>
        </div>

        <p v-if="notice" class="callout callout--warn" role="status">{{ notice }}</p>
        <ErrorBar v-if="error" :message="error" @retry="refresh" />

        <form class="composer" @submit.prevent="send()">
          <textarea
            v-model="draft"
            rows="2"
            placeholder="例如：帮我做一个先分析再实施的功能… / 现在有哪些方案等我决定？"
            :disabled="pending"
            @keydown.enter.exact.prevent="send()"
          ></textarea>
          <div class="composer__bar">
            <span class="composer__hint">Enter 发送 · Shift+Enter 换行 · 方案与提交始终由你验收</span>
            <button class="btn btn--primary" type="submit" :disabled="pending || !draft.trim()">
              {{ pending ? "处理中" : "发送" }}
            </button>
          </div>
        </form>
      </template>
    </div>

    <aside class="chat-rail" aria-label="工作台概览">
      <section class="rail-card card">
        <h3>核心状态</h3>
        <StateBar :state="state" />
      </section>

      <section class="rail-card card">
        <header class="rail-card__head">
          <h3>等你决定</h3>
          <span class="chip" :class="{ 'chip--accent': openReports.length > 0 }">
            {{ openReports.length }}
          </span>
        </header>
        <ul v-if="openReports.length" class="rail-list">
          <li v-for="report in openReports" :key="report.id">
            <router-link
              v-if="report.work_code"
              :to="`/works/${encodeURIComponent(report.work_code)}`"
              class="rail-item"
            >
              <span class="rail-item__top">
                <span class="rail-item__code mono">{{ report.work_code }}</span>
                <span class="rail-item__kind">{{ reportKindLabel(report.kind) }}</span>
              </span>
              <span class="rail-item__title">{{ report.summary }}</span>
            </router-link>
          </li>
        </ul>
        <p v-else class="rail-empty">没有等你决定的事。</p>
      </section>

      <section class="rail-card card">
        <header class="rail-card__head">
          <h3>工作项</h3>
          <router-link to="/works" class="btn--link">全部 →</router-link>
        </header>
        <ul v-if="works.length" class="rail-list">
          <li v-for="work in works" :key="work.id">
            <router-link :to="`/works/${encodeURIComponent(work.code)}`" class="rail-item">
              <span class="rail-item__top">
                <span class="rail-item__code mono">{{ work.code }}</span>
                <StatusTag :status="work.status" :label="workStatusLabel(work.status)" :tone="workTone(work.status)" />
              </span>
              <span class="rail-item__title">{{ work.title }}</span>
            </router-link>
          </li>
        </ul>
        <p v-else class="rail-empty">还没有工作项。说一句就会登记一个。</p>
      </section>
    </aside>
  </section>
</template>

<style scoped>
.chat-page {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 300px;
  gap: 20px;
  align-items: start;
  height: calc(100vh - 44px);
  min-height: 520px;
  max-width: 1320px;
}

.chat-main {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  min-height: 0;
  height: 100%;
}

.chat-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
  padding: 4px 2px 8px;
}

.chat-thread {
  max-width: 860px;
  margin: 0 auto;
}

.welcome {
  max-width: 560px;
  margin: 9vh auto 0;
  text-align: center;
}

.welcome__mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 46px;
  height: 46px;
  margin-bottom: 14px;
  border-radius: 14px;
  background: var(--accent-soft);
  color: var(--accent);
}

.welcome h2 {
  margin: 0 0 8px;
  color: var(--text);
  font-size: 19px;
  font-weight: 650;
}

.welcome p {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.65;
}

.welcome__suggestions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin-top: 18px;
}

.welcome__suggestions button {
  padding: 5px 14px;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 12.5px/1.5 var(--sans);
  cursor: pointer;
  transition: border-color 0.12s ease, color 0.12s ease;
}

.welcome__suggestions button:hover,
.welcome__suggestions button:focus-visible {
  border-color: var(--accent);
  color: var(--accent);
}

.bubble {
  display: flex;
  gap: 10px;
  margin: 0 0 14px;
}

.bubble--user {
  justify-content: flex-end;
}

.bubble__avatar {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  margin-top: 2px;
  border-radius: 8px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 12px;
  font-weight: 700;
}

.bubble__body {
  min-width: 0;
  max-width: 100%;
}

.bubble--agent .bubble__body {
  flex: 1 1 auto;
  padding: 11px 14px;
  border: 1px solid var(--line);
  border-radius: 4px 12px 12px 12px;
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.bubble--user .bubble__body {
  max-width: min(640px, 86%);
  padding: 10px 14px;
  border-radius: 12px 4px 12px 12px;
  background: var(--accent);
  color: #fff;
}

.bubble__meta {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 4px;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.4;
}

.bubble--user .bubble__meta {
  color: rgba(255, 255, 255, 0.75);
}

.bubble__meta .mono {
  font-size: 11px;
}

.bubble__text {
  color: var(--text);
  font-size: 13.5px;
  line-height: 1.68;
  white-space: pre-wrap;
  word-break: break-word;
}

.bubble--user .bubble__text {
  color: #fff;
}

.typing {
  display: inline-flex;
  gap: 4px;
  padding: 4px 0;
}

.typing i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--muted);
  animation: typing 1.2s infinite ease-in-out;
}

.typing i:nth-child(2) {
  animation-delay: 0.15s;
}

.typing i:nth-child(3) {
  animation-delay: 0.3s;
}

@keyframes typing {
  0%,
  70%,
  100% {
    opacity: 0.25;
    transform: translateY(0);
  }
  35% {
    opacity: 1;
    transform: translateY(-3px);
  }
}

.composer {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  padding: 10px 12px 9px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  transition: border-color 0.12s ease, box-shadow 0.12s ease;
}

.composer:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.composer textarea {
  width: 100%;
  min-height: 50px;
  resize: vertical;
  padding: 2px;
  border: none;
  background: transparent;
  color: var(--text);
  font: 13.5px/1.6 var(--sans);
}

.composer textarea::placeholder {
  color: var(--faint);
}

.composer textarea:focus {
  outline: none;
}

.composer__bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.composer__hint {
  color: var(--faint);
  font-size: 11.5px;
  line-height: 1.4;
}

.chat-rail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
  max-height: 100%;
  overflow: auto;
}

.rail-card {
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 13px 14px;
}

.rail-card h3 {
  margin: 0;
  color: var(--text);
  font-size: 13px;
  font-weight: 650;
}

.rail-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.rail-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.rail-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 7px 8px;
  border-radius: var(--radius-sm);
  color: inherit;
  text-decoration: none;
  transition: background 0.12s ease;
}

.rail-item:hover {
  background: var(--bg-sunken);
  text-decoration: none;
}

.rail-item__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.rail-item__code {
  color: var(--muted);
  font-size: 11.5px;
}

.rail-item__kind {
  color: var(--accent);
  font-size: 11.5px;
  font-weight: 600;
}

.rail-item__title {
  overflow: hidden;
  color: var(--text);
  font-size: 12.5px;
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.rail-empty {
  margin: 0;
  color: var(--muted);
  font-size: 12.5px;
}

@media (max-width: 1040px) {
  .chat-page {
    grid-template-columns: 1fr;
    height: auto;
    min-height: 0;
  }

  .chat-body {
    max-height: 56vh;
  }
}
</style>
