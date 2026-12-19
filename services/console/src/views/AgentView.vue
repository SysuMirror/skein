<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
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
import { formatShort } from "../time";

interface RouterActionView {
  tool: string;
  label: string;
  summary: string;
  ticketId?: string;
  error?: string;
}

interface AgentMessage extends RouterMessageRecord {
  actions?: RouterActionView[];
  failed?: boolean;
}

const SUGGESTIONS = [
  "现在有什么要我处理？",
  "哪张单卡住了？",
  "节点都在吗？",
  "把最老的一张待派工单派给可用的仓库目标",
];

const TOOL_LABELS: Record<string, string> = {
  create_ticket: "建单",
  dispatch: "派工",
  cancel: "取消执行",
  inspect: "查看工单",
};

const route = useRoute();
const router = useRouter();
const store = useConsoleStore();
const canChat = computed(() => store.can("router.chat"));
const activeSession = ref<string>(
  typeof route.params.session === "string" ? route.params.session : "",
);
const messages = ref<AgentMessage[]>([]);
const draft = ref("");
const loading = ref(false);
const error = ref<string | null>(null);
const lastFailedText = ref<string | null>(null);
const scroller = ref<HTMLElement | null>(null);
const routerState = ref<RouterState | null>(null);
const pauseBusy = ref(false);
const modelDegraded = computed(
  () => routerState.value?.degraded_reason === "model_unavailable",
);
const lastModelError = computed(() => (routerState.value?.last_model_error ?? "").trim());
const pendingDecisions = computed(() => {
  const value = routerState.value?.pending_decisions;
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0) return 0;
  return value;
});
const modeLabel = computed(() => {
  const state = routerState.value;
  if (!state) return "状态未读取";
  if (state.mode === "off") return "未启用";
  if (state.paused) return "已暂停";
  return "运行中";
});
const blockedLabel = computed(() => {
  const reason = routerState.value?.blocked?.reason;
  if (!reason) return "";
  return reason === "active_cap" ? "全局并发已满" : "来源日预算已满";
});
const railCollapsed = ref(localStorage.getItem("skein.rail") === "collapsed");
let threadLoadSeq = 0;
let sendSeq = 0;

function toggleRail() {
  railCollapsed.value = !railCollapsed.value;
  localStorage.setItem("skein.rail", railCollapsed.value ? "collapsed" : "expanded");
}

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

async function scrollBottom() {
  await nextTick();
  if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight;
}

function newSessionId(): string {
  const uuid =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now().toString(16)}${Math.random().toString(16).slice(2)}`;
  return uuid.replace(/-/g, "").slice(0, 32);
}

async function loadThread() {
  const session = activeSession.value;
  const seq = ++threadLoadSeq;
  if (!session) {
    messages.value = [];
    return;
  }
  try {
    const body = await fetchRouterThread(session);
    if (activeSession.value !== session || seq !== threadLoadSeq) return;
    messages.value = body.messages;
    await scrollBottom();
  } catch {
    if (activeSession.value === session && seq === threadLoadSeq) messages.value = [];
  }
}

function formatActions(actions: unknown[], tools: string[]): RouterActionView[] {
  const out: RouterActionView[] = [];
  for (const raw of actions) {
    if (!raw || typeof raw !== "object") continue;
    const item = raw as Record<string, unknown>;
    const tool = typeof item.tool === "string" ? item.tool : "";
    const label = TOOL_LABELS[tool] ?? (tool || "操作");
    const errText = typeof item.error === "string" && item.error ? item.error : undefined;
    const nestedTicket =
      item.ticket && typeof item.ticket === "object"
        ? (item.ticket as Record<string, unknown>)
        : null;
    const ticketId =
      typeof item.ticket_id === "string" && item.ticket_id
        ? item.ticket_id
        : typeof nestedTicket?.id === "string" && nestedTicket.id
          ? nestedTicket.id
          : undefined;
    const parts: string[] = [];
    if (typeof nestedTicket?.code === "string" && nestedTicket.code) parts.push(nestedTicket.code);
    else if (ticketId) parts.push(ticketId.slice(0, 8));
    if (typeof item.repo_target === "string" && item.repo_target) parts.push(item.repo_target);
    if (item.cancelled === true) parts.push("已取消");
    else if (item.ok === true) parts.push("成功");
    if (errText) parts.push(errText);
    out.push({
      tool,
      label,
      summary: parts.join(" · ") || "已执行",
      ticketId,
      error: errText,
    });
  }
  if (!out.length && tools.length) {
    for (const tool of tools) {
      if (!tool) continue;
      out.push({ tool, label: TOOL_LABELS[tool] ?? tool, summary: "已执行" });
    }
  }
  return out;
}

async function send(text?: string, isRetry = false) {
  const message = (text ?? draft.value).trim();
  if (!message || loading.value) return;
  error.value = null;
  if (isRetry) {
    if (messages.value.length && messages.value[messages.value.length - 1].failed) {
      messages.value.pop();
    }
    const last = messages.value[messages.value.length - 1];
    if (!last || last.role !== "user" || last.content !== message) {
      messages.value.push({ role: "user", content: message });
    }
  } else {
    messages.value.push({ role: "user", content: message });
    draft.value = "";
  }
  let target = activeSession.value;
  if (!target) {
    target = newSessionId();
    activeSession.value = target;
    void router.replace(`/agent/${target}`);
  }
  threadLoadSeq += 1;
  const requestSeq = ++sendSeq;
  loading.value = true;
  await scrollBottom();
  try {
    const body = await sendRouterMessage(message, target);
    if (requestSeq !== sendSeq || activeSession.value !== target) return;
    lastFailedText.value = null;
    const actions = formatActions(
      Array.isArray(body.actions) ? body.actions : [],
      Array.isArray(body.tools) ? body.tools : [],
    );
    messages.value.push({
      role: "assistant",
      content: body.reply,
      actions: actions.length ? actions : undefined,
    });
  } catch (err) {
    if (requestSeq !== sendSeq || activeSession.value !== target) return;
    lastFailedText.value = message;
    error.value = err instanceof Error ? err.message : "Router 调用失败";
    messages.value.push({
      role: "assistant",
      content: "这次没连上模型或控制面，稍后再试。",
      failed: true,
    });
  } finally {
    if (requestSeq === sendSeq) {
      loading.value = false;
      if (activeSession.value === target) await scrollBottom();
    }
  }
}

function retryLast() {
  if (lastFailedText.value) {
    void send(lastFailedText.value, true);
    return;
  }
  error.value = null;
  if (canChat.value) {
    void loadThread();
    void loadState();
  }
}

watch(canChat, (allowed) => {
  if (allowed) {
    void loadThread();
    void loadState();
  }
});

watch(
  () => route.params.session,
  (value) => {
    const next = typeof value === "string" ? value : "";
    if (next === activeSession.value) return;
    activeSession.value = next;
    sendSeq += 1;
    loading.value = false;
    lastFailedText.value = null;
    error.value = null;
    messages.value = [];
    if (!canChat.value) return;
    void loadThread();
    void loadState();
  },
);

onMounted(() => {
  if (!canChat.value) return;
  void loadThread();
  void loadState();
});
</script>

<template>
  <section v-if="!store.can('router.chat')" class="agent agent--denied">
    <div class="denied">
      <h3>雁阵 Router</h3>
      <p>当前账号没有使用 Router 的权限：Router 以你的名义查询和操作，只对管理员开放。</p>
    </div>
  </section>
  <section v-else class="agent">
    <div class="agent__main">
      <div ref="scroller" class="agent__body">
        <div class="agent__thread">
          <div v-if="!messages.length" class="agent__welcome">
            <h3>今天要处理什么？</h3>
            <p class="agent__welcome-sub">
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
              <span>{{ message.role === "user" ? "你" : "雁阵 Router" }}</span>
              <span v-if="message.created_at" class="mono">
                {{ formatShort(message.created_at, "", { blankZero: true, unit: "seconds" }) }}
              </span>
            </div>
            <div class="bubble__text">{{ message.content }}</div>
            <ul v-if="message.actions?.length" class="bubble__actions" aria-label="执行的动作">
              <li
                v-for="(act, idx) in message.actions"
                :key="`${index}-${idx}`"
                class="bubble__action"
                :class="{ 'is-error': Boolean(act.error) }"
              >
                <span class="bubble__action-tag">{{ act.label }}</span>
                <span class="mono">{{ act.summary }}</span>
                <router-link
                  v-if="act.ticketId"
                  :to="`/tickets/${encodeURIComponent(act.ticketId)}`"
                  class="bubble__action-link"
                >
                  查看工单 →
                </router-link>
              </li>
            </ul>
          </article>

          <article v-if="loading" class="bubble bubble--agent">
            <div class="bubble__meta"><span>雁阵 Router</span></div>
            <div class="bubble__text muted">查一下…</div>
          </article>
        </div>
      </div>

      <error-bar v-if="error" :message="error" @retry="retryLast" />

      <form class="agent__compose" @submit.prevent="send()">
        <textarea
          v-model="draft"
          rows="2"
          placeholder="例如：现在哪张单卡住了？ / 把 SK-xxxx 派给 app"
          :disabled="loading"
          @keydown.enter.exact.prevent="send()"
        ></textarea>
        <div class="agent__compose-bar">
          <span class="agent__hint">Enter 发送 · Shift+Enter 换行</span>
          <button class="agent__send" type="submit" :disabled="loading || !draft.trim()">
            {{ loading ? "处理中" : "发送" }}
          </button>
        </div>
      </form>
    </div>

    <aside
      class="agent__rail"
      :class="{ 'agent__rail--collapsed': railCollapsed }"
      aria-label="Router 状态"
    >
      <div class="rail__head">
        <h3 class="rail__title">Router</h3>
        <button
          type="button"
          class="rail__collapse"
          :title="railCollapsed ? '展开' : '收起'"
          @click="toggleRail"
        >
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M9.5 3.5 5 8l4.5 4.5" />
          </svg>
        </button>
      </div>
      <div class="rail__body">

      <div class="rail__status">
        <span
          class="rail__dot"
          :class="{ 'is-paused': !routerState || routerState.paused || routerState.mode === 'off' }"
          aria-hidden="true"
        ></span>
        <span>自动派工 {{ modeLabel }}</span>
      </div>

      <template v-if="routerState">
        <dl class="rail__kv">
          <div>
            <dt>模式</dt>
            <dd>{{ routerState.effective_mode || routerState.mode }}</dd>
          </div>
          <div>
            <dt>在途</dt>
            <dd class="mono">{{ routerState.active_dispatches }} / {{ routerState.max_active || "∞" }}</dd>
          </div>
          <div>
            <dt>来源日预算</dt>
            <dd class="mono">{{ routerState.max_per_source_per_day || "不限" }}</dd>
          </div>
        </dl>

        <p v-if="blockedLabel" class="rail__blocked">{{ blockedLabel }}</p>

        <router-link v-if="pendingDecisions > 0" to="/inbox" class="rail__pending">
          待人工决策 <b class="mono">{{ pendingDecisions }}</b> →
        </router-link>

        <button
          type="button"
          class="rail__toggle"
          :class="{ 'is-primary': routerState.paused }"
          :disabled="pauseBusy || routerState.mode === 'off'"
          @click="togglePause"
        >
          {{ routerState.paused ? "恢复自动派工" : "暂停自动派工" }}
        </button>
      </template>
      <p v-else class="rail__muted">状态未读取。</p>

      <div v-if="modelDegraded" class="rail__alert">
        模型网关不可用，已降级为规则模式
        <details v-if="lastModelError" class="rail__error-detail">
          <summary>最近一次模型错误</summary>
          <pre>{{ lastModelError }}</pre>
        </details>
      </div>
      </div>
      <button
        v-if="railCollapsed"
        type="button"
        class="rail__mini"
        title="展开 Router 状态"
        @click="toggleRail"
      >
        <span
          class="rail__dot"
          :class="{ 'is-paused': !routerState || routerState.paused || routerState.mode === 'off' }"
          aria-hidden="true"
        ></span>
        <span class="rail__mini-label">Router</span>
      </button>
    </aside>
  </section>
</template>

<style scoped>
.agent {
  display: flex;
  justify-content: center;
  gap: 20px;
  height: calc(100vh - 60px);
  min-height: 480px;
}

.agent__main {
  flex: 0 1 780px;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.agent__body {
  flex: 1 1 auto;
  min-height: 0;
  overflow: auto;
  padding: 4px 2px 8px;
}

.agent__thread {
  max-width: 100%;
  margin: 0 auto;
}

/* 空态：Codex 式居中问候 */
.agent__welcome {
  max-width: 560px;
  margin: 16vh auto 0;
  text-align: center;
}

.agent__welcome h3 {
  margin: 0 0 8px;
  color: var(--text);
  font-size: 22px;
  font-weight: 600;
  line-height: 1.35;
}

.agent__welcome-sub {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.agent__suggestions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin-top: 20px;
}

.agent__suggestions button {
  padding: 5px 14px;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 12.5px/1.5 var(--sans);
  cursor: pointer;
}

.agent__suggestions button:hover,
.agent__suggestions button:focus-visible {
  border-color: var(--accent);
  color: var(--accent);
}

/* 消息气泡 */
.bubble {
  max-width: 100%;
  margin: 0 0 12px;
  padding: 12px 14px;
  border-radius: var(--radius);
}

.bubble--agent {
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  box-shadow: var(--shadow-1);
}

.bubble--user {
  width: fit-content;
  max-width: min(620px, 86%);
  margin-left: auto;
  background: var(--accent-soft);
}

.bubble__meta {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 6px;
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

.bubble--user .bubble__text {
  color: var(--text);
}

.bubble__actions {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 10px 0 0;
  padding: 0;
  list-style: none;
}

.bubble__action {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--bg-sunken);
  color: var(--text);
  font-size: 12px;
  line-height: 1.5;
}

.bubble__action.is-error {
  color: var(--bad);
}

.bubble__action-tag {
  font-size: 12px;
  font-weight: 600;
  color: var(--accent);
}

.bubble__action.is-error .bubble__action-tag {
  color: var(--bad);
}

.bubble__action-link {
  color: var(--accent);
  text-decoration: none;
}

.bubble__action-link:hover,
.bubble__action-link:focus-visible {
  text-decoration: underline;
}

/* 输入条 */
.agent__compose {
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

.agent__compose:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.agent__compose textarea {
  width: 100%;
  min-height: 52px;
  resize: vertical;
  padding: 2px;
  border: none;
  background: transparent;
  color: var(--text);
  font: 13.5px/1.6 var(--sans);
}

.agent__compose textarea::placeholder {
  color: #86909c;
}

.agent__compose textarea:focus {
  outline: none;
}

.agent__compose-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.agent__hint {
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.4;
}

.agent__send {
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

.agent__send:hover:not(:disabled) {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
}

.agent__send:disabled {
  opacity: 0.45;
  cursor: default;
}

/* 右侧窄栏 */
.agent__rail {
  flex: 0 0 240px;
  align-self: flex-start;
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 100%;
  overflow: auto;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
}

.rail__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.rail__collapse {
  width: 22px;
  height: 22px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  color: var(--muted);
  cursor: pointer;
}

.rail__collapse:hover {
  background: var(--bg-sunken);
  color: var(--text);
}

.rail__body {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 0;
}

.rail__mini {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 6px 0;
  border: none;
  background: none;
  color: var(--muted);
  cursor: pointer;
}

.rail__mini:hover {
  color: var(--text);
}

.rail__mini-label {
  writing-mode: vertical-rl;
  letter-spacing: 0.18em;
  font-size: 12px;
}

.agent__rail--collapsed {
  flex-basis: 40px;
  width: 40px;
  padding: 10px 0;
  align-items: center;
  overflow: visible;
}

.agent__rail--collapsed .rail__head,
.agent__rail--collapsed .rail__body {
  display: none;
}

.rail__title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
}

.rail__status {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--muted);
}

.rail__dot {
  width: 7px;
  height: 7px;
  flex: 0 0 auto;
  border-radius: 50%;
  background: var(--ok);
}

.rail__dot.is-paused {
  background: var(--warn);
}

.rail__kv {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 2px 0 0;
}

.rail__kv div {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
}

.rail__kv dt {
  color: var(--muted);
  font-size: 12px;
}

.rail__kv dd {
  margin: 0;
  color: var(--text);
  font-size: 12.5px;
}

.rail__blocked {
  margin: 0;
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  background: var(--warn-soft);
  color: var(--warn);
  font-size: 12px;
  line-height: 1.5;
}

.rail__pending {
  color: var(--accent);
  font-size: 12.5px;
  text-decoration: none;
}

.rail__pending:hover,
.rail__pending:focus-visible {
  text-decoration: underline;
}

.rail__toggle {
  padding: 6px 10px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 12.5px/1.4 var(--sans);
  cursor: pointer;
}

.rail__toggle:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.rail__toggle.is-primary {
  border-color: var(--accent);
  background: var(--accent);
  color: #fff;
}

.rail__toggle.is-primary:hover:not(:disabled) {
  background: var(--accent-hover);
}

.rail__toggle:disabled {
  opacity: 0.45;
  cursor: default;
}

.rail__muted {
  margin: 0;
  color: var(--muted);
  font-size: 12.5px;
}

.rail__alert {
  padding: 8px 10px;
  border: 1px solid color-mix(in srgb, var(--warn) 30%, transparent);
  border-radius: var(--radius-sm);
  background: var(--warn-soft);
  color: var(--warn);
  font-size: 12px;
  line-height: 1.55;
}

.rail__error-detail {
  margin-top: 4px;
}

.rail__error-detail summary {
  cursor: pointer;
}

.rail__error-detail pre {
  margin: 6px 0 0;
  max-height: 140px;
  overflow: auto;
  padding: 6px 8px;
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  white-space: pre-wrap;
  word-break: break-word;
  font: 11.5px/1.5 var(--mono);
}

/* 权限不足 */
.agent--denied {
  height: auto;
  align-items: flex-start;
}

.denied {
  max-width: 560px;
  margin: 10vh auto 0;
  text-align: center;
}

.denied h3 {
  margin: 0 0 8px;
  font-size: 18px;
  font-weight: 600;
  color: var(--text);
}

.denied p {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

@media (max-width: 1080px) {
  .agent__rail {
    flex-basis: 220px;
  }
}

@media (max-width: 900px) {
  .agent {
    flex-direction: column;
    height: auto;
    min-height: 0;
  }

  .agent__main {
    flex: 1 1 auto;
  }

  .agent__body {
    max-height: 56vh;
  }

  .agent__rail {
    flex: 0 0 auto;
    order: -1;
    align-self: stretch;
    max-height: none;
  }
}
</style>
