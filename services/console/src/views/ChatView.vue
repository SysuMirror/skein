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
  fetchAgentSession,
  fetchAgentState,
  fetchAgentThread,
  fetchAgentThreads,
  fetchAgentTodos,
  fetchAgentWorks,
  postAgentMessage,
  updateAgentThread,
  type AgentMessage,
  type AgentProjectSession,
  type AgentProjectSessionDetail,
  type AgentState,
  type AgentThread,
  type AgentThreadDetail,
  type AgentTodoList,
  type AgentWork,
} from "../coreApi";
import ErrorBar from "../components/ErrorBar.vue";
import StateBar from "../components/StateBar.vue";
import StatusTag from "../components/StatusTag.vue";
import { scopeLabel, workStatusLabel, workTone } from "../labels";
import { useConsoleStore } from "../store";
import { formatShort } from "../time";

const SUGGESTIONS = [
  { text: "现在有哪些工作项，各在什么状态？", icon: "list" },
  { text: "有什么方案或提交在等我决定？", icon: "bell" },
  { text: "帮我改一下项目里的一个小问题", icon: "spark" },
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
const search = ref("");

const draft = ref("");
const toRouter = ref(false);
const pending = ref(false);
const loading = ref(true);
const sending = ref(false);
const error = ref<string | null>(null);
const notice = ref<string | null>(null);
const scroller = ref<HTMLElement | null>(null);

const drawerOpen = ref(false);
const drawerLoading = ref(false);
const drawerError = ref<string | null>(null);
const drawerCode = ref("");
const drawerDetail = ref<AgentProjectSessionDetail | null>(null);

let alive = true;
let pollTimer: number | undefined;
let railTimer: number | undefined;
let replyTimer: number | undefined;

const routeThreadId = computed(() => (typeof route.params.threadId === "string" ? route.params.threadId : ""));
const archiveVisible = computed(() => threads.value.filter((t) => showArchived.value || !t.archived_at));
const visibleThreads = computed(() => {
  const needle = search.value.trim().toLowerCase();
  if (!needle) return archiveVisible.value;
  return archiveVisible.value.filter((thread) => {
    const haystack = [
      thread.title || "",
      thread.summary || "",
      ...(thread.sessions ?? []).map((item) => `${item.code} ${item.title}`),
    ]
      .join(" ")
      .toLowerCase();
    return haystack.includes(needle);
  });
});
const activeSessions = computed(() => availableSessions.value.filter((item) => item.status === "active"));
const todoCount = computed(() => todos.value?.counts?.total ?? 0);
const attachableSessions = computed(() => {
  const attached = new Set((activeThread.value?.sessions ?? []).map((item) => item.code));
  return activeSessions.value.filter((item) => !attached.has(item.code));
});
const activeSubscriptions = computed(() => activeThread.value?.subscriptions ?? []);
const hasActiveSubscription = computed(() => activeSubscriptions.value.length > 0);
const activeSubscriptionCodes = computed(() =>
  activeSubscriptions.value
    .map((item) => item.work_code)
    .filter(Boolean)
    .join("、"),
);

function todoCountForThread(threadId: string): number {
  return (todos.value?.todos ?? []).filter((item) => item.thread_id === threadId).length;
}

function threadInitial(thread: AgentThread): string {
  const source = (thread.title || thread.channel || "对").trim();
  return source.slice(0, 1).toUpperCase();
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
    const body = await fetchAgentThreads(60, showArchived.value);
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

async function refreshDrawer() {
  const code = drawerCode.value;
  if (!code) return;
  drawerLoading.value = true;
  drawerError.value = null;
  try {
    const detail = await fetchAgentSession(code);
    if (!alive || drawerCode.value !== code) return;
    drawerDetail.value = detail;
  } catch (err) {
    if (!alive || drawerCode.value !== code) return;
    drawerError.value = errorText(err);
  } finally {
    if (alive && drawerCode.value === code) drawerLoading.value = false;
  }
}

async function openSessionDrawer(code: string) {
  drawerCode.value = code;
  drawerOpen.value = true;
  drawerDetail.value = null;
  await refreshDrawer();
}

function closeSessionDrawer() {
  drawerOpen.value = false;
}

async function attachSession(sessionCode: string) {
  const thread = activeThread.value;
  if (!thread || !canOperate.value || !sessionCode) return;
  try {
    await attachSessionThread(sessionCode, thread.id);
    await loadThreadMessages(thread.id);
    await refreshThreads();
    message.success(`已挂接 ${sessionCode}`);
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
    if (drawerOpen.value && drawerCode.value === sessionCode) void refreshDrawer();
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

function openWork(code: string) {
  drawerOpen.value = false;
  void router.push({ path: `/works/${encodeURIComponent(code)}`, query: { tab: "trace" } });
}

function openThread(threadId: string) {
  drawerOpen.value = false;
  void selectThread(threadId);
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
    const directThrough = !toRouter.value && hasActiveSubscription.value;
    draft.value = "";
    if (directThrough) {
      const codes = activeSubscriptionCodes.value ? `（${activeSubscriptionCodes.value}）` : "";
      notice.value = `消息已直通给员工${codes}，不会触发 Router 回复；如需经理处理，请开启「强制交给 Router」后重新发送。`;
    }
    pending.value = !directThrough;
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
    if (!directThrough) void pollForReply(threadId);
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

function onKeydown(event: KeyboardEvent) {
  if (event.key === "Escape" && drawerOpen.value) closeSessionDrawer();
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

watch(hasActiveSubscription, (active) => {
  if (!active) toRouter.value = false;
});

onMounted(() => {
  void loadRail();
  const initialThread = routeThreadId.value;
  if (initialThread) void selectThread(initialThread, false);
  void refreshThreads();
  if (canOperate.value) void loadAttachOptions();
  window.addEventListener("keydown", onKeydown);
  railTimer = window.setInterval(() => {
    if (!document.hidden) void loadRail();
  }, 5000);
  pollTimer = window.setInterval(() => {
    if (!document.hidden && activeThread.value && !pending.value) {
      void loadThreadMessages(activeThread.value.id).catch(() => undefined);
    }
  }, 8000);
});

onBeforeUnmount(() => {
  alive = false;
  stopTimers();
  window.removeEventListener("keydown", onKeydown);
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

  <section v-else class="chat-page">
    <aside class="conversations" aria-label="对话列表">
      <header class="conversations__head">
        <div>
          <p class="eyebrow">Conversations</p>
          <h2>对话</h2>
        </div>
        <button v-if="canChat" type="button" class="btn btn--sm btn--primary conversations__new" @click="newThread">
          <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">
            <path d="M8 3v10M3 8h10" />
          </svg>
          新对话
        </button>
      </header>

      <label class="conversations__search">
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true">
          <circle cx="7" cy="7" r="4.2" />
          <path d="m10.4 10.4 3 3" />
        </svg>
        <input v-model="search" type="search" placeholder="搜索对话或项目会话…" />
      </label>

      <ul v-if="visibleThreads.length" class="thread-list">
        <li v-for="thread in visibleThreads" :key="thread.id">
          <button
            type="button"
            class="thread-item"
            :class="{ active: thread.id === routeThreadId, muted: Boolean(thread.archived_at) }"
            @click="selectThread(thread.id)"
          >
            <span class="thread-item__avatar" aria-hidden="true">{{ threadInitial(thread) }}</span>
            <span class="thread-item__main">
              <span class="thread-item__top">
                <span class="thread-item__title">{{ thread.title || "未命名对话" }}</span>
                <span v-if="todoCountForThread(thread.id)" class="thread-item__badge">{{ todoCountForThread(thread.id) }}</span>
              </span>
              <span class="thread-item__meta">
                <span class="mono">{{ formatShort(thread.last_message_at, "刚刚") }}</span>
                <span v-if="thread.archived_at" class="thread-item__state">已归档</span>
              </span>
              <span v-if="thread.sessions?.length" class="thread-item__codes mono">
                {{ thread.sessions.map((s) => s.code).join(" · ") }}
              </span>
            </span>
          </button>
        </li>
      </ul>
      <div v-else class="conversations__empty">
        <p>{{ search.trim() ? "没有匹配的对话" : "还没有对话" }}</p>
        <span>{{ search.trim() ? "换个关键词试试。" : "点「新对话」开始。" }}</span>
      </div>

      <footer class="conversations__foot">
        <label class="toggle">
          <input v-model="showArchived" type="checkbox" />
          <span class="toggle__track" aria-hidden="true"><span class="toggle__thumb"></span></span>
          <span>显示已归档</span>
        </label>
      </footer>
    </aside>

    <div class="chat-panel">
      <header class="chat-head">
        <div class="chat-head__main">
          <p class="eyebrow">Conversation</p>
          <h1>{{ activeThread?.title || "新对话" }}</h1>
          <p v-if="activeThread?.summary" class="chat-head__summary">{{ activeThread.summary }}</p>
          <p v-else class="chat-head__summary">
            对 Router 说清要做什么、怎么算做完；复杂的事会先出方案等你批准。
          </p>
          <div v-if="activeThread" class="session-chips">
            <button
              v-for="s in activeThread.sessions ?? []"
              :key="s.id"
              type="button"
              class="session-chip"
              :title="`逐层查看项目会话 ${s.code} 的摘要、工作项与记忆`"
              @click="openSessionDrawer(s.code)"
            >
              <span class="session-chip__dot" aria-hidden="true"></span>
              <span class="mono session-chip__code">{{ s.code }}</span>
              <span class="session-chip__title">{{ s.title }}</span>
            </button>
            <select
              v-if="canOperate && activeThread && attachableSessions.length"
              class="select session-attach"
              aria-label="关联已有项目"
              title="可选：把当前对话关联到已有项目会话。关联后 Router 默认归到该项目，并在上下文里展开项目摘要、工作项与会话记忆；Router 自己也能自动关联。"
              @change="onAttachSelect"
            >
              <option value="">＋ 关联已有项目</option>
              <option v-for="s in attachableSessions" :key="s.code" :value="s.code">
                {{ s.code }} · {{ s.title }}
              </option>
            </select>
          </div>
        </div>
        <div class="chat-head__actions">
          <button v-if="activeThread && canChat" type="button" class="icon-btn" title="重命名" @click="renameThread">
            <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M10.8 2.8 13.2 5.2 5.6 12.8l-3.1.7.7-3.1z" />
            </svg>
          </button>
          <button
            v-if="activeThread && canChat"
            type="button"
            class="icon-btn"
            :title="activeThread.archived_at ? '恢复对话' : '归档对话'"
            @click="archiveThread"
          >
            <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M2.5 3.5h11v2.6h-11zM3.5 6.1v6.4h9V6.1M6.5 8.5h3" />
            </svg>
          </button>
          <button type="button" class="icon-btn" title="刷新" @click="refresh">
            <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M13 8a5 5 0 1 1-1.5-3.6M13 2.5v3h-3" />
            </svg>
          </button>
        </div>
      </header>

      <div v-if="!canChat" class="card chat-locked">
        <div class="chat-locked__icon" aria-hidden="true">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">
            <rect x="5" y="10" width="14" height="9" rx="2.5" />
            <path d="M8.5 10V7.5a3.5 3.5 0 0 1 7 0V10" />
          </svg>
        </div>
        <h3>没有对话权限</h3>
        <p>与超级代理对话只对管理员及以上开放（agent.chat）。工作项与待决定的方案仍然可以查看。</p>
        <router-link to="/works" class="btn btn--sm">去工作项 →</router-link>
      </div>

      <template v-else>
        <div ref="scroller" class="chat-body">
          <div class="chat-stream">
            <div v-if="!messages.length && !loading" class="welcome">
              <div class="welcome__mark" aria-hidden="true">
                <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M4 6.5h16a1.5 1.5 0 0 1 1.5 1.5v7.5A1.5 1.5 0 0 1 20 17h-7.5L8 20.5V17H4a1.5 1.5 0 0 1-1.5-1.5V8A1.5 1.5 0 0 1 4 6.5z" />
                  <path d="M8 10.5h8M8 13.5h5" />
                </svg>
              </div>
              <h2>有什么要交给超级代理的？</h2>
              <p>说清项目、要做什么、怎么算做完。Router 会路由到对应的项目会话，再让员工动手。</p>
              <div class="welcome__suggestions">
                <button v-for="item in SUGGESTIONS" :key="item.text" type="button" @click="send(item.text)">
                  <span class="welcome__suggestion-dot" aria-hidden="true"></span>
                  {{ item.text }}
                </button>
              </div>
            </div>

            <div v-if="loading && !messages.length" class="chat-loading" aria-busy="true">
              <span></span><span></span><span></span>
            </div>

            <article
              v-for="item in messages"
              :key="item.id"
              class="bubble"
              :class="item.role === 'user' ? 'bubble--user' : item.role === 'system' ? 'bubble--system' : 'bubble--agent'"
            >
              <div v-if="item.role !== 'user'" class="bubble__avatar" aria-hidden="true">
                <svg v-if="item.role === 'system'" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round">
                  <circle cx="8" cy="8" r="6" />
                  <path d="M8 4.8v3.6M8 11v.1" />
                </svg>
                <template v-else>雁</template>
              </div>
              <div class="bubble__body">
                <div class="bubble__meta">
                  <span class="bubble__author">
                    {{ item.role === "user" ? "你" : item.role === "system" ? "系统" : "Router" }}
                  </span>
                  <span v-if="item.created_at" class="mono bubble__time">
                    {{ formatShort(item.created_at, "", { blankZero: true, unit: "seconds" }) }}
                  </span>
                </div>
                <div class="bubble__text">{{ item.content }}</div>
              </div>
            </article>

            <article v-if="pending" class="bubble bubble--agent">
              <div class="bubble__avatar" aria-hidden="true">雁</div>
              <div class="bubble__body">
                <div class="bubble__meta"><span class="bubble__author">Router</span><span>处理中…</span></div>
                <div class="typing" aria-label="正在处理"><i></i><i></i><i></i></div>
              </div>
            </article>
          </div>
        </div>

        <p v-if="notice" class="callout callout--warn chat-notice" role="status">{{ notice }}</p>
        <ErrorBar v-if="error" :message="error" @retry="refresh" />

        <form class="composer" @submit.prevent="send()">
          <textarea
            v-model="draft"
            rows="2"
            placeholder="输入消息… 例如：帮我改一下项目里的登录 bug，或者问：现在有哪些方案等我决定？"
            :disabled="sending"
            @keydown.enter.exact.prevent="send()"
          ></textarea>
          <div class="composer__bar">
            <label
              v-if="hasActiveSubscription"
              class="toggle"
              :title="`当前对话已直通活跃员工${activeSubscriptionCodes ? `（${activeSubscriptionCodes}）` : ''}：默认消息进入员工收件箱；开启后跳过直通，强制交给 Router。`"
            >
              <input v-model="toRouter" type="checkbox" />
              <span class="toggle__track" aria-hidden="true"><span class="toggle__thumb"></span></span>
              <span>强制交给 Router</span>
            </label>
            <span class="composer__hint">
              <template v-if="hasActiveSubscription">
                消息默认直通 {{ activeSubscriptionCodes || "活跃员工" }}；开启「强制交给 Router」改为经理处理
              </template>
              <template v-else>Enter 发送 · Shift+Enter 换行 · 方案与提交始终由你验收</template>
            </span>
            <button class="btn btn--primary composer__send" type="submit" :disabled="sending || !draft.trim()">
              <span>{{ sending ? "发送中" : "发送" }}</span>
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M3 8h9M8.5 4.5 12 8l-3.5 3.5" />
              </svg>
            </button>
          </div>
        </form>
      </template>
    </div>

    <aside class="chat-rail" aria-label="工作台概览">
      <section class="rail-card card">
        <header class="rail-card__head">
          <h3>核心状态</h3>
          <span class="rail-card__live" :class="{ off: state && !state.running }">
            <span aria-hidden="true"></span>{{ state?.running ? "运行中" : "离线" }}
          </span>
        </header>
        <StateBar :state="state" />
      </section>

      <section class="rail-card card">
        <header class="rail-card__head">
          <h3>待办</h3>
          <span class="chip" :class="{ 'chip--warn': todoCount > 0 }">{{ todoCount }}</span>
        </header>
        <ul v-if="todos?.todos.length" class="rail-list">
          <li v-for="item in todos.todos.slice(0, 6)" :key="`${item.kind}:${item.id}`">
            <component
              :is="item.work_code ? 'router-link' : 'router-link'"
              :to="item.work_code ? `/works/${encodeURIComponent(item.work_code)}` : '/activity'"
              class="rail-item"
              :class="`rail-item--${item.kind}`"
            >
              <span class="rail-item__top">
                <span v-if="item.work_code" class="rail-item__code mono">{{ item.work_code }}</span>
                <span class="rail-item__kind">
                  {{ item.kind === "submission" ? "待验收" : item.kind === "report" ? "待决定" : item.kind === "failed_event" ? "失败事件" : "发现" }}
                </span>
                <span v-if="item.blocked" class="chip chip--bad">门禁</span>
              </span>
              <span class="rail-item__title">{{ item.title }}</span>
            </component>
          </li>
        </ul>
        <p v-else class="rail-empty">没有等你决定的事。</p>
      </section>

      <section class="rail-card card">
        <header class="rail-card__head">
          <h3>最近工作项</h3>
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

  <div v-if="drawerOpen" class="drawer-overlay" @click.self="closeSessionDrawer">
    <aside class="session-drawer" role="dialog" aria-modal="true" aria-label="项目会话详情">
      <header class="drawer-head">
        <div>
          <p class="eyebrow">对话 → 项目会话</p>
          <div class="drawer-title">
            <span class="mono drawer-code">{{ drawerDetail?.session.code ?? drawerCode }}</span>
            <StatusTag
              v-if="drawerDetail"
              :status="drawerDetail.session.status"
              :label="drawerDetail.session.status === 'active' ? '进行中' : '已归档'"
              :tone="drawerDetail.session.status === 'active' ? 'ok' : 'neutral'"
            />
          </div>
          <h2>{{ drawerDetail?.session.title || "项目会话" }}</h2>
        </div>
        <button type="button" class="icon-btn" title="关闭" @click="closeSessionDrawer">×</button>
      </header>

      <div v-if="drawerLoading" class="callout drawer-loading" aria-busy="true">正在读取项目会话…</div>
      <ErrorBar v-else-if="drawerError" :message="drawerError" @retry="refreshDrawer" />

      <div v-else-if="drawerDetail" class="drawer-body">
        <section v-if="drawerDetail.session.goal || drawerDetail.session.summary" class="drawer-section">
          <h3>目标与摘要</h3>
          <p v-if="drawerDetail.session.goal" class="drawer-goal">{{ drawerDetail.session.goal }}</p>
          <p v-if="drawerDetail.session.summary" class="drawer-summary">{{ drawerDetail.session.summary }}</p>
        </section>

        <dl class="drawer-stats">
          <div>
            <dt>工作项</dt>
            <dd>{{ drawerDetail.works.length }}</dd>
          </div>
          <div>
            <dt>关联对话</dt>
            <dd>{{ drawerDetail.threads.length }}</dd>
          </div>
          <div>
            <dt>最后活跃</dt>
            <dd class="mono">{{ formatShort(drawerDetail.session.last_active_at) }}</dd>
          </div>
        </dl>

        <section class="drawer-section">
          <h3>
            工作项
            <span class="chip">{{ drawerDetail.works.length }}</span>
          </h3>
          <ul v-if="drawerDetail.works.length" class="drawer-list">
            <li v-for="work in drawerDetail.works" :key="work.id">
              <button type="button" class="drawer-item" @click="openWork(work.code)">
                <span class="drawer-item__top">
                  <span class="mono">{{ work.code }}</span>
                  <StatusTag :status="work.status" :label="workStatusLabel(work.status)" :tone="workTone(work.status)" />
                </span>
                <span class="drawer-item__title">{{ work.title }}</span>
                <span class="drawer-item__trace">查看执行轨迹 →</span>
              </button>
            </li>
          </ul>
          <p v-else class="rail-empty">这个项目会话还没有工作项。</p>
        </section>

        <section class="drawer-section">
          <h3>
            关联对话
            <span class="chip">{{ drawerDetail.threads.length }}</span>
          </h3>
          <ul v-if="drawerDetail.threads.length" class="drawer-list">
            <li v-for="thread in drawerDetail.threads" :key="thread.id">
              <button type="button" class="drawer-item drawer-item--row" @click="openThread(thread.id)">
                <span class="drawer-item__title">{{ thread.title || "未命名对话" }}</span>
                <span class="mono muted">{{ formatShort(thread.last_message_at) }}</span>
              </button>
            </li>
          </ul>
          <p v-else class="rail-empty">还没有对话挂接。</p>
        </section>

        <section class="drawer-section">
          <h3>
            项目记忆
            <span class="chip">{{ drawerDetail.memories.length }}</span>
          </h3>
          <ul v-if="drawerDetail.memories.length" class="drawer-memories">
            <li v-for="memory in drawerDetail.memories" :key="memory.id">
              <span v-if="memory.pinned" class="chip chip--accent">置顶</span>
              <span>{{ memory.content }}</span>
            </li>
          </ul>
          <p v-else class="rail-empty">还没有会话记忆。</p>
        </section>

        <footer class="drawer-foot">
          <router-link :to="`/works?session=${encodeURIComponent(drawerDetail.session.code)}`" class="btn btn--sm" @click="closeSessionDrawer">
            按此会话筛选工作项
          </router-link>
          <button
            v-if="canOperate && activeThread && (activeThread.sessions ?? []).some((s) => s.code === drawerDetail!.session.code)"
            type="button"
            class="btn btn--sm btn--danger"
            @click="detachSession(drawerDetail!.session.code)"
          >
            从当前对话解除关联
          </button>
          <span class="muted drawer-foot__kind">{{ scopeLabel("session") }}记忆与工作共享边界</span>
        </footer>
      </div>
    </aside>
  </div>
</template>

<style scoped>
.chat-page {
  display: grid;
  grid-template-columns: 270px minmax(0, 1fr) 300px;
  gap: 16px;
  align-items: stretch;
  width: 100%;
  max-width: 1480px;
  height: calc(100vh - 50px);
  min-height: 620px;
  margin: 0 auto;
}

/* ---------- Conversation sidebar ---------- */

.conversations {
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.conversations__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 16px 14px 10px;
}

.conversations__head h2 {
  margin: 0;
  color: var(--text);
  font-size: 18px;
  font-weight: 720;
  letter-spacing: -0.02em;
}

.conversations__head .eyebrow {
  margin-bottom: 1px;
  font-size: 9.5px;
}

.conversations__new {
  min-height: 30px;
  padding: 4px 10px;
  font-size: 12px;
}

.conversations__search {
  display: flex;
  align-items: center;
  gap: 7px;
  margin: 0 12px 8px;
  padding: 0 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--bg-hover);
  color: var(--faint);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.conversations__search:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.conversations__search input {
  flex: 1 1 auto;
  min-width: 0;
  height: 36px;
  border: none;
  background: transparent;
  color: var(--text);
  font: 12.5px/1.4 var(--sans);
  outline: none;
}

.conversations__search input::-webkit-search-cancel-button {
  opacity: 0.5;
}

.thread-list {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
  margin: 0;
  padding: 2px 8px 8px;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.thread-item {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  width: 100%;
  padding: 9px 9px;
  border: 1px solid transparent;
  border-radius: 12px;
  background: transparent;
  color: var(--text);
  text-align: left;
  cursor: pointer;
  font: inherit;
  transition: background 0.15s ease, border-color 0.15s ease;
}

.thread-item:hover {
  background: var(--bg-hover);
}

.thread-item.active {
  border-color: color-mix(in srgb, var(--accent) 25%, var(--line));
  background: var(--accent-soft);
}

.thread-item.muted {
  opacity: 0.62;
}

.thread-item__avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  flex: 0 0 auto;
  border-radius: 10px;
  background: linear-gradient(140deg, var(--bg-sunken), var(--bg-hover));
  border: 1px solid var(--line);
  color: var(--text-soft);
  font-size: 12px;
  font-weight: 700;
}

.thread-item.active .thread-item__avatar {
  background: linear-gradient(140deg, var(--accent), var(--violet));
  border-color: transparent;
  color: var(--accent-contrast);
}

.thread-item__main {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  flex: 1 1 auto;
}

.thread-item__top {
  display: flex;
  align-items: center;
  gap: 6px;
}

.thread-item__title {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 600;
}

.thread-item__badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--accent-2);
  color: #fff;
  font: 700 10px/1 var(--mono);
}

.thread-item__meta {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--faint);
  font-size: 11px;
}

.thread-item__state {
  color: var(--muted);
}

.thread-item__codes {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--muted);
  font-size: 10.5px;
}

.conversations__empty {
  flex: 1 1 auto;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 24px;
  text-align: center;
}

.conversations__empty p {
  margin: 0;
  color: var(--text-soft);
  font-size: 13px;
  font-weight: 600;
}

.conversations__empty span {
  color: var(--muted);
  font-size: 12px;
}

.conversations__foot {
  padding: 9px 14px;
  border-top: 1px solid var(--line);
  background: var(--bg-hover);
}

/* ---------- Toggle ---------- */

.toggle {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
  user-select: none;
}

.toggle input {
  position: absolute;
  opacity: 0;
  pointer-events: none;
}

.toggle__track {
  position: relative;
  width: 28px;
  height: 16px;
  flex: 0 0 auto;
  border-radius: 999px;
  background: var(--line-strong);
  transition: background 0.15s ease;
}

.toggle__thumb {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: #fff;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.2);
  transition: transform 0.15s ease;
}

.toggle input:checked + .toggle__track {
  background: var(--accent);
}

.toggle input:checked + .toggle__track .toggle__thumb {
  transform: translateX(12px);
}

.toggle input:focus-visible + .toggle__track {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

/* ---------- Chat panel ---------- */

.chat-panel {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.chat-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 20px 14px;
  border-bottom: 1px solid var(--line);
  background: linear-gradient(180deg, var(--bg-elevated), var(--bg-hover));
}

.chat-head__main {
  min-width: 0;
}

.chat-head h1 {
  margin: 0;
  color: var(--text);
  font-size: 20px;
  font-weight: 720;
  letter-spacing: -0.02em;
  line-height: 1.3;
}

.chat-head__summary {
  margin: 5px 0 0;
  max-width: 660px;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.55;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.chat-head__actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex: 0 0 auto;
}

.session-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 10px;
}

.session-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 280px;
  padding: 3px 9px;
  border: 1px solid color-mix(in srgb, var(--accent) 25%, var(--line));
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent);
  font: 550 11.5px/1.5 var(--sans);
  cursor: pointer;
  transition: background 0.15s ease, transform 0.15s ease;
}

.session-chip:hover {
  background: color-mix(in srgb, var(--accent) 16%, transparent);
  transform: translateY(-1px);
}

.session-chip__dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
}

.session-chip__code {
  font-weight: 700;
}

.session-chip__title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-soft);
}

.session-chip--remove {
  padding: 3px 8px;
  border-style: dashed;
  background: transparent;
  color: var(--muted);
}

.session-attach {
  width: auto;
  max-width: 180px;
  min-height: 26px;
  padding: 2px 26px 2px 8px;
  border-radius: 999px;
  background-position: calc(100% - 14px) 11px, calc(100% - 9px) 11px;
  font-size: 11.5px;
  color: var(--muted);
}

.chat-locked {
  margin: auto;
  max-width: 420px;
  padding: 30px;
  text-align: center;
  border: none;
  box-shadow: none;
  background: transparent;
}

.chat-locked__icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 48px;
  height: 48px;
  margin-bottom: 10px;
  border-radius: 14px;
  background: var(--bg-sunken);
  color: var(--muted);
}

.chat-locked h3 {
  margin: 0 0 6px;
  font-size: 16px;
}

.chat-locked p {
  margin: 0 0 14px;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.7;
}

.chat-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
  padding: 18px 22px 8px;
  background:
    radial-gradient(50% 40% at 50% 0%, color-mix(in srgb, var(--accent) 5%, transparent), transparent 75%),
    var(--bg-elevated);
}

.chat-stream {
  max-width: 860px;
  margin: 0 auto;
}

.welcome {
  max-width: 580px;
  margin: 7vh auto 0;
  text-align: center;
}

.welcome__mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 54px;
  height: 54px;
  margin-bottom: 16px;
  border-radius: 17px;
  background: linear-gradient(140deg, var(--accent-soft), var(--violet-soft));
  border: 1px solid color-mix(in srgb, var(--accent) 22%, var(--line));
  color: var(--accent);
}

.welcome h2 {
  margin: 0 0 8px;
  color: var(--text);
  font-size: 21px;
  font-weight: 720;
  letter-spacing: -0.02em;
}

.welcome p {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.7;
}

.welcome__suggestions {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  margin-top: 22px;
}

.welcome__suggestions button {
  display: inline-flex;
  align-items: center;
  gap: 9px;
  padding: 8px 16px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--bg-hover);
  color: var(--text-soft);
  font: 550 12.5px/1.5 var(--sans);
  cursor: pointer;
  transition: border-color 0.15s ease, color 0.15s ease, background 0.15s ease, transform 0.15s ease;
}

.welcome__suggestions button:hover {
  border-color: color-mix(in srgb, var(--accent) 40%, var(--line));
  background: var(--accent-soft);
  color: var(--accent);
  transform: translateY(-1px);
}

.welcome__suggestion-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.6;
}

.chat-loading {
  display: flex;
  justify-content: center;
  gap: 6px;
  padding: 40px 0;
}

.chat-loading span {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--line-strong);
  animation: bounce 1.1s ease-in-out infinite;
}

.chat-loading span:nth-child(2) { animation-delay: 0.15s; }
.chat-loading span:nth-child(3) { animation-delay: 0.3s; }

@keyframes bounce {
  0%, 80%, 100% { transform: translateY(0); opacity: 0.4; }
  40% { transform: translateY(-5px); opacity: 1; }
}

.bubble {
  display: flex;
  gap: 11px;
  margin: 0 0 16px;
}

.bubble--user {
  justify-content: flex-end;
}

.bubble__avatar {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: 10px;
  background: linear-gradient(140deg, var(--accent-soft), var(--violet-soft));
  border: 1px solid color-mix(in srgb, var(--accent) 18%, var(--line));
  color: var(--accent);
  font-size: 12px;
  font-weight: 750;
}

.bubble__body {
  max-width: 80%;
  padding: 10px 13px;
  border: 1px solid var(--line);
  border-radius: 4px 14px 14px 14px;
  background: var(--bg-elevated);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
}

.bubble--user .bubble__body {
  border-color: transparent;
  border-radius: 14px 4px 14px 14px;
  background: linear-gradient(135deg, var(--accent), color-mix(in srgb, var(--accent) 76%, var(--violet)));
  color: var(--accent-contrast);
  box-shadow: 0 8px 20px -12px color-mix(in srgb, var(--accent) 70%, transparent);
}

.bubble--system .bubble__body {
  border-color: color-mix(in srgb, var(--warn) 26%, var(--line));
  background: var(--warn-soft);
}

.bubble--system .bubble__avatar {
  background: var(--warn-soft);
  border-color: transparent;
  color: var(--warn);
}

.bubble__meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
  font-size: 11px;
  color: var(--muted);
}

.bubble--user .bubble__meta {
  color: color-mix(in srgb, var(--accent-contrast) 72%, transparent);
  justify-content: flex-end;
}

.bubble__author {
  font-weight: 650;
}

.bubble__time {
  opacity: 0.72;
  font-size: 10.5px;
}

.bubble__text {
  white-space: pre-wrap;
  word-break: break-word;
  font-size: 13.5px;
  line-height: 1.72;
}

.typing {
  display: inline-flex;
  gap: 4px;
  padding: 5px 2px;
}

.typing i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--muted);
  animation: typing 1s ease-in-out infinite;
}

.typing i:nth-child(2) { animation-delay: 0.15s; }
.typing i:nth-child(3) { animation-delay: 0.3s; }

@keyframes typing {
  0%, 100% { opacity: 0.3; transform: translateY(0); }
  50% { opacity: 1; transform: translateY(-2px); }
}

.chat-notice {
  margin: 0 20px 8px;
}

.composer {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 8px 16px 16px;
  padding: 11px 12px 10px 14px;
  border: 1px solid var(--line-strong);
  border-radius: 16px;
  background: var(--bg-elevated);
  box-shadow: 0 12px 30px -20px rgba(0, 0, 0, 0.3);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.composer:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft), 0 12px 30px -20px rgba(0, 0, 0, 0.3);
}

.composer textarea {
  width: 100%;
  min-height: 46px;
  max-height: 180px;
  padding: 0;
  border: none;
  background: transparent;
  color: var(--text);
  font: 13.5px/1.65 var(--sans);
  resize: vertical;
  outline: none;
}

.composer textarea::placeholder {
  color: var(--faint);
}

.composer__bar {
  display: flex;
  align-items: center;
  gap: 10px;
}

.composer__hint {
  flex: 1 1 auto;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  color: var(--faint);
}

.composer__send {
  min-height: 32px;
  padding: 4px 12px;
  border-radius: 10px;
}

/* ---------- Right rail ---------- */

.chat-rail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-height: 0;
  overflow: auto;
  padding-right: 2px;
}

.rail-card {
  padding: 13px 13px 12px;
}

.rail-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 9px;
}

.rail-card__head h3 {
  margin: 0;
  font-size: 13px;
  font-weight: 680;
  letter-spacing: -0.01em;
}

.rail-card__live {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--ok);
  font-size: 11px;
  font-weight: 600;
}

.rail-card__live span {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  box-shadow: 0 0 0 3px var(--ok-soft);
}

.rail-card__live.off {
  color: var(--warn);
}

.rail-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.rail-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 9px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--bg-hover);
  color: inherit;
  transition: border-color 0.15s ease, transform 0.15s ease;
}

.rail-item:hover {
  border-color: color-mix(in srgb, var(--accent) 40%, var(--line));
  color: inherit;
  transform: translateY(-1px);
}

.rail-item--submission {
  border-left: 3px solid var(--warn);
}

.rail-item--report {
  border-left: 3px solid var(--accent);
}

.rail-item--failed_event,
.rail-item--finding {
  border-left: 3px solid var(--bad);
}

.rail-item__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 10.5px;
  color: var(--muted);
}

.rail-item__code {
  color: var(--text);
  font-weight: 650;
}

.rail-item__kind {
  font-weight: 600;
}

.rail-item__title {
  font-size: 12px;
  line-height: 1.45;
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.rail-empty {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--muted);
}

/* ---------- Session drawer ---------- */

.drawer-overlay {
  position: fixed;
  inset: 0;
  z-index: 50;
  display: flex;
  justify-content: flex-end;
  background: rgba(12, 10, 9, 0.36);
  backdrop-filter: blur(2px);
  animation: overlay-in 0.18s ease both;
}

@keyframes overlay-in {
  from { opacity: 0; }
  to { opacity: 1; }
}

.session-drawer {
  display: flex;
  flex-direction: column;
  width: min(440px, 94vw);
  height: 100%;
  overflow: hidden;
  border-left: 1px solid var(--line);
  background: var(--bg-elevated);
  box-shadow: -24px 0 60px -30px rgba(0, 0, 0, 0.5);
  animation: drawer-in 0.22s ease both;
}

@keyframes drawer-in {
  from { transform: translateX(20px); opacity: 0.6; }
  to { transform: translateX(0); opacity: 1; }
}

.drawer-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 20px 20px 16px;
  border-bottom: 1px solid var(--line);
  background: linear-gradient(180deg, var(--accent-soft), transparent);
}

.drawer-title {
  display: flex;
  align-items: center;
  gap: 8px;
}

.drawer-code {
  color: var(--accent);
  font-size: 12px;
  font-weight: 700;
}

.drawer-head h2 {
  margin: 5px 0 0;
  font-size: 18px;
  font-weight: 720;
  letter-spacing: -0.02em;
}

.drawer-loading {
  margin: 16px;
}

.drawer-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
  padding: 16px 20px 8px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.drawer-section h3 {
  display: flex;
  align-items: center;
  gap: 7px;
  margin: 0 0 8px;
  font-size: 12.5px;
  font-weight: 680;
  color: var(--text-soft);
}

.drawer-goal {
  margin: 0;
  color: var(--text);
  font-size: 13px;
  line-height: 1.65;
}

.drawer-summary {
  margin: 8px 0 0;
  padding: 9px 11px;
  border-radius: 10px;
  background: var(--bg-hover);
  border: 1px solid var(--line);
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.65;
  white-space: pre-wrap;
}

.drawer-stats {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
  margin: 0;
}

.drawer-stats div {
  padding: 9px 10px;
  border: 1px solid var(--line);
  border-radius: 11px;
  background: var(--bg-hover);
}

.drawer-stats dt {
  color: var(--muted);
  font-size: 10.5px;
}

.drawer-stats dd {
  margin: 2px 0 0;
  color: var(--text);
  font-size: 13px;
  font-weight: 650;
}

.drawer-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.drawer-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  padding: 9px 10px;
  border: 1px solid var(--line);
  border-radius: 11px;
  background: var(--bg-hover);
  color: inherit;
  text-align: left;
  cursor: pointer;
  font: inherit;
  transition: border-color 0.15s ease, transform 0.15s ease;
}

.drawer-item:hover {
  border-color: color-mix(in srgb, var(--accent) 40%, var(--line));
  transform: translateY(-1px);
}

.drawer-item--row {
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.drawer-item__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11.5px;
  color: var(--muted);
}

.drawer-item__title {
  font-size: 12.5px;
  font-weight: 550;
  line-height: 1.45;
}

.drawer-item__trace {
  color: var(--accent);
  font-size: 11px;
  font-weight: 600;
}

.drawer-memories {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.drawer-memories li {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 11px;
  background: var(--bg-hover);
  color: var(--text-soft);
  font-size: 12.5px;
  line-height: 1.6;
}

.drawer-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 12px 20px 16px;
  border-top: 1px solid var(--line);
  background: var(--bg-hover);
}

.drawer-foot__kind {
  margin-left: auto;
  font-size: 11px;
}

@media (max-width: 1280px) {
  .chat-page {
    grid-template-columns: 250px minmax(0, 1fr);
  }

  .chat-rail {
    display: none;
  }
}

@media (max-width: 900px) {
  .chat-page {
    grid-template-columns: 1fr;
    height: auto;
    min-height: 0;
  }

  .conversations {
    max-height: 260px;
  }

  .chat-panel {
    height: 72vh;
    min-height: 480px;
  }

  .composer__hint {
    display: none;
  }
}
</style>
