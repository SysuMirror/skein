<script setup lang="ts">
import { nextTick, onMounted, ref } from "vue";
import {
  fetchRouterState,
  fetchRouterThread,
  sendRouterMessage,
  setRouterPaused,
  type RouterMessageRecord,
  type RouterState,
} from "../api";
import ErrorBar from "../components/ErrorBar.vue";
import { useConsoleStore } from "../store";

const SESSION = "primary";
const SUGGESTIONS = [
  "现在有什么要我处理？",
  "哪张单卡住了？",
  "节点都在吗？",
  "把最老的一张 staged 工单派给可用的仓库目标",
];

const store = useConsoleStore();
const messages = ref<RouterMessageRecord[]>([]);
const draft = ref("");
const loading = ref(false);
const error = ref<string | null>(null);
const scroller = ref<HTMLElement | null>(null);
const routerState = ref<RouterState | null>(null);
const pauseBusy = ref(false);

async function loadState() {
  try {
    routerState.value = await fetchRouterState();
  } catch {
    routerState.value = null;
  }
}

async function togglePause() {
  if (!routerState.value || pauseBusy.value) return;
  pauseBusy.value = true;
  try {
    routerState.value = await setRouterPaused(!routerState.value.paused);
  } catch (err) {
    error.value = err instanceof Error ? err.message : "无法切换自动派工";
  } finally {
    pauseBusy.value = false;
  }
}

function stamp(value?: number): string {
  if (!value) return "";
  const date = new Date(value * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(
    date.getMinutes(),
  )}`;
}

async function scrollBottom() {
  await nextTick();
  if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight;
}

async function loadThread() {
  try {
    const body = await fetchRouterThread(SESSION);
    messages.value = body.messages;
    await scrollBottom();
  } catch {
    messages.value = [];
  }
}

async function send(text?: string) {
  const message = (text ?? draft.value).trim();
  if (!message || loading.value) return;
  error.value = null;
  messages.value.push({ role: "user", content: message });
  draft.value = "";
  loading.value = true;
  await scrollBottom();
  try {
    const body = await sendRouterMessage(message, SESSION);
    messages.value.push({ role: "assistant", content: body.reply });
  } catch (err) {
    error.value = err instanceof Error ? err.message : "Router 调用失败";
    messages.value.push({
      role: "assistant",
      content: "这次没连上模型或控制面，稍后再试。",
    });
  } finally {
    loading.value = false;
    await scrollBottom();
  }
}

onMounted(() => {
  void loadThread();
  void loadState();
});
</script>

<template>
  <section v-if="!store.can('router.chat')" class="agent">
    <header class="agent__head">
      <div>
        <h2>雁阵 Router</h2>
        <p class="agent__sub">
          当前账号没有使用 Router 的权限：Router 以你的名义查询和操作，只对管理员开放。
        </p>
      </div>
    </header>
  </section>
  <section v-else class="agent">
    <header class="agent__head">
      <div>
        <h2>雁阵 Router</h2>
        <p class="agent__sub">
          一个连续的 Agent：查工单、节点、运行和模型调用；派工/取消只在明确要求时执行。
        </p>
      </div>
      <div v-if="routerState" class="router-state">
        <span class="router-state__label">
          <span
            class="router-state__dot"
            :class="{ 'is-paused': routerState.paused || routerState.mode === 'off' }"
            aria-hidden="true"
          ></span>
          自动派工
          {{ routerState.mode === "off" ? "未启用" : routerState.paused ? "已暂停" : "运行中" }}
        </span>
        <span class="router-state__meta mono">
          在途 {{ routerState.active_dispatches }}/{{ routerState.max_active || "∞" }}
        </span>
        <span v-if="routerState.blocked?.reason" class="router-state__blocked">
          {{ routerState.blocked.reason === "active_cap" ? "全局并发已满" : "来源日预算已满" }}
        </span>
        <button
          v-if="store.can('router.chat')"
          type="button"
          class="router-state__toggle"
          :disabled="pauseBusy || routerState.mode === 'off'"
          @click="togglePause"
        >
          {{ routerState.paused ? "恢复" : "暂停" }}
        </button>
      </div>
    </header>

    <ErrorBar v-if="error" :message="error" @retry="() => send()" />

    <div ref="scroller" class="agent__body">
      <div v-if="!messages.length" class="agent__welcome">
        <p class="agent__eyebrow">控制台</p>
        <h3>今天要处理什么？</h3>
        <p class="muted">
          我只读雁阵的真实状态；不会自动合入、不会自动验收、不会删资源。
        </p>
        <div class="agent__suggestions">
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
          {{ message.role === "user" ? "你" : "雁阵 Router" }}
          <span v-if="message.created_at">{{ stamp(message.created_at) }}</span>
        </div>
        <div class="bubble__text">{{ message.content }}</div>
      </article>

      <article v-if="loading" class="bubble bubble--agent">
        <div class="bubble__meta">雁阵 Router</div>
        <div class="bubble__text muted">查一下…</div>
      </article>
    </div>

    <form class="agent__compose" @submit.prevent="send()">
      <textarea
        v-model="draft"
        rows="2"
        placeholder="例如：现在哪张单卡住了？ / 把 SK-xxxx 派给 app"
        :disabled="loading"
        @keydown.enter.exact.prevent="send()"
      ></textarea>
      <button type="submit" :disabled="loading || !draft.trim()">
        {{ loading ? "处理中" : "发送" }}
      </button>
    </form>
  </section>
</template>

<style scoped>
.agent {
  display: flex;
  flex-direction: column;
  gap: 14px;
  height: calc(100vh - 190px);
  min-height: 420px;
}

.agent__head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
}

.agent__head h2 {
  margin: 0;
  color: var(--text);
  font-size: 18px;
  letter-spacing: 0.12em;
}

.agent__sub {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 12px;
}

.router-state {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 8px 12px;
  font-size: 11px;
  color: var(--muted);
}

.router-state__label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
}

.router-state__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ok);
  box-shadow: 0 0 8px var(--ok);
}

.router-state__dot.is-paused {
  background: var(--warn);
  box-shadow: 0 0 8px var(--warn);
}

.router-state__meta {
  color: var(--muted);
}

.router-state__blocked {
  color: var(--warn);
}

.router-state__toggle {
  padding: 4px 9px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}

.router-state__toggle:hover:not(:disabled) {
  border-color: var(--cyan);
  color: var(--cyan);
}

.router-state__toggle:disabled {
  opacity: 0.4;
  cursor: default;
}

.agent__body {
  flex: 1;
  overflow: auto;
  padding: 18px 16px;
  border: 1px solid var(--line);
  background: linear-gradient(180deg, rgba(10, 16, 36, 0.9), rgba(4, 6, 14, 0.95));
}

.agent__welcome {
  max-width: 560px;
  margin: 6vh auto 0;
  text-align: center;
}

.agent__eyebrow {
  margin: 0 0 6px;
  color: var(--accent);
  font-size: 11px;
  letter-spacing: 0.28em;
  text-transform: uppercase;
}

.agent__welcome h3 {
  margin: 0 0 8px;
  color: var(--text);
  font-size: 22px;
  font-weight: 500;
}

.agent__suggestions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin-top: 18px;
}

.agent__suggestions button {
  padding: 7px 12px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
}

.agent__suggestions button:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.bubble {
  max-width: min(720px, 86%);
  margin: 0 0 14px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  background: rgba(10, 16, 36, 0.72);
}

.bubble--user {
  margin-left: auto;
  border-color: rgba(79, 216, 235, 0.35);
}

.bubble__meta {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 6px;
  color: var(--dim);
  font-size: 11px;
}

.bubble__text {
  color: var(--text);
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

.agent__compose {
  display: flex;
  gap: 10px;
  align-items: stretch;
}

.agent__compose textarea {
  flex: 1;
  resize: vertical;
  min-height: 54px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  background: rgba(4, 6, 14, 0.8);
  color: var(--text);
  font: inherit;
  font-size: 13px;
}

.agent__compose textarea:focus {
  outline: none;
  border-color: var(--accent);
}

.agent__compose button {
  min-width: 88px;
  border: 1px solid var(--accent);
  background: transparent;
  color: var(--accent);
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}

.agent__compose button:disabled {
  opacity: 0.4;
  cursor: default;
}
</style>
