<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useDialog, useMessage } from "naive-ui";
import { errorText, isNotFound } from "../api";
import {
  attachSessionThread,
  createAgentThread,
  detachSessionThread,
  deliverAgentWork,
  previewPath,
  fetchAgentSessions,
  fetchAgentSession,
  fetchAgentThread,
  fetchAgentThreads,
  fetchAgentTodos,
  answerAgentQuestion,
  postAgentMessage,
  updateAgentThread,
  type AgentMessage,
  type RequestMode,
  type AgentProjectSession,
  type AgentProjectSessionDetail,
  type AgentThreadDetail,
  type AgentTodoList,
  type ThreadWork,
} from "../coreApi";
import ErrorBar from "../components/ErrorBar.vue";
import Icon from "../components/Icon.vue";
import { usePhone } from "../phone";
import MobileSheet from "../components/MobileSheet.vue";
import TraceRail from "../components/TraceRail.vue";
import StatusTag from "../components/StatusTag.vue";
import { deliveryLabels, workStatusLabel, workTone } from "../labels";
import { useConsoleStore } from "../store";
import { filterHistory, linkedWorks, questionLabel, useQuestionQueue, type HistoryThread } from "../chatHistory";
import { formatShort } from "../time";

const phone = usePhone();
const more = ref(false);
const recipientOpen = ref(false);
const narrow = window.matchMedia("(max-width: 1100px)");
const isNarrow = ref(narrow.matches);
const historyOpen = ref(!narrow.matches);
const traceOpen = ref(!narrow.matches);
const rail = ref<InstanceType<typeof TraceRail>>();
function resizePanels() {
  isNarrow.value = narrow.matches;
  historyOpen.value = !narrow.matches;
  traceOpen.value = !narrow.matches;
}
function closePanels() {
  if (isNarrow.value) historyOpen.value = traceOpen.value = false;
}
async function traceTask(code: string) {
  traceOpen.value = true;
  await nextTick();
  rail.value?.show(code);
}

const route = useRoute();
const router = useRouter();
const dialog = useDialog();
const message = useMessage();
const store = useConsoleStore();
const canChat = computed(() => store.can("agent.chat"));
const canOperate = computed(() => store.can("work.operate"));
const canReview = computed(() => store.can("work.review"));
const retrying = ref(new Set<string>());

const unavailable = ref(false);
const threads = ref<HistoryThread[]>([]);
const activeThread = ref<AgentThreadDetail | null>(null);
const messages = ref<AgentMessage[]>([]);
const todos = ref<AgentTodoList | null>(null);
const availableSessions = ref<AgentProjectSession[]>([]);
const showArchived = ref(false);
const search = ref("");

const toRouter = ref(true);
const pending = ref(false);
const loading = ref(true);
const error = ref<string | null>(null);
const notice = ref<string | null>(null);
const scroller = ref<HTMLElement | null>(null);
const queue = useQuestionQueue();
const { active: activeCard, cards, state: answerState } = queue;
const activeQuestion = computed(() => activeCard.value?.question);
const questionDialog = ref<HTMLElement | null>(null);

const drawerOpen = ref(false);
const drawerLoading = ref(false);
const drawerError = ref<string | null>(null);
const drawerCode = ref("");
const drawerDetail = ref<AgentProjectSessionDetail | null>(null);

let alive = true;
let timer: number | undefined;
let pendingUntil = 0;
let sequence = 0;

const routeThreadId = computed(() => (typeof route.params.threadId === "string" ? route.params.threadId : ""));
const targetProjectId = computed(() => typeof route.query.target === "string" ? route.query.target.trim() : "");
const projects = computed(() => store.projects);
const targetTitle = computed(() => projects.value.find(p => p.id === targetProjectId.value)?.title || targetProjectId.value);
// A message belongs to the selected conversation and target, including an explicit broadcast.
const drafts = ref(new Map<string, { text: string; mode?: RequestMode }>());
const inFlight = ref(new Set<string>());
const messageKey = (thread: string, target: string) => JSON.stringify([thread, target]);
const composer = computed(() => messageKey(routeThreadId.value, targetProjectId.value));
const input = computed(() => drafts.value.get(composer.value));
const requestMode = computed<RequestMode>({
  get: () => input.value?.mode
    ?? (activeThread.value?.channel === "feedback:forum" ? "investigate" : "auto"),
  set: mode => {
    drafts.value.set(composer.value, { text: input.value?.text ?? "", mode });
    if (mode !== "auto") toRouter.value = true;
  },
});
const modeHint = computed(() => {
  if (requestMode.value === "investigate") return "仅分析现有记录，给出证据和建议，不派工";
  if (requestMode.value === "plan") return "先出方案，在审批卡上批准后才会实施";
  if (cards.value.some(card => card.question.report_id)) return "请在审批卡上决定方案，聊天消息不会批准方案";
  return "";
});
const sending = computed(() => inFlight.value.has(composer.value));
const draft = computed({
  get: () => input.value?.text ?? "",
  set: (value: string) => {
    if (value || input.value?.mode) drafts.value.set(composer.value, { text: value, mode: input.value?.mode });
    else drafts.value.delete(composer.value);
  },
});
const creating = ref(false);
let historySequence = 0;
const visibleThreads = computed(() => filterHistory(threads.value, search.value, showArchived.value));
const activeSessions = computed(() => availableSessions.value.filter((item) => item.status === "active"));
const todoCount = computed(() => todos.value?.counts?.total ?? 0);
function isMine(item: AgentMessage) {
  if (item.role !== "user") return false;
  const me = store.user;
  const author = (item.author || "").trim();
  if (!me || !author) return false;
  return [me.name, me.email, me.sub].filter(Boolean).includes(author);
}
function messageAuthor(item: AgentMessage) {
  if (item.feedback) return "论坛反馈";
  if (item.role === "system") return "系统通知";
  if (item.role === "assistant") return "调度助手";
  if (isMine(item)) return "你";
  const author = (item.author || "").trim();
  if (author) return author;
  return item.channel ? `外部消息 · ${item.channel}` : "其他用户";
}
const attachableSessions = computed(() => {
  const attached = new Set((activeThread.value?.sessions ?? []).map((item) => item.code));
  return activeSessions.value.filter((item) => !attached.has(item.code));
});
const recipient = computed(() => {
  const thread = activeThread.value;
  if (!thread?.subscriptions?.length || thread.id !== routeThreadId.value) return "";
  const target = targetProjectId.value;
  if (!target) return `全部执行会话（${thread.subscriptions.length}）`;
  const works = new Set(thread.works?.filter(work => work.project === target).map(work => work.id));
  const count = thread.subscriptions.filter(sub => works.has(sub.work_id)).length;
  return count ? `${targetTitle.value} 的执行会话（${count}）` : "";
});
const byMessage = computed(() => linkedWorks(activeThread.value));
const previews = computed(() => (activeThread.value?.works ?? []).flatMap(work =>
  work.preview ? [{ work, version: work.preview }] : [],
));
async function retryPreview(work: ThreadWork) {
  const version = work.preview;
  const thread = routeThreadId.value;
  if (!version || !canReview.value || retrying.value.has(work.id)) return;
  retrying.value.add(work.id);
  try {
    await deliverAgentWork(work.code, "preview", version);
  } catch (err) {
    if (alive && thread === routeThreadId.value) message.error(work.code + " · " + errorText(err));
  } finally {
    retrying.value.delete(work.id);
    if (alive && thread === routeThreadId.value) {
      await loadThreadMessages(thread).catch(err => message.error(errorText(err)));
    }
  }
}

function todoCountForThread(threadId: string): number {
  return (todos.value?.todos ?? []).filter((item) => item.thread_id === threadId).length;
}

async function scrollBottom() {
  await nextTick();
  if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight;
}

async function loadRail() {
  try {
    const body = await fetchAgentTodos();
    if (!alive) return;
    todos.value = body;
    unavailable.value = false;
  } catch (err) {
    if (!alive) return;
    if (isNotFound(err)) unavailable.value = true;
  }
}

async function refreshThreads() {
  const seq = ++historySequence;
  try {
    const history = await fetchAgentThreads(60, showArchived.value);
    if (!alive || seq !== historySequence) return;
    threads.value = history.threads;
    const first = history.threads[0];
    if (!phone.value && !routeThreadId.value && first && !activeThread.value && !draft.value && !creating.value) {
      await router.replace(threadPath(first.id));
    } else if (!routeThreadId.value && !activeThread.value) {
      loading.value = false;
    }
  } catch (err) {
    if (!alive || seq !== historySequence) return;
    threads.value = [];
    if (isNotFound(err)) unavailable.value = true;
    else error.value = errorText(err);
    if (!routeThreadId.value) loading.value = false;
  }
}

async function loadThreadMessages(threadId: string, forceScroll = false) {
  if (threadId !== routeThreadId.value) return;
  const seq = ++sequence;
  const detail = await fetchAgentThread(threadId);
  if (!alive || seq !== sequence || routeThreadId.value !== threadId) return;
  const el = scroller.value;
  const follow = !el || el.scrollHeight - el.scrollTop - el.clientHeight < 72;
  const latest = detail.messages.at(-1);
  const changed = latest?.id !== messages.value.at(-1)?.id
    || detail.works?.some(w => w.preview && !previews.value.some(p =>
      p.version.submission_id === w.preview?.submission_id && p.version.state === w.preview.state));
  activeThread.value = detail;
  messages.value = detail.messages;
  queue.sync(threadId, detail.questions);
  const requested = route.query.question;
  if (typeof requested === "string" && requested) {
    if (!queue.open(requested)) {
      queue.defer(true);
      message.info("这条问题已不在待办中，请查看最新记录。");
    }
    // Consume the inbox link once. Polling must not reopen a deferred card.
    void router.replace({ path: route.path, query: { ...route.query, question: undefined } });
  }
  loading.value = false;
  if (pending.value && (Date.now() >= pendingUntil || latest?.role === "assistant")) pending.value = false;
  if (forceScroll || (changed && follow)) await scrollBottom();
}

function threadPath(id: string) {
  return { path: "/chat/" + encodeURIComponent(id), query: { target: targetProjectId.value || undefined } };
}

async function selectThread(threadId: string, push = true) {
  closePanels();
  if (push) {
    if (routeThreadId.value !== threadId) await router.push(threadPath(threadId));
    return;
  }
  loading.value = true;
  try {
    await loadThreadMessages(threadId, true);
  } catch (err) {
    if (!alive || threadId !== routeThreadId.value) return;
    loading.value = false;
    if (isNotFound(err)) await router.replace("/chat");
    else error.value = errorText(err);
  }
}

function openHistoryThread(thread: HistoryThread) {
  void selectThread(thread.id);
}

function beginThread() {
  void newThread();
}

async function newThread() {
  if (!canChat.value || creating.value) return;
  const source = composer.value;
  creating.value = true;
  try {
    const { thread } = await createAgentThread("");
    if (!alive || composer.value !== source) return;
    search.value = "";
    if (routeThreadId.value !== thread.id) await router.push(threadPath(thread.id));
    await refreshThreads();
    notice.value = null;
  } catch (err) {
    error.value = errorText(err);
  } finally {
    creating.value = false;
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
    content: archiving ? "归档后不再出现在默认列表里，消息与关联的任务组仍保留。" : "恢复后重新出现在对话列表里。",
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
    message.success("已关联任务组");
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
  if (code) {
    recipientOpen.value = false;
    await attachSession(code);
  }
}

function openWork(code: string) {
  drawerOpen.value = false;
  void router.push({ path: `/works/${encodeURIComponent(code)}`, query: { tab: "trace" } });
}

function openThread(threadId: string) {
  drawerOpen.value = false;
  void selectThread(threadId);
}

function clearTarget() {
  const general = messageKey(routeThreadId.value, "");
  if (input.value && !sending.value && !inFlight.value.has(general) && !drafts.value.get(general)?.text) {
    drafts.value.set(general, { text: draft.value, mode: requestMode.value });
    drafts.value.delete(composer.value);
  }
  return router.replace({ path: route.path, query: { ...route.query, target: undefined } });
}

function switchQuestion(event: Event) {
  queue.open((event.target as HTMLSelectElement).value);
}

async function submitQuestion() {
  const question = activeQuestion.value;
  if (!question || routeThreadId.value !== question.thread_id) return;
  const threadId = question.thread_id;
  try {
    if (!await queue.submit(answerAgentQuestion)) return;
  } catch (err) {
    if (alive && routeThreadId.value === threadId) {
      message.error([question.work_code, errorText(err)].filter(Boolean).join(" · "));
    }
    return;
  }
  if (!alive || routeThreadId.value !== threadId) return;
  pending.value = true;
  pendingUntil = Date.now() + 30000;
  void refreshThreads();
  try {
    await loadThreadMessages(threadId, !activeCard.value);
  } catch (err) {
    if (alive && routeThreadId.value === threadId) error.value = errorText(err);
  }
  if (alive && routeThreadId.value === threadId) {
    window.clearTimeout(timer);
    timer = window.setTimeout(poll, 1500);
  }
}

async function investigateFeedback(item: AgentMessage) {
  const { feedback, event_id: eventId, thread_id: id } = item;
  if (!feedback || !eventId || routeThreadId.value !== id || !canChat.value || sending.value || pending.value) return;
  const key = composer.value;
  inFlight.value.add(key);
  error.value = notice.value = null;
  try {
    const label = { post: "帖子", comment: "评论", reply: "回复" }[feedback.kind];
    await postAgentMessage(id, `只读排查「${feedback.project_title}」${label} #${feedback.item_id}，请列出证据、未知项和验证建议。`,
      true, feedback.project, "investigate", eventId);
    if (!alive || composer.value !== key) return;
    pending.value = true;
    pendingUntil = Date.now() + 30000;
    await loadThreadMessages(id, true);
  } catch (err) {
    if (alive && composer.value === key) error.value = errorText(err);
  } finally {
    inFlight.value.delete(key);
  }
}

async function send() {
  const body = draft.value.trim();
  if (!body || sending.value || !canChat.value || loading.value) return;
  error.value = notice.value = null;
  let key = composer.value;
  inFlight.value.add(key);
  let id = routeThreadId.value;
  const mode = requestMode.value;
  const viaRouter = mode !== "auto" || toRouter.value || !recipient.value;
  const target = targetProjectId.value;
  const destination = targetTitle.value;
  try {
    if (!id) {
      const created = await createAgentThread("");
      if (!alive || composer.value !== key) return;
      id = created.thread.id;
      inFlight.value.delete(key);
      key = messageKey(id, target);
      inFlight.value.add(key);
      drafts.value.set(key, { text: draft.value, mode });
      drafts.value.delete(composer.value);
      await selectThread(id);
      if (!alive || composer.value !== key) return;
    }
    const result = mode === "auto"
      ? await postAgentMessage(id, body, viaRouter, target)
      : await postAgentMessage(id, body, true, target, mode);
    if (drafts.value.get(key)?.mode) drafts.value.set(key, { text: "", mode });
    else drafts.value.delete(key);
    if (!alive || composer.value !== key) return;
    if (target && mode === "auto") await clearTarget();
    if (!alive || routeThreadId.value !== id || (mode === "auto" && targetProjectId.value)) return;
    const direct = !viaRouter && result.event.status === "done" && !result.event.payload?.to_router;
    toRouter.value = true;
    if (direct) notice.value = `补充说明已发送给${destination ? destination + " 的" : ""}执行会话。下一条消息将交给调度助手。`;
    else if (!viaRouter && result.event.status === "pending") notice.value = "补充说明已交给调度助手处理。";
    pending.value = !direct;
    pendingUntil = Date.now() + 30000;
    await Promise.all([loadThreadMessages(id, true), refreshThreads(), loadRail()]);
    if (pending.value && alive && id === routeThreadId.value && !targetProjectId.value) {
      window.clearTimeout(timer);
      timer = window.setTimeout(poll, 1500);
    }
  } catch (err) {
    if (alive && composer.value === key) error.value = errorText(err);
  } finally {
    inFlight.value.delete(key);
  }
}

function enter(event: KeyboardEvent) {
  if (phone.value || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  void send();
}

function refresh() {
  error.value = notice.value = null;
  void loadRail();
  void refreshThreads();
  if (routeThreadId.value) void selectThread(routeThreadId.value, false);
}

function onKeydown(event: KeyboardEvent) {
  if (event.key !== "Escape") return;
  if (activeCard.value && canChat.value) {
    queue.defer(true);
    return;
  }
  if (more.value || recipientOpen.value) return;
  if (drawerOpen.value) closeSessionDrawer();
  else closePanels();
}

watch(routeThreadId, value => {
  activeThread.value = null;
  messages.value = [];
  queue.sync("");
  pending.value = false;
  toRouter.value = true;
  error.value = notice.value = null;
  more.value = recipientOpen.value = false;
  closePanels();
  closeSessionDrawer();
  if (value) void selectThread(value, false);
  else loading.value = false;
});

watch(() => activeQuestion.value?.id, async id => {
  if (!id || !canChat.value) return;
  if (isNarrow.value) traceOpen.value = false;
  await nextTick();
  questionDialog.value?.focus();
});
watch(() => route.query.question, id => {
  if (id && activeThread.value?.id === routeThreadId.value) {
    void selectThread(routeThreadId.value, false);
  }
});
watch(targetProjectId, () => {
  toRouter.value = true;
  recipientOpen.value = false;
  error.value = notice.value = null;
});
watch(showArchived, () => void refreshThreads());
watch(recipient, value => { if (!value) toRouter.value = true; });

async function poll() {
  if (!document.hidden && !sending.value && !loading.value) {
    if (routeThreadId.value) {
      try {
        await loadThreadMessages(routeThreadId.value);
      } catch {
        if (Date.now() >= pendingUntil) pending.value = false;
      }
    }
    if (!pending.value && alive) void loadRail();
  }
  if (alive) {
    window.clearTimeout(timer);
    timer = window.setTimeout(poll, pending.value ? 1600 : 5000);
  }
}

onMounted(() => {
  refresh();
  if (canOperate.value) void loadAttachOptions();
  narrow.addEventListener("change", resizePanels);
  window.addEventListener("keydown", onKeydown);
  timer = window.setTimeout(poll, 3000);
});

onBeforeUnmount(() => {
  alive = false;
  narrow.removeEventListener("change", resizePanels);
  window.removeEventListener("keydown", onKeydown);
  window.clearTimeout(timer);
});
</script>

<template>
  <ErrorBar v-if="unavailable" message="暂时无法连接服务" @retry="refresh" />
  <section v-else class="desk" :inert="drawerOpen">
    <button v-if="isNarrow && ((!phone && historyOpen) || traceOpen)" class="shade" aria-label="关闭侧栏" @click="closePanels" />
    <aside v-if="phone ? !routeThreadId : historyOpen" class="history" :inert="phone && traceOpen" aria-label="对话列表">
      <header>
        <Icon v-if="phone" name="flock" :size="27" /><h2>对话</h2>
        <button v-if="phone" class="icon-btn" title="全部待办" @click="traceOpen = true; $nextTick(() => rail?.showInbox())">
          <Icon name="inbox" :size="22" /><b v-if="todoCount">{{ todoCount }}</b>
        </button>
        <button v-if="canChat" class="btn btn--primary btn--sm" @click="beginThread" :disabled="creating || sending">
          <Icon name="compose" :size="16" weight="bold" />新对话
        </button>
        <button v-if="isNarrow && !phone" class="icon-btn" title="关闭" @click="closePanels"><Icon name="close" /></button>
      </header>
      <div class="search">
        <Icon name="search" :size="16" />
        <input v-model="search" type="search" aria-label="搜索对话" placeholder="搜索对话" />
      </div>
      <ErrorBar v-if="phone && error" :message="error" @retry="refresh" />
      <div class="list">
        <button v-for="thread in visibleThreads" :key="thread.id" class="thread"
          :disabled="creating || sending"
          :aria-current="thread.id === routeThreadId ? 'page' : undefined"
          @click="openHistoryThread(thread)">
          <span class="subject">{{ thread.title || "新对话" }}</span>
          <b v-if="todoCountForThread(thread.id)">{{ todoCountForThread(thread.id) }}</b>
          <small>{{ thread.archived_at ? "已归档" : "" }}</small>
          <time>{{ formatShort(thread.last_message_at, "刚刚", { blankZero: true }) }}</time>
        </button>
        <p v-if="!visibleThreads.length && !loading" class="muted">{{ search ? "未找到相关对话" : "还没有对话" }}</p>
      </div>
      <label class="archive"><input v-model="showArchived" type="checkbox" />显示已归档</label>
    </aside>
    <div v-if="!phone || routeThreadId" class="conversation" :inert="isNarrow && ((!phone && historyOpen) || traceOpen)">
      <header>
        <button v-if="phone" class="icon-btn" title="返回对话列表" @click="router.push('/chat')"><Icon name="back" :size="21" weight="bold" /></button>
        <button v-else class="icon-btn" title="对话列表" :aria-expanded="historyOpen" @click="historyOpen = !historyOpen">
          <Icon name="panel" />
        </button>
        <h1 :title="activeThread?.title">{{ activeThread?.title || "新对话" }}</h1>
        <span v-if="projects.length" class="target-project" :title="projects.map(p => p.title).join('、')">可调度 {{ projects.length }} 个项目</span>
        <template v-if="!phone">
          <button v-if="activeThread && canChat" class="icon-btn" title="重命名" @click="renameThread"><Icon name="edit" /></button>
          <button v-if="activeThread && canChat" class="icon-btn" :title="activeThread.archived_at ? '恢复对话' : '归档对话'" @click="archiveThread">
            <Icon name="archive" />
          </button>
          <button class="icon-btn" title="刷新" @click="refresh"><Icon name="refresh" /></button>
        </template>
        <button v-if="!traceOpen" class="btn btn--sm" title="后台追踪" @click="traceOpen = true">
          <Icon name="trace" :size="16" />追踪 <b v-if="todoCount">{{ todoCount }}</b>
        </button>
        <button v-if="phone" class="icon-btn" title="对话操作" @click="more = true"><Icon name="more" :size="24" weight="bold" /></button>
      </header>
      <MobileSheet v-if="phone && more" title="对话操作" @close="more = false">
        <div class="sheet-actions">
          <button @click="more = false; refresh()"><Icon name="refresh" />刷新对话</button>
          <button v-if="activeThread && canChat" @click="more = false; renameThread()"><Icon name="edit" />重命名</button>
          <button v-if="activeThread && canChat" @click="more = false; archiveThread()">
            <Icon name="archive" />{{ activeThread.archived_at ? "恢复对话" : "归档对话" }}
          </button>
        </div>
      </MobileSheet>
      <div v-if="!canChat" class="welcome">
        <h2>当前账号没有对话权限</h2><router-link to="/works">查看任务</router-link>
      </div>
      <template v-else>
        <div ref="scroller" class="stream">
          <div v-if="loading && !messages.length" class="welcome muted" role="status">正在读取对话…</div>
          <div v-else-if="!messages.length" class="welcome">
            <svg viewBox="0 0 280 100" aria-hidden="true">
              <circle cx="184" cy="44" r="23" fill="var(--brand)"/>
              <path v-for="i in 9" :key="i" :d="'M5 '+(74+i*2)+' Q70 '+(40+i*4)+' 124 '+(68+i*2)+' T275 '+(68+i*2)"
                fill="none" stroke="currentColor" stroke-width=".9" :opacity=".58-i*.05"/>
              <path d="M85 34q10-1 16 6 6-9 17-10M118 20q8-1 12 4 5-6 12-7M59 48q6-1 10 3 3-5 9-6"
                stroke="currentColor" stroke-width="2.6" fill="none" stroke-linecap="round"/>
            </svg>
            <h2>开始一段对话</h2>
            <p>说说要改什么，以及怎样才算完成。</p>
            <p v-if="projects.length" class="target-hint">可同时调度多个项目与仓库；不确定时调度助手会先确认</p>
          </div>
          <div v-else class="reading">
            <details v-if="activeThread?.summary" class="summary">
              <summary>对话摘要</summary>{{ activeThread.summary }}
            </details>
            <article v-for="item in messages" :key="item.id" :class="{ mine: isMine(item), system: item.role === 'system' }">
              <div class="byline">
                <Icon v-if="!isMine(item)" :name="item.role === 'system' ? 'info' : item.role === 'assistant' ? 'flock' : 'chat'" :size="23" />
                <strong>{{ messageAuthor(item) }}</strong>
                <time>{{ formatShort(item.created_at) }}</time>
              </div>
              <div class="body">{{ item.content }}</div>
              <div v-if="item.feedback" class="feedback">
                <p>{{ item.feedback.summary }}</p>
                <button v-if="canChat" type="button" class="btn" :disabled="sending || pending"
                  @click="investigateFeedback(item)">只读研判这条反馈</button>
                <span>仅分析这条反馈，不会启动执行者</span>
              </div>
              <button v-for="work in byMessage.get(item.id)" :key="work.id" class="linked"
                      @click="work.status === 'review' ? router.push('/works/' + encodeURIComponent(work.code)) : traceTask(work.code)">
                <Icon name="trace" :size="15" />{{ work.code }}<span>{{ [work.project_title || work.repository || work.project, work.title].filter(Boolean).join(" · ") }}</span>{{ workStatusLabel(work.status) }}<Icon name="right" :size="13" />
              </button>
            </article>
            <section v-for="{ work, version } in previews" :key="version.submission_id" class="chat-preview" aria-live="polite">
              <router-link :to="'/works/' + encodeURIComponent(work.code)">
                {{ [work.code, work.project_title || work.repository || work.project, work.title].filter(Boolean).join(" · ") }}
              </router-link>
              <div>
                <strong>{{ deliveryLabels[version.state] }}</strong>
                <code>{{ version.head_sha.slice(0, 8) }}</code>
                <span v-if="version.expires_at">{{ formatShort(version.expires_at) }} 回收</span>
              </div>
              <div v-if="version.reason">{{ version.reason }}</div>
              <div>
                <a v-if="canReview && version.state === 'ready'" class="btn btn--primary btn--sm" target="_blank"
                   rel="noopener noreferrer" :href="previewPath(work.code, version)">打开沙箱 ↗</a>
                <button v-if="canReview && ['expired', 'preview_failed'].includes(version.state)"
                        type="button" class="btn btn--sm" :disabled="retrying.has(work.id)" @click="retryPreview(work)">
                  {{ retrying.has(work.id) ? '正在重试…' : '重新启动沙箱' }}
                </button>
                <router-link :to="'/works/' + encodeURIComponent(work.code)">查看检查与验收</router-link>
              </div>
            </section>
            <p v-if="pending" class="pending" role="status"><Icon name="flock" />调度助手正在处理…</p>
          </div>
        </div>
        <div class="footer">
          <div v-if="cards.length && !activeCard && canChat" class="question-list" aria-label="待确认">
            <button v-for="card in cards" :key="card.question.id" type="button" class="question-pending"
              @click="queue.open(card.question.id)">
              <Icon name="info" :size="16" />
              <span>{{ questionLabel(card.question, activeThread?.works) }}</span>
              {{ card.busy ? "提交中…" : "打开确认" }}
            </button>
          </div>
          <div class="mode-row">
            <label>处理方式
              <select v-model="requestMode" aria-label="处理方式" :disabled="sending || loading">
                <option value="auto">自动调度</option>
                <option value="investigate">只读排查</option>
                <option value="plan">先出方案</option>
              </select>
            </label>
            <span v-if="modeHint">{{ modeHint }}</span>
          </div>
          <p v-if="phone && !toRouter && recipient" class="direct">本条消息发给{{ recipient }}</p>
          <p v-if="notice" class="muted" role="status">{{ notice }}</p>
          <ErrorBar v-if="error" :message="error" @retry="refresh" />
          <MobileSheet v-if="phone && recipientOpen" title="发送设置" @close="recipientOpen = false">
            <div class="sheet-actions">
              <button @click="toRouter = true; recipientOpen = false">
                <Icon name="flock" />调度助手 <Icon v-if="toRouter" name="check" />
              </button>
              <button v-if="recipient && requestMode === 'auto'" @click="toRouter = false; recipientOpen = false">
                <Icon name="trace" />{{ recipient }}
                <Icon v-if="!toRouter" name="check" />
              </button>
              <label v-if="canOperate && attachableSessions.length">
                <Icon name="folder" />关联任务组
                <select class="select" aria-label="关联已有任务组" @change="onAttachSelect">
                  <option value="">选择任务组</option>
                  <option v-for="s in attachableSessions" :key="s.code" :value="s.code">{{ s.title }}</option>
                </select>
              </label>
            </div>
          </MobileSheet>
          <form @submit.prevent="send">
            <div v-if="targetProjectId" class="target-chip">
              <Icon name="folder" :size="15" />
              <span>目标仓库 · {{ targetTitle }}</span>
              <button type="button" aria-label="移除目标仓库" title="不带目标仓库" :disabled="sending" @click="clearTarget">
                <Icon name="close" :size="13" />
              </button>
            </div>
            <button v-if="phone && (recipient || (canOperate && attachableSessions.length))"
              type="button" class="icon-btn recipient" title="发送设置" @click="recipientOpen = true">
              <Icon :name="toRouter ? 'add' : 'trace'" :size="20" />
            </button>
            <textarea v-model="draft" :rows="phone ? 1 : 2" aria-label="消息" :disabled="sending"
              :placeholder="toRouter || !recipient ? '给调度助手发消息…' : '给' + recipient + '补充说明…'"
              @keydown.enter.exact="enter"></textarea>
            <div class="bar">
              <template v-if="!phone">
                <Icon name="flock" :size="18" />
                <select v-if="recipient && requestMode === 'auto'" v-model="toRouter" aria-label="消息发送给">
                  <option :value="true">调度助手</option>
                  <option :value="false">{{ recipient }}</option>
                </select>
                <span v-else>调度助手</span>
                <label v-if="canOperate && activeThread && attachableSessions.length" class="attach">
                  <Icon name="add" :size="14" />关联任务组
                  <select aria-label="关联已有任务组" @change="onAttachSelect">
                    <option value="">选择任务组</option>
                    <option v-for="s in attachableSessions" :key="s.code" :value="s.code">{{ s.title }} · {{ s.code }}</option>
                  </select>
                </label>
              </template>
              <button type="submit" class="btn btn--primary" aria-label="发送" title="发送（Enter）" :disabled="loading || sending || !draft.trim()">
                <Icon name="send" :size="19" />
              </button>
            </div>
          </form>
        </div>
      </template>
    </div>
    <div v-if="activeCard && activeQuestion && canChat" :key="activeQuestion.id" class="question-overlay"
         @click.self="queue.defer(true)">
      <section ref="questionDialog" tabindex="-1" class="question-dialog" role="dialog" aria-modal="true" aria-labelledby="question-title">
        <p class="question-eyebrow">{{ activeQuestion.header || "需要确认" }}
          <span v-if="cards.length > 1"> · 共 {{ cards.length }} 条待确认</span>
        </p>
        <select v-if="cards.length > 1" class="select question-picker" aria-label="切换待确认问题"
                :value="activeQuestion.id" @change="switchQuestion">
          <option v-for="card in cards" :key="card.question.id" :value="card.question.id">
            {{ questionLabel(card.question, activeThread?.works) }}
          </option>
        </select>
        <p v-else-if="activeQuestion.work_code" class="question-target">{{ questionLabel(activeQuestion, activeThread?.works) }}</p>
        <h2 id="question-title">{{ activeQuestion.question }}</h2>
        <div v-if="activeQuestion.options.length" class="question-options">
          <label v-for="option in activeQuestion.options" :key="option.label"
            class="question-option" :class="{ on: activeCard.answers.includes(option.label) }">
            <input
              :type="activeQuestion.multi_select ? 'checkbox' : 'radio'"
              :name="'question-' + activeQuestion.id"
              :checked="activeCard.answers.includes(option.label)"
              :disabled="activeCard.busy"
              @change="queue.pick(option.label)"
            />
            <span>
              <b>{{ option.label }} <em v-if="option.recommended" class="question-rec">推荐</em></b>
              <small v-if="option.description">{{ option.description }}</small>
            </span>
          </label>
        </div>
        <label v-if="activeQuestion.allow_text" class="question-text">
          {{ answerState.needsNote ? '修改意见（必填）' : '补充说明' }}
          <textarea v-model="activeCard.text" rows="2" maxlength="1000" :required="answerState.needsNote" :disabled="activeCard.busy"
            :placeholder="answerState.needsNote ? '请说明方案需要如何调整' : '可选：补充回答或说明'"></textarea>
        </label>
        <footer class="question-actions">
          <button v-if="cards.length > 1" type="button" class="btn" @click="queue.defer(true)">全部暂缓</button>
          <button type="button" class="btn" @click="queue.defer()">稍后回答</button>
          <button type="button" class="btn btn--primary" :disabled="activeCard.busy || !answerState.complete"
            @click="submitQuestion">{{ activeCard.busy ? "提交中…" : answerState.submitLabel }}</button>
        </footer>
      </section>
    </div>
    <TraceRail v-if="traceOpen" ref="rail" :key="routeThreadId" class="tracking"
      :thread="activeThread" :todos="todos" @project="openSessionDrawer" @close="traceOpen = false" />
  </section>
  <div v-if="drawerOpen" class="drawer-overlay" @click.self="closeSessionDrawer">
    <aside class="session-drawer" role="dialog" aria-modal="true" aria-label="任务组详情">
      <header class="drawer-head">
        <div>
          <p class="eyebrow">对话 → 任务组</p>
          <div class="drawer-title">
            <span class="mono drawer-code">{{ drawerDetail?.session.code ?? drawerCode }}</span>
            <StatusTag
              v-if="drawerDetail"
              :status="drawerDetail.session.status"
              :label="drawerDetail.session.status === 'active' ? '进行中' : '已归档'"
              :tone="drawerDetail.session.status === 'active' ? 'ok' : 'neutral'"
            />
          </div>
          <h2>{{ drawerDetail?.session.title || "任务组" }}</h2>
        </div>
        <button type="button" class="icon-btn" title="关闭" @click="closeSessionDrawer">×</button>
      </header>

      <div v-if="drawerLoading" class="callout drawer-loading" aria-busy="true">正在读取任务组…</div>
      <ErrorBar v-else-if="drawerError" :message="drawerError" @retry="refreshDrawer" />

      <div v-else-if="drawerDetail" class="drawer-body">
        <section v-if="drawerDetail.session.goal || drawerDetail.session.summary" class="drawer-section">
          <h3>目标与摘要</h3>
          <p v-if="drawerDetail.session.goal" class="drawer-goal">{{ drawerDetail.session.goal }}</p>
          <p v-if="drawerDetail.session.summary" class="drawer-summary">{{ drawerDetail.session.summary }}</p>
        </section>

        <dl class="drawer-stats">
          <div>
            <dt>任务</dt>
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
            任务
            <span class="chip">{{ drawerDetail.works.length }}</span>
          </h3>
          <ul v-if="drawerDetail.works.length" class="drawer-list">
            <li v-for="work in drawerDetail.works" :key="work.id">
              <button type="button" class="drawer-item" @click="openWork(work.code)">
                <span class="drawer-item__top">
                  <span class="drawer-item__title">{{ work.title }}</span>
                  <StatusTag :status="work.status" :label="workStatusLabel(work.status)" :tone="workTone(work.status)" />
                </span>
                <span class="drawer-item__trace">查看执行轨迹 <Icon name="next" :size="14" /></span>
              </button>
            </li>
          </ul>
          <p v-else class="rail-empty">这个任务组还没有任务。</p>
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
          <p v-else class="rail-empty">还没有关联的对话。</p>
        </section>

        <section class="drawer-section">
          <h3>
            任务组记忆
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
            查看组内任务
          </router-link>
          <button
            v-if="canOperate && activeThread && (activeThread.sessions ?? []).some((s) => s.code === drawerDetail!.session.code)"
            type="button"
            class="btn btn--sm btn--danger"
            @click="detachSession(drawerDetail!.session.code)"
          >
            从当前对话解除关联
          </button>
        </footer>
      </div>
    </aside>
  </div>
</template>

<style scoped>
.target-hint{margin-top:6px;font-size:12px;color:var(--muted)}
.target-chip{display:flex;align-items:center;gap:6px;margin-bottom:8px;padding:5px 9px;border:1px solid var(--line);border-radius:9px;background:var(--bg-sunken);color:var(--text-soft);font-size:12.5px;width:fit-content;max-width:100%}
.target-chip button{display:inline-flex;align-items:center;justify-content:center;border:0;background:none;color:var(--muted);cursor:pointer;padding:2px}
.target-chip button:hover{color:var(--text)}
.question-list{display:grid;gap:6px;max-height:20dvh;overflow:auto;margin-bottom:6px}
.question-pending{display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:center;gap:6px;border:1px solid var(--line-strong);border-radius:10px;background:var(--bg-elevated);color:var(--text);font:inherit;font-size:12.5px;padding:8px 12px;cursor:pointer;text-align:left}
.question-pending span{overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.question-overlay{position:fixed;inset:0;z-index:120;background:rgba(0,0,0,.38);display:flex;align-items:center;justify-content:center;padding:18px}
.question-dialog{width:min(520px,100%);max-height:min(82dvh,640px);overflow:auto;background:var(--bg-elevated);border:1px solid var(--line-strong);border-radius:16px;padding:20px;display:grid;grid-template-columns:minmax(0,1fr);overflow-wrap:anywhere;gap:12px;box-shadow:0 18px 50px rgba(0,0,0,.28)}
.question-picker{width:100%;min-width:0;text-overflow:ellipsis}
.question-target{margin:0;font-size:13px;color:var(--text-soft)}
.question-eyebrow{margin:0;font-size:12px;letter-spacing:.04em;color:var(--muted)}
.question-dialog h2{margin:0;font-size:16px;line-height:1.55}
.question-options{display:grid;gap:8px}
.question-option{display:flex;align-items:flex-start;gap:10px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;cursor:pointer}
.question-option.on{border-color:var(--brand);background:var(--bg-hover)}
.question-option input{margin-top:3px}
.question-option span{display:grid;gap:3px}
.question-option b{font-size:13.5px;font-weight:600}
.question-option small{font-size:12px;color:var(--muted);line-height:1.5;white-space:normal}
.question-rec{font-style:normal;font-size:11px;font-weight:600;color:var(--brand);margin-left:4px}
.question-text{display:grid;gap:6px;font-size:12.5px;color:var(--muted)}
.question-text textarea{width:100%;box-sizing:border-box;font:inherit;font-size:13px;padding:8px 10px;border:1px solid var(--line);border-radius:10px;background:var(--bg-sunken);color:var(--text);resize:vertical}
.question-actions{display:flex;flex-wrap:wrap;justify-content:flex-end;gap:8px}

.history-filter { position: relative; display: grid; place-items: center; flex: none; width: 34px; height: 34px; margin: -8px -8px -8px 0; border-radius: 6px; }
.history-filter select { position: absolute; inset: 0; opacity: 0; width: 100%; cursor: pointer; }
.history-filter:hover, .history-filter:focus-within { color: var(--text); background: var(--bg-hover); }
.scope-chip, .history-retry { display: flex; align-items: center; gap: 5px; align-self: flex-start; max-width: calc(100% - 28px); margin: 0 14px 10px; padding: 5px 9px; border: 0; background: var(--bg-hover); color: var(--text); cursor: pointer; border-radius: 8px; font-size: 12px; }
.target-project { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.history-retry { color: var(--warn); }
.target-project { max-width: 30%; margin-right: 6px; font-size: 12px; color: var(--muted); }
.desk, .history, .conversation, header, .search, .archive, .bar, .attach, .byline, .linked, .pending {
  display: flex;
  align-items: center;
}
.desk { align-items: stretch; min-height: 0; flex: 1; position: relative; background: var(--bg-elevated); }
.history, .conversation { flex-direction: column; align-items: stretch; min-width: 0; }
.history { width: clamp(226px, 18vw, 290px); background: var(--bg); border-right: 1px solid var(--line); }
.tracking { width: clamp(315px, 24vw, 410px); }
.history, .tracking { flex: none; }
header { flex: none; height: 64px; border-bottom: 1px solid var(--line); padding: 0 16px; gap: 4px; }
h2, h1 { margin: 0 auto 0 0; font-size: 16px; font-weight: 650; }
h1, .subject, small, .linked span { text-overflow: ellipsis; overflow: hidden; white-space: nowrap; }
header button { flex: none; }
.search { gap: 7px; border: 1px solid var(--line); border-radius: 7px; background: var(--bg-elevated); color: var(--muted); padding: 8px 10px; margin: 14px; }
.search:focus-within, form:focus-within { border-color: var(--accent); }
.search input, textarea { width: 100%; background: transparent; color: inherit; border: 0; outline: none; }
.search input { min-width: 0; font-size: 13px; color: var(--text); }
.list { flex: 1; overflow: auto; padding: 0 9px; }
.list p { text-align: center; font-size: 13px; }
.thread {
  width: 100%; display: grid; grid-template-columns: minmax(0,1fr) auto; gap: 6px; border: none;
  padding: 12px 12px; margin: 2px 0 4px; border-radius: 8px; background: transparent; color: inherit;
  text-align: left; align-items: center; cursor: pointer;
}
.thread:hover { background: var(--bg-hover); }
.thread[aria-current] {
  background: var(--bg-elevated);
  box-shadow: 0 1px 4px #35250f0c, 0 0 0 1px var(--line);
}
.thread[aria-current] .subject { font-weight: 650; }
.subject { grid-row: 1; grid-column: 1 / -1; padding-right: 20px; font-size: 14px; line-height: 1.5; }
.thread b { grid-column: 2; grid-row: 1; justify-self: end; }
b { color: var(--warn); background: var(--warn-soft); padding: 0 5px; border-radius: 5px; font-size: 12px; }
small, time, .archive { color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.archive { gap: 6px; padding: 16px; border-top: 1px solid var(--line); cursor: pointer; }
.archive input { accent-color: var(--accent); }
.conversation { flex: 1; }
.stream { flex: 1; overflow-y: auto; }
.welcome { height: 100%; padding: 24px; display: flex; flex-direction: column; justify-content: safe center; align-items: center; text-align: center; }
.welcome svg { width: min(280px, 75%); color: var(--text-soft); margin-bottom: 20px; }
.welcome h2 { margin: 0; font-size: 22px; letter-spacing: .05em; }
.welcome p { color: var(--muted); margin: 8px 0; }
.reading, .footer { width: min(100%, 796px); margin: 0 auto; padding: 28px clamp(20px, 3.1vw, 48px); }
.summary { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 13px; color: var(--muted); margin-bottom: 26px; }
.summary summary { cursor: pointer; }
article { display: flex; flex-direction: column; align-items: flex-start; gap: 7px; margin-bottom: 30px; }
article:last-child { margin-bottom: 4px; }
.byline, .pending { gap: 8px; color: var(--muted); font-size: 13px; }
.byline strong { color: var(--text); }
.body { max-width: 100%; font-size: 15px; white-space: pre-wrap; line-height: 1.88; overflow-wrap: anywhere; }
.mine { align-items: flex-end; }
.mine .body { background: var(--bg-hover); padding: 11px 16px; border-radius: 14px 3px 14px 14px; max-width: 88%; }
.system .body, .system .byline { color: var(--muted); font-size: 13px; }
.mode-row, .mode-row label, .feedback { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.mode-row, .feedback span { color: var(--muted); font-size: 12px; }
.mode-row { margin: 0 2px 8px; }
.mode-row select { font-size: 13px; border-radius: 6px; padding: 4px 6px; color: var(--text);
  background: var(--bg-elevated); border: 1px solid var(--line); cursor: pointer; }
.feedback { margin-top: 8px; border-left: 3px solid var(--accent); padding: 3px 12px; }
.feedback p { flex-basis: 100%; font-size: 15px; line-height: 1.65; margin: 0 0 4px; overflow-wrap: anywhere; }
.linked {
  gap: 6px; background: none; color: var(--text-soft); font-size: 12px; cursor: pointer;
  border: 1px solid var(--line); padding: 6px 8px; border-radius: 6px; max-width: 100%; white-space: nowrap;
}
.linked svg:first-child { color: var(--brand); }
.linked:hover { background: var(--bg-hover); }
.chat-preview {
  margin: 14px 0; padding: 12px 14px; border: 1px solid var(--line); border-radius: 10px;
  font-size: 13px; overflow-wrap: anywhere; color: var(--text-soft);
}
.chat-preview > div { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-top: 8px; }
.chat-preview > a { color: var(--text); font-weight: 600; }
.chat-preview code, .chat-preview span { color: var(--muted); }
.footer { padding-top: 10px; }
form { padding: 14px 14px 11px; background: var(--bg-elevated); border: 1px solid var(--line-strong); border-radius: 15px; box-shadow: 0 4px 20px #4c31140b, 0 1px 4px #4c311407; }
textarea { resize: none; font-size: 15px; line-height: 1.65; field-sizing: content; min-height: 58px; max-height: 24dvh; }
textarea::placeholder { color: var(--faint); }
.bar { gap: 6px; color: var(--muted); font-size: 13px; }
.bar > svg { color: var(--accent); }
.bar select { color: var(--text-soft); font: inherit; border: 0; background: var(--bg-elevated); cursor: pointer; min-width: 0; }
.bar button { margin-left: auto; border-radius: 50%; width: 35px; height: 35px; padding: 0; flex: none; }
.bar button:not(:disabled) { background: var(--brand); color: #fff; }
.bar button:disabled { color: var(--muted); background: var(--bg-sunken); opacity: 1; }
.attach { position: relative; margin-left: 6px; gap: 3px; font-size: 12px; white-space: nowrap; padding: 4px; }
.attach select { position: absolute; inset: 0; opacity: 0; width: 100%; }
.attach:hover, .attach:focus-within { color: var(--accent); background: var(--bg-hover); }
@media (max-width: 1100px) {
  .history, .tracking { z-index: 5; position: absolute; top: 0; bottom: 0; width: min(360px, 92%); }
  .tracking { right: 0; }
  .shade { position: absolute; inset: 0; background: #221e1a44; border: none; z-index: 4; }
}
@media (max-width: 620px) {
  header { padding: 0 8px; height: 54px; gap: 0; }
  h1 { font-size: 14px; }
  .reading { padding: 18px 16px; }
  .footer { padding: 8px 12px 12px; }
  .bar { gap: 3px; }
  .mine .body { max-width: 96%; }
  .bar select { max-width: 42vw; }
  .icon-btn { width: 30px; }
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
  height: auto;
  overflow-wrap: anywhere;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 20px 20px 16px;
  border-bottom: 1px solid var(--line);
  background: var(--bg-elevated);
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

@media (max-width: 800px) {
  .history { width: 100%; position: static; border-right: 0; }
  .history header { padding: 0 14px; gap: 9px; height: 58px; border-bottom: 0; }
  .history header h2 { font-size: 21px; }
  .history header .icon-btn { width: auto; min-width: 42px; gap: 2px; }
  .history .search { margin: 0 14px 10px; height: 40px; }
  .history .search input { font-size: 16px; }
  .list { padding: 0 14px; }
  .thread { border-radius: 0; background: var(--bg-elevated); margin: 0; border-bottom: 1px solid var(--line); padding: 12px 14px; gap: 4px; }
  .thread:first-child { border-radius: 12px 12px 0 0; }
  .thread:last-child { border-radius: 0 0 12px 12px; border: none; }
  .subject { font-size: 15px; font-weight: 550; }
  .archive { padding: 10px 16px; }
  .tracking { position: fixed; inset: auto 0 0; width: 100%; height: min(82dvh, 760px); border: 0;
    border-radius: 20px 20px 0 0; padding-bottom: env(safe-area-inset-bottom); }
  .shade { position: fixed; }
  .conversation header { height: 52px; padding: 0 4px; }
  .conversation h1 { font-size: 16px; }
  .conversation .icon-btn { width: 40px; height: 44px; }
  .conversation header .btn { min-height: 36px; border: none; background: var(--accent-soft); color: var(--accent); }
  .reading { padding: 16px; }
  article { margin-bottom: 20px; gap: 5px; }
  .body { line-height: 1.7; }
  .mine .body { padding: 9px 13px; }
  .linked { min-height: 34px; }
  .footer { padding: 6px 12px 10px; }
  form { display: flex; align-items: flex-end; gap: 8px; padding: 6px; border-radius: 23px; }
  textarea { flex: 1; padding: 5px 4px; min-width: 0; min-height: 36px; font-size: 16px; }
  textarea:first-child { padding-left: 12px; }
  .bar, .bar button { min-height: 36px; width: 36px; }
  .conversation button.recipient { width: 36px; height: 36px; border-radius: 50%; background: var(--bg-hover); }
  .direct { margin: 4px; color: var(--warn); font-size: 13px; }
  .sheet-actions .select { width: 60%; margin-left: auto; font-size: 16px; }
  .drawer-overlay { align-items: flex-end; }
  .session-drawer { width: 100%; height: 90dvh; border-radius: 20px 20px 0 0; padding-bottom: env(safe-area-inset-bottom); }
  .drawer-head { padding: 14px 16px; }
  .drawer-head .eyebrow { display: none; }
  .drawer-body { padding: 12px 16px; }
}
</style>
