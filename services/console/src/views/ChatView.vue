<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useDialog, useMessage } from "naive-ui";
import { errorText, isNotFound } from "../api";
import {
  attachSessionThread,
  createAgentThread,
  detachSessionThread,
  fetchAgentSessions,
  fetchAgentState,
  fetchAgentThread,
  fetchAgentThreads,
  fetchAgentTodos,
  fetchAgentWorks,
  postAgentMessage,
  updateAgentThread,
  type AgentMessage,
  type AgentProjectSession,
  type AgentState,
  type AgentThread,
  type AgentThreadDetail,
  type AgentTodoList,
  type AgentWork,
} from "../coreApi";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import StateBar from "../components/StateBar.vue";
import StatusTag from "../components/StatusTag.vue";
import { workStatusLabel, workTone } from "../labels";
import { useConsoleStore } from "../store";
import { formatShort } from "../time";

const SUGGESTIONS = [
  "现在有哪些工作项，各在什么状态？",
  "有什么方案或提交在等我决定？",
  "帮我改一下项目里的一个小问题",
];

const route = useRoute();
const router = useRouter();
const dialog = useDialog();
const message = useMessage();
const store = useConsoleStore();
const canChat = computed(() => store.can("agent.chat"));
const canOperate = computed(() => store.can("work.operate"));

const state = ref<AgentState | null>(null);
const unavailable = ref(false);
const threads = ref<AgentThread[]>([]);
const activeThread = ref<AgentThreadDetail | null>(null);
const messages = ref<AgentMessage[]>([]);
const todos = ref<AgentTodoList | null>(null);
const works = ref<AgentWork[]>([]);
const availableSessions = ref<AgentProjectSession[]>([]);
const showArchived = ref(false);

const draft = ref("");
const toRouter = ref(false);
const pending = ref(false);
const loading = ref(true);
const sending = ref(false);
const error = ref<string | null>(null);
const notice = ref<string | null>(null);
const scroller = ref<HTMLElement | null>(null);

let alive = true;
let pollTimer: number | undefined;
let railTimer: number | undefined;
let replyTimer: number | undefined;

const routeThreadId = computed(() => (typeof route.params.threadId === "string" ? route.params.threadId : ""));
const archiveVisible = computed(() => threads.value.filter((t) => showArchived.value || !t.archived_at));
const todoCount = computed(() => todos.value?.counts?.total ?? 0);

function todoCountForThread(threadId: string): number {
  return (todos.value?.todos ?? []).filter((item) => item.thread_id === threadId).length;
}

function stopTimers() {
  if (pollTimer !== undefined) window.clearTimeout(pollTimer);
  if (replyTimer !== undefined) window.clearTimeout(replyTimer);
  pollTimer = undefined;
  replyTimer = undefined;
}

async function scrollBottom() {
  await nextTick();
  if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight;
}

async function loadRail() {
  try {
    const [stateBody, todoBody, workBody] = await Promise.all([
      fetchAgentState(),
      fetchAgentTodos(),
      fetchAgentWorks({ limit: 6 }),
    ]);
    if (!alive) return;
    state.value = stateBody;
    todos.value = todoBody;
    works.value = workBody.works;
    unavailable.value = false;
  } catch (err) {
    if (!alive) return;
    if (isNotFound(err)) unavailable.value = true;
  }
}

async function refreshThreads() {
  try {
    const body = await fetchAgentThreads(50, showArchived.value);
    if (!alive) return;
    threads.value = body.threads;
    if (!routeThreadId.value && body.threads.length && !activeThread.value) {
      await selectThread(body.threads[0].id, true);
    } else if (!routeThreadId.value && !activeThread.value) {
      loading.value = false;
    }
  } catch (err) {
    if (!alive) return;
    if (isNotFound(err)) unavailable.value = true;
    else error.value = errorText(err);
  }
}

async function loadThreadMessages(threadId: string) {
  const detail = await fetchAgentThread(threadId);
  if (!alive || routeThreadId.value !== threadId) return;
  activeThread.value = detail;
  messages.value = detail.messages;
  loading.value = false;
  await scrollBottom();
}

async function selectThread(threadId: string, push = true) {
  if (push && routeThreadId.value !== threadId) {
    await router.push(`/chat/${threadId}`);
    return;
  }
  error.value = null;
  notice.value = null;
  loading.value = true;
  stopTimers();
  try {
    await loadThreadMessages(threadId);
  } catch (err) {
    if (!alive) return;
    loading.value = false;
    if (isNotFound(err)) {
      activeThread.value = null;
      messages.value = [];
      await router.replace("/chat");
    } else {
      error.value = errorText(err);
    }
  }
}

async function newThread() {
  if (!canChat.value) return;
  try {
    const { thread } = await createAgentThread("");
    await refreshThreads();
    await selectThread(thread.id);
    notice.value = null;
  } catch (err) {
    error.value = errorText(err);
  }
}

async function renameThread() {
  const thread = activeThread.value;
  if (!thread || !canChat.value) return;
  const title = window.prompt("重命名对话", thread.title || "");
  if (title === null) return;
  try {
    await updateAgentThread(thread.id, { title: title.trim() });
    await refreshThreads();
    await loadThreadMessages(thread.id);
  } catch (err) {
    message.error(errorText(err));
  }
}

async function archiveThread() {
  const thread = activeThread.value;
  if (!thread || !canChat.value) return;
  const archiving = !thread.archived_at;
  dialog.warning({
    title: archiving ? "归档这个对话？" : "恢复这个对话？",
    content: archiving ? "归档后不再出现在默认列表里，消息与挂接的项目会话仍保留。" : "恢复后重新出现在对话列表里。",
    positiveText: archiving ? "归档" : "恢复",
    negativeText: "取消",
    onPositiveClick: async () => {
      try {
        await updateAgentThread(thread.id, { archived: archiving });
        await refreshThreads();
        await loadThreadMessages(thread.id);
      } catch (err) {
        message.error(errorText(err));
      }
    },
  });
}

async function loadAttachOptions() {
  if (availableSessions.value.length) return;
  try {
    const body = await fetchAgentSessions({ status: "active", limit: 100 });
    if (!alive) return;
    availableSessions.value = body.sessions;
  } catch {
    availableSessions.value = [];
  }
}

async function attachSession(sessionCode: string) {
  const thread = activeThread.value;
  if (!thread || !canOperate.value || !sessionCode) return;
  try {
    await attachSessionThread(sessionCode, thread.id);
    await loadThreadMessages(thread.id);
    await refreshThreads();
  } catch (err) {
    message.error(errorText(err));
  }
}

async function detachSession(sessionCode: string) {
  const thread = activeThread.value;
  if (!thread || !canOperate.value) return;
  try {
    await detachSessionThread(sessionCode, thread.id);
    await loadThreadMessages(thread.id);
    await refreshThreads();
  } catch (err) {
    message.error(errorText(err));
  }
}

async function onAttachSelect(event: Event) {
  const select = event.target as HTMLSelectElement;
  const code = select.value;
  select.value = "";
  if (code) await attachSession(code);
}

async function pollForReply(threadId: string) {
  const started = Date.now();
  const tick = async () => {
    if (!alive) return;
    if (Date.now() - started > 30000) {
      pending.value = false;
      replyTimer = undefined;
      return;
    }
    if (document.hidden) {
      replyTimer = window.setTimeout(() => void tick(), 2500);
      return;
    }
    try {
      const before = messages.value.length;
      const detail = await fetchAgentThread(threadId);
      if (!alive) return;
      if (detail.messages.length > before) {
        activeThread.value = detail;
        messages.value = detail.messages;
        pending.value = false;
        replyTimer = undefined;
        await scrollBottom();
        void loadRail();
        return;
      }
    } catch {
      // keep polling; transient failures should not hide the reply
    }
    replyTimer = window.setTimeout(() => void tick(), 2000);
  };
  replyTimer = window.setTimeout(() => void tick(), 1500);
}

async function send(text?: string) {
  const body = (text ?? draft.value).trim();
  if (!body || sending.value || !canChat.value) return;
  error.value = null;
  notice.value = null;
  sending.value = true;
  try {
    let threadId = activeThread.value?.id ?? "";
    if (!threadId) {
      const created = await createAgentThread("");
      threadId = created.thread.id;
      await selectThread(threadId);
      await refreshThreads();
    }
    const result = await postAgentMessage(threadId, body, toRouter.value);
    draft.value = "";
    pending.value = true;
    // Optimistic user message until the thread reloads.
    const optimistic: AgentMessage = {
      id: result.message_id,
      thread_id: threadId,
      role: "user",
      author: store.user?.name ?? "你",
      content: body,
      created_at: Date.now() / 1000,
    };
    if (activeThread.value?.id === threadId) {
      messages.value = [...messages.value, optimistic];
    } else {
      activeThread.value = { ...createdThread(threadId), messages: [optimistic] };
      messages.value = [optimistic];
    }
    await scrollBottom();
    await refreshThreads();
    await loadThreadMessages(threadId);
    void pollForReply(threadId);
    void loadRail();
  } catch (err) {
    error.value = errorText(err);
  } finally {
    sending.value = false;
  }
}

function createdThread(threadId: string): AgentThreadDetail {
  return {
    id: threadId,
    channel: "console",
    external_key: "",
    title: "",
    summary: "",
    archived_at: null,
    created_at: Date.now() / 1000,
    updated_at: Date.now() / 1000,
    last_message_at: Date.now() / 1000,
    messages: [],
  };
}

function refresh() {
  error.value = null;
  notice.value = null;
  loading.value = messages.value.length === 0;
  void loadRail();
  void refreshThreads();
  if (activeThread.value) void loadThreadMessages(activeThread.value.id);
}

watch(routeThreadId, (value) => {
  if (value) {
    if (value !== activeThread.value?.id) void selectThread(value, false);
  } else {
    stopTimers();
    activeThread.value = null;
    messages.value = [];
    loading.value = false;
  }
});

watch(showArchived, () => {
  void refreshThreads();
});

onMounted(() => {
  void loadRail();
  const initialThread = routeThreadId.value;
  if (initialThread) void selectThread(initialThread, false);
  void refreshThreads();
  if (canOperate.value) void loadAttachOptions();
  railTimer = window.setInterval(() => {
    if (!document.hidden) void loadRail();
  }, 5000);
  pollTimer = window.setInterval(() => {
    if (!document.hidden && activeThread.value && !pending.value) void loadThreadMessages(activeThread.value.id).catch(() => undefined);
  }, 8000);
});

onBeforeUnmount(() => {
  alive = false;
  stopTimers();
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
    <aside class="threads card" aria-label="对话列表">
      <header class="threads__head">
        <h2>对话</h2>
        <button v-if="canChat" type="button" class="btn btn--sm btn--primary" @click="newThread">＋ 新对话</button>
      </header>
      <label class="threads__toggle">
        <input v-model="showArchived" type="checkbox" />
        <span>显示已归档</span>
      </label>
      <ul v-if="archiveVisible.length" class="threads__list">
        <li v-for="thread in archiveVisible" :key="thread.id">
          <button
            type="button"
            class="thread-item"
            :class="{ active: thread.id === routeThreadId, muted: Boolean(thread.archived_at) }"
            @click="selectThread(thread.id)"
          >
            <span class="thread-item__title">{{ thread.title || "未命名对话" }}</span>
            <span class="thread-item__meta">
              <span class="mono">{{ formatShort(thread.last_message_at) }}</span>
              <span v-if="todoCountForThread(thread.id)" class="chip chip--accent">{{ todoCountForThread(thread.id) }} 待办</span>
              <span v-else-if="thread.archived_at" class="chip">已归档</span>
            </span>
            <span v-if="thread.sessions?.length" class="thread-item__codes mono">
              {{ thread.sessions.map((s) => s.code).join(" · ") }}
            </span>
          </button>
        </li>
      </ul>
      <p v-else class="rail-empty">还没有对话，点「新对话」开始。</p>
    </aside>

    <div class="chat-main">
      <header class="page-head chat-head">
        <div class="chat-head__title">
          <h1>{{ activeThread?.title || "新对话" }}</h1>
          <p v-if="activeThread?.summary" class="page-sub">{{ activeThread.summary }}</p>
          <p v-else class="page-sub">对 Router 说清要做什么、怎么算做完；复杂的事先出方案等你批准。</p>
          <div v-if="activeThread" class="session-chips">
            <span v-for="s in activeThread.sessions ?? []" :key="s.id" class="chip chip--accent" :title="s.title">
              <router-link :to="`/works?session=${encodeURIComponent(s.code)}`" class="chip__link">{{ s.code }}</router-link>
              <span class="chip__title">{{ s.title }}</span>
              <button v-if="canOperate" type="button" class="chip__x" title="解除挂接" @click="detachSession(s.code)">×</button>
            </span>
            <select
              v-if="canOperate && activeThread"
              class="input input--sm"
              aria-label="挂接项目会话"
              @change="onAttachSelect"
            >
              <option value="">＋ 挂接项目会话…</option>
              <option v-for="s in availableSessions" :key="s.code" :value="s.code">{{ s.code }} · {{ s.title }}</option>
            </select>
          </div>
        </div>
        <div class="page-head__side">
          <button v-if="activeThread && canChat" type="button" class="btn btn--sm" @click="renameThread">重命名</button>
          <button v-if="activeThread && canChat" type="button" class="btn btn--sm" @click="archiveThread">
            {{ activeThread.archived_at ? "恢复" : "归档" }}
          </button>
          <button type="button" class="btn btn--sm" :disabled="loading" @click="refresh">刷新</button>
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
              <p>说清项目、要做什么、怎么算做完。Router 会路由到对应的项目会话，再让员工动手。</p>
              <div class="welcome__suggestions">
                <button v-for="item in SUGGESTIONS" :key="item" type="button" @click="send(item)">
                  {{ item }}
                </button>
              </div>
            </div>

            <article
              v-for="item in messages"
              :key="item.id"
              class="bubble"
              :class="item.role === 'user' ? 'bubble--user' : item.role === 'system' ? 'bubble--system' : 'bubble--agent'"
            >
              <div v-if="item.role !== 'user'" class="bubble__avatar" aria-hidden="true">{{ item.role === "system" ? "!" : "雁" }}</div>
              <div class="bubble__body">
                <div class="bubble__meta">
                  <span>{{ item.role === "user" ? "你" : item.role === "system" ? "系统" : "超级代理 Router" }}</span>
                  <span v-if="item.created_at" class="mono">
                    {{ formatShort(item.created_at, "", { blankZero: true, unit: "seconds" }) }}
                  </span>
                </div>
                <div class="bubble__text">{{ item.content }}</div>
              </div>
            </article>

            <article v-if="pending" class="bubble bubble--agent">
              <div class="bubble__avatar" aria-hidden="true">雁</div>
              <div class="bubble__body">
                <div class="bubble__meta"><span>超级代理 Router</span><span>处理中…</span></div>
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
            placeholder="例如：帮我改一下项目 X 的登录 bug；或者问：现在有哪些方案等我决定？"
            :disabled="sending"
            @keydown.enter.exact.prevent="send()"
          ></textarea>
          <div class="composer__bar">
            <label class="composer__check">
              <input v-model="toRouter" type="checkbox" />
              <span>对 Router 说（不直通已订阅的员工）</span>
            </label>
            <span class="composer__hint">Enter 发送 · Shift+Enter 换行 · 方案与提交始终由你验收</span>
            <button class="btn btn--primary" type="submit" :disabled="sending || !draft.trim()">
              {{ sending ? "发送中" : "发送" }}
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
          <h3>待办</h3>
          <span class="chip" :class="{ 'chip--accent': todoCount > 0 }">{{ todoCount }}</span>
        </header>
        <ul v-if="todos?.todos.length" class="rail-list">
          <li v-for="item in todos.todos.slice(0, 8)" :key="`${item.kind}:${item.id}`">
            <router-link v-if="item.work_code" :to="`/works/${encodeURIComponent(item.work_code)}`" class="rail-item">
              <span class="rail-item__top">
                <span class="rail-item__code mono">{{ item.work_code }}</span>
                <span class="rail-item__kind">{{ item.kind === "submission" ? "待验收" : item.kind === "report" ? "待决定" : item.kind === "failed_event" ? "失败事件" : "发现" }}</span>
              </span>
              <span class="rail-item__title">{{ item.title }}</span>
            </router-link>
            <router-link v-else to="/activity" class="rail-item">
              <span class="rail-item__top">
                <span class="rail-item__kind">{{ item.kind }}</span>
              </span>
              <span class="rail-item__title">{{ item.title }}</span>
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
  grid-template-columns: 230px minmax(0, 1fr) 280px;
  gap: 16px;
  align-items: start;
  height: calc(100vh - 44px);
  min-height: 560px;
  max-width: 1520px;
}
.threads {
  display: flex;
  flex-direction: column;
  gap: 8px;
  height: 100%;
  min-height: 0;
  padding: 12px;
  overflow: hidden;
}
.threads__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.threads__head h2 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--text);
}
.threads__toggle {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--muted);
}
.threads__list {
  list-style: none;
  margin: 0;
  padding: 0;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.thread-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  padding: 8px 9px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--text);
  text-align: left;
  cursor: pointer;
  font: inherit;
}
.thread-item:hover {
  background: var(--bg-elevated);
}
.thread-item.active {
  border-color: var(--accent);
  background: var(--accent-soft);
}
.thread-item.muted {
  opacity: 0.65;
}
.thread-item__title {
  font-size: 13px;
  font-weight: 550;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.thread-item__meta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--muted);
}
.thread-item__codes {
  font-size: 10.5px;
  color: var(--muted);
}
.chat-head__title {
  min-width: 0;
}
.chat-head h1 {
  margin: 0 0 4px;
  font-size: 20px;
}
.session-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
}
.chip__link {
  color: inherit;
  text-decoration: none;
  font-weight: 600;
}
.chip__title {
  margin: 0 2px 0 4px;
  max-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chip__x {
  border: none;
  background: none;
  color: inherit;
  cursor: pointer;
  font-size: 13px;
  line-height: 1;
  padding: 0 1px;
}
.input--sm {
  height: 26px;
  padding: 0 8px;
  font-size: 12px;
  width: auto;
  max-width: 200px;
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
  margin: 7vh auto 0;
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
}
.welcome__suggestions button:hover {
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
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 12px;
  font-weight: 650;
}
.bubble__body {
  max-width: 78%;
  padding: 9px 12px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--bg-elevated);
}
.bubble--user .bubble__body {
  background: var(--accent-soft);
  border-color: transparent;
}
.bubble--system .bubble__body {
  background: var(--warn-soft, var(--bg-elevated));
}
.bubble__meta {
  display: flex;
  gap: 8px;
  margin-bottom: 4px;
  font-size: 11px;
  color: var(--muted);
}
.bubble__text {
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 13.5px;
  line-height: 1.65;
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
  animation: typing 1s ease-in-out infinite;
}
.typing i:nth-child(2) {
  animation-delay: 0.15s;
}
.typing i:nth-child(3) {
  animation-delay: 0.3s;
}
@keyframes typing {
  0%, 100% { opacity: 0.3; }
  50% { opacity: 1; }
}
.composer {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--bg-elevated);
}
.composer textarea {
  border: none;
  background: transparent;
  color: var(--text);
  font: inherit;
  resize: vertical;
  outline: none;
}
.composer__bar {
  display: flex;
  align-items: center;
  gap: 10px;
}
.composer__check {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--muted);
  white-space: nowrap;
}
.composer__hint {
  flex: 1 1 auto;
  font-size: 11.5px;
  color: var(--muted);
}
.chat-rail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
  height: 100%;
  overflow: auto;
}
.rail-card {
  padding: 12px;
}
.rail-card h3 {
  margin: 0;
  font-size: 13px;
  font-weight: 650;
}
.rail-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}
.rail-list {
  list-style: none;
  margin: 8px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.rail-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 7px 8px;
  border: 1px solid var(--line);
  border-radius: 8px;
  text-decoration: none;
  color: inherit;
  background: var(--bg-elevated);
}
.rail-item:hover {
  border-color: var(--accent);
}
.rail-item__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 11px;
  color: var(--muted);
}
.rail-item__code {
  color: var(--text);
  font-weight: 600;
}
.rail-item__title {
  font-size: 12.5px;
  line-height: 1.45;
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}
.rail-empty {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--muted);
}
@media (max-width: 1240px) {
  .chat-page {
    grid-template-columns: 210px minmax(0, 1fr);
  }
  .chat-rail {
    display: none;
  }
}
@media (max-width: 900px) {
  .chat-page {
    grid-template-columns: 1fr;
    height: auto;
  }
  .threads {
    height: auto;
    max-height: 220px;
  }
  .chat-main {
    height: 70vh;
  }
}
</style>
