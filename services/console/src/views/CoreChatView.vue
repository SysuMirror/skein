<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { ApiError } from "../api";
import {
  fetchAgentState,
  fetchAgentThreadMessages,
  fetchAgentThreads,
  sendAgentChat,
  type AgentState,
} from "../coreApi";
import CoreStateBar from "../components/CoreStateBar.vue";
import ErrorBar from "../components/ErrorBar.vue";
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
const canChat = computed(() => store.can("router.chat"));

const state = ref<AgentState | null>(null);
const unavailable = ref(false);
const messages = ref<ChatMessage[]>([]);
const draft = ref("");
const pending = ref(false);
const loading = ref(true);
const error = ref<string | null>(null);
const notice = ref<string | null>(null);
const scroller = ref<HTMLElement | null>(null);

let alive = true;
let threadSeq = 0;
let stateTimer: number | undefined;
let pollTimer: number | undefined;

function stopPoll() {
  if (pollTimer !== undefined) {
    window.clearTimeout(pollTimer);
    pollTimer = undefined;
  }
}

async function scrollBottom() {
  await nextTick();
  if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight;
}

function isGone(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404;
}

async function loadState() {
  try {
    state.value = await fetchAgentState();
    unavailable.value = false;
  } catch (err) {
    if (isGone(err)) {
      unavailable.value = true;
      state.value = null;
    }
  }
}

async function findPrimaryThread(): Promise<string> {
  const body = await fetchAgentThreads(50);
  const primary = body.threads.find(
    (item) => item.channel === "console" && item.external_key === "primary",
  );
  return primary?.id ?? "";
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
    messages.value = history.messages.map((item) => ({
      role: item.role,
      content: item.content,
      created_at: item.created_at,
    }));
    await scrollBottom();
  } catch (err) {
    if (!alive) return;
    if (isGone(err)) unavailable.value = true;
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
      notice.value = "还没等到回复，稍后可以点“刷新对话”再看。";
      return;
    }
    try {
      const threadId = await findPrimaryThread();
      if (threadId) {
        const history = await fetchAgentThreadMessages(threadId, 200);
        const last = history.messages[history.messages.length - 1];
        if (last && last.role === "assistant") {
          messages.value = history.messages.map((item) => ({
            role: item.role,
            content: item.content,
            created_at: item.created_at,
          }));
          notice.value = null;
          pollTimer = undefined;
          await scrollBottom();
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
  stopPoll();
  messages.value.push({ role: "user", content: message });
  draft.value = "";
  pending.value = true;
  await scrollBottom();
  try {
    const result = await sendAgentChat(message, "primary");
    if (!alive) return;
    await loadThread();
    if (!result.reply && alive) {
      notice.value = "Router 处理了这条消息，但没有留下文字回复；可以到「工作项」或「流水」看它做了什么。";
    }
  } catch (err) {
    if (!alive) return;
    if (err instanceof ApiError && err.status === 503) {
      notice.value = "Router 还在处理这条消息，回复稍后会自动出现在对话里。";
      void pollForReply();
    } else if (isGone(err)) {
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
  void loadState();
  void loadThread();
}

onMounted(() => {
  void loadState();
  if (canChat.value) void loadThread();
  else loading.value = false;
  stateTimer = window.setInterval(() => void loadState(), 8000);
});

onBeforeUnmount(() => {
  alive = false;
  stopPoll();
  if (stateTimer !== undefined) window.clearInterval(stateTimer);
});
</script>

<template>
  <section v-if="unavailable" class="core-notice">
    <div class="notice">
      <h3>超级代理核心未启用</h3>
      <p>
        当前控制面没有挂载 <span class="mono">/internal/agent</span>。部署方在环境里设置
        <span class="mono">SKEIN_AGENT=1</span>（并配置模型网关）后，这里会出现对话、工作项与验收。
      </p>
      <p class="muted">工单与运行页面属于旧核心，不受影响。</p>
    </div>
  </section>

  <section v-else class="core-chat">
    <header class="chat-head">
      <div>
        <h2>超级代理</h2>
        <p class="muted">
          Router 是经理：接活、拆活、审方案、向上汇报；员工在隔离的 worktree 里干活，
          方案与提交都要等你点头。
        </p>
      </div>
      <button type="button" class="ghost" :disabled="loading" @click="refresh">
        {{ loading ? "读取中" : "刷新对话" }}
      </button>
    </header>

    <core-state-bar :state="state" />

    <div v-if="!canChat" class="core-notice">
      <div class="notice">
        <h3>没有对话权限</h3>
        <p>与超级代理对话只对管理员及以上开放（<span class="mono">router.chat</span>）。</p>
        <p class="muted">
          工作项与待决定的方案仍然可以查看：<router-link to="/core/works">去工作项 →</router-link>
        </p>
      </div>
    </div>

    <template v-else>
      <div ref="scroller" class="chat-body">
        <div class="chat-thread">
          <div v-if="!messages.length && !loading" class="welcome">
            <h3>有什么要交给超级代理的？</h3>
            <p class="welcome__sub">
              说清要做什么、怎么算做完。复杂的事它会先出方案等你批准，再让员工动手。
            </p>
            <div class="welcome__suggestions">
              <button
                v-for="item in SUGGESTIONS"
                :key="item"
                type="button"
                @click="send(item)"
              >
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
            <div class="bubble__meta">
              <span>{{ message.role === "user" ? "你" : "超级代理 Router" }}</span>
              <span v-if="message.created_at" class="mono">
                {{ formatShort(message.created_at, "", { blankZero: true, unit: "seconds" }) }}
              </span>
            </div>
            <div class="bubble__text">{{ message.content }}</div>
          </article>

          <article v-if="pending" class="bubble bubble--agent">
            <div class="bubble__meta"><span>超级代理 Router</span></div>
            <div class="bubble__text muted">正在处理…</div>
          </article>
        </div>
      </div>

      <p v-if="notice" class="notice-line" role="status">{{ notice }}</p>
      <error-bar v-if="error" :message="error" @retry="refresh" />

      <form class="compose" @submit.prevent="send()">
        <textarea
          v-model="draft"
          rows="2"
          placeholder="例如：帮我做一个先分析再实施的功能… / 现在有哪些方案等我决定？"
          :disabled="pending"
          @keydown.enter.exact.prevent="send()"
        ></textarea>
        <div class="compose__bar">
          <span class="compose__hint">
            Enter 发送 · Shift+Enter 换行 · 方案与提交始终由你验收
          </span>
          <button class="compose__send" type="submit" :disabled="pending || !draft.trim()">
            {{ pending ? "处理中" : "发送" }}
          </button>
        </div>
      </form>
    </template>
  </section>
</template>

<style scoped>
.core-chat {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-width: 1000px;
  height: calc(100vh - 130px);
  min-height: 480px;
  margin: 0 auto;
}

.chat-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.chat-head h2 {
  margin: 0;
  color: var(--text);
  font-family: var(--serif);
  font-size: 24px;
  font-weight: 600;
  line-height: 1.35;
}

.chat-head p {
  margin: 6px 0 0;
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

.ghost:disabled {
  opacity: 0.45;
  cursor: default;
}

.chat-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
  padding: 4px 2px 8px;
}

.chat-thread {
  max-width: 100%;
  margin: 0 auto;
}

.welcome {
  max-width: 560px;
  margin: 10vh auto 0;
  text-align: center;
}

.welcome h3 {
  margin: 0 0 8px;
  color: var(--text);
  font-size: 20px;
  font-weight: 600;
}

.welcome__sub {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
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
}

.welcome__suggestions button:hover,
.welcome__suggestions button:focus-visible {
  border-color: var(--accent);
  color: var(--accent);
}

.bubble {
  max-width: 100%;
  margin: 0 0 12px;
  padding: 11px 14px;
  border-radius: var(--radius);
}

.bubble--agent {
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  box-shadow: var(--shadow-1);
}

.bubble--user {
  width: fit-content;
  max-width: min(640px, 86%);
  margin-left: auto;
  background: var(--accent-soft);
}

.bubble__meta {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 5px;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.4;
}

.bubble__meta .mono {
  font-size: 11.5px;
}

.bubble__text {
  color: var(--text);
  font-size: 13.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.notice-line {
  margin: 0;
  padding: 7px 10px;
  border-radius: var(--radius-sm);
  background: var(--warn-soft);
  color: var(--warn);
  font-size: 12.5px;
  line-height: 1.5;
}

.compose {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  padding: 10px 12px 8px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.compose:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.compose textarea {
  width: 100%;
  min-height: 52px;
  resize: vertical;
  padding: 2px;
  border: none;
  background: transparent;
  color: var(--text);
  font: 13.5px/1.6 var(--sans);
}

.compose textarea::placeholder {
  color: var(--muted);
}

.compose textarea:focus {
  outline: none;
}

.compose__bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.compose__hint {
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.4;
}

.compose__send {
  flex: 0 0 auto;
  min-width: 68px;
  padding: 6px 16px;
  border: 1px solid var(--accent);
  border-radius: var(--radius-sm);
  background: var(--accent);
  color: #fff;
  font: 500 13px/1.4 var(--sans);
  cursor: pointer;
}

.compose__send:hover:not(:disabled) {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
}

.compose__send:disabled {
  opacity: 0.45;
  cursor: default;
}

.core-notice {
  max-width: 1000px;
  margin: 0 auto;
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
  margin: 0 0 8px;
  color: var(--text);
  font-size: 13px;
  line-height: 1.7;
}

.notice p:last-child {
  margin-bottom: 0;
}

.notice a {
  color: var(--accent);
}

@media (max-width: 720px) {
  .core-chat {
    height: auto;
    min-height: 0;
  }

  .chat-body {
    max-height: 56vh;
  }

  .chat-head {
    flex-direction: column;
  }
}
</style>
