<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { NDrawer, NDrawerContent } from "naive-ui";
import {
  fetchThread,
  fetchTriggers,
  type ThreadDetailResponse,
  type TriggerRecord,
} from "../api";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import StatusTag from "../components/StatusTag.vue";

const POLL_MS = 5000;
const LIMIT = 200;
const STATE_FILTERS = [
  { value: "", label: "全部" },
  { value: "queued", label: "排队" },
  { value: "routed", label: "已建单" },
  { value: "delivering", label: "直通" },
  { value: "recorded", label: "记录" },
  { value: "ignored", label: "忽略" },
  { value: "done", label: "完成" },
] as const;

const triggers = ref<TriggerRecord[]>([]);
const state = ref("");
const source = ref("");
const error = ref<string | null>(null);
const loading = ref(false);
const refreshing = ref(false);
const refreshedAt = ref<number | null>(null);
const drawerOpen = ref(false);
const active = ref<TriggerRecord | null>(null);
const detail = ref<ThreadDetailResponse | null>(null);
const threadLoading = ref(false);
const threadError = ref<string | null>(null);

let alive = true;
let seq = 0;
let timer = 0;

const filtered = computed(() => {
  const wanted = source.value.trim().toLowerCase();
  if (!wanted) return triggers.value;
  return triggers.value.filter((item) => item.source.toLowerCase().includes(wanted));
});

const refreshLabel = computed(() =>
  refreshedAt.value == null ? "—" : formatStamp(refreshedAt.value),
);

const emptyDescription = computed(() =>
  state.value || source.value.trim()
    ? "当前筛选没有命中。换一个状态或来源后再看。"
    : "控制面当前没有 trigger。",
);

const STATE_LABEL: Record<string, string> = {
  queued: "排队",
  routed: "已建单",
  delivering: "直通",
  recorded: "记录",
  ignored: "忽略",
  done: "完成",
};

function stateLabel(value: string): string {
  return STATE_LABEL[value] ?? (value || "—");
}

function formatStamp(ts: number): string {
  const date = new Date(ts);
  if (Number.isNaN(date.getTime())) return "—";
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

function formatUnix(ts: number | null | undefined): string {
  if (ts == null || !Number.isFinite(ts)) return "—";
  const ms = ts > 1e12 ? ts : ts * 1000;
  return formatStamp(ms);
}

function preview(text: string): string {
  const value = text.replace(/\s+/g, " ").trim();
  if (!value) return "—";
  const chars = Array.from(value);
  return chars.length <= 120 ? value : `${chars.slice(0, 119).join("")}…`;
}

async function load(fromUser = false) {
  const token = ++seq;
  const initial = triggers.value.length === 0 && error.value == null;
  if (initial) loading.value = true;
  if (fromUser || initial) refreshing.value = true;
  try {
    const result = await fetchTriggers({
      state: state.value || undefined,
      source: source.value.trim() || undefined,
      limit: LIMIT,
    });
    if (!alive || token !== seq) return;
    triggers.value = Array.isArray(result.triggers) ? result.triggers : [];
    error.value = null;
    refreshedAt.value = Date.now();
  } catch (err) {
    if (!alive || token !== seq) return;
    if (initial) triggers.value = [];
    error.value = err instanceof Error && err.message ? err.message : "网络错误";
  } finally {
    if (alive && token === seq) {
      loading.value = false;
      refreshing.value = false;
    }
  }
}

async function openRow(item: TriggerRecord) {
  active.value = item;
  drawerOpen.value = true;
  detail.value = null;
  threadError.value = null;
  if (!item.thread_id) {
    threadError.value = "该 trigger 没有关联 Thread";
    return;
  }
  threadLoading.value = true;
  try {
    detail.value = await fetchThread(item.thread_id);
  } catch (err) {
    threadError.value = err instanceof Error && err.message ? err.message : "读取 Thread 失败";
  } finally {
    threadLoading.value = false;
  }
}

function closeDrawer() {
  drawerOpen.value = false;
}

function onDrawerShow(value: boolean) {
  if (!value) closeDrawer();
}

watch([state, source], () => {
  void load(true);
});

onMounted(() => {
  void load();
  timer = window.setInterval(() => void load(), POLL_MS);
});

onUnmounted(() => {
  alive = false;
  window.clearInterval(timer);
});
</script>

<template>
  <section class="events">
    <header class="events__head">
      <div>
        <h2>触发</h2>
        <p class="muted">任何来源的事件先进入这里；由程序决定忽略、记录、建单或直通。</p>
      </div>
      <div class="events__meta">
        <span class="muted mono">{{ filtered.length }} 条</span>
        <span class="muted mono">刷新 {{ refreshLabel }}</span>
        <button type="button" class="ghost" :disabled="refreshing" @click="load(true)">
          {{ refreshing ? "刷新中" : "刷新" }}
        </button>
      </div>
    </header>

    <error-bar v-if="error" :message="error" @retry="load(true)" />

    <div class="filters">
      <label>
        状态
        <select v-model="state" aria-label="状态">
          <option v-for="item in STATE_FILTERS" :key="item.value" :value="item.value">
            {{ item.label }}
          </option>
        </select>
      </label>
      <label>
        来源
        <input v-model="source" type="search" placeholder="例如 chat / forum / monitoring" />
      </label>
    </div>

    <div class="panel">
      <div v-if="loading" class="muted pad">正在读取触发…</div>
      <table v-else-if="filtered.length" class="dense">
        <thead>
          <tr>
            <th>时间</th>
            <th>来源</th>
            <th>外部编号</th>
            <th>状态</th>
            <th>工单</th>
            <th>提及</th>
            <th>文本</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in filtered" :key="item.id" class="row" @click="openRow(item)">
            <td class="mono">
              <time>{{ formatUnix(item.created_at) }}</time>
            </td>
            <td>{{ item.source || "—" }}</td>
            <td class="mono" :title="item.external_id">{{ item.external_id }}</td>
            <td><status-tag :status="item.state" :label="stateLabel(item.state)" /></td>
            <td class="mono">{{ item.ticket_id ? item.ticket_id.slice(0, 8) : "—" }}</td>
            <td>{{ item.mentioned ? "是" : "否" }}</td>
            <td class="text" :title="item.text">{{ preview(item.text) }}</td>
          </tr>
        </tbody>
      </table>
      <empty-state v-else title="没有触发" :description="emptyDescription" />
    </div>

    <n-drawer
      :show="drawerOpen"
      :width="560"
      placement="right"
      @update:show="onDrawerShow"
    >
      <n-drawer-content title="Thread" closable :native-scrollbar="true">
        <error-bar v-if="threadError" :message="threadError" @retry="active && openRow(active)" />
        <div v-else-if="threadLoading" class="muted">读取中…</div>
        <template v-else-if="detail">
          <dl class="kv">
            <dt>来源</dt>
            <dd>{{ detail.thread.source }}</dd>
            <dt>话题键</dt>
            <dd class="mono">{{ detail.thread.thread_key }}</dd>
            <dt>创建</dt>
            <dd class="mono">{{ formatUnix(detail.thread.created_at) }}</dd>
          </dl>
          <h3>工单</h3>
          <p v-if="!detail.tickets.length" class="muted">无</p>
          <ul v-else class="list">
            <li v-for="ticket in detail.tickets" :key="ticket.id">
              <span class="mono">{{ ticket.code }}</span>
              <span>{{ ticket.title }}</span>
              <status-tag :status="ticket.status" />
            </li>
          </ul>
          <h3>触发</h3>
          <article v-for="item in detail.triggers" :key="item.id" class="trigger">
            <div class="trigger__meta">
              <span class="mono">{{ item.source }} / {{ item.external_id }}</span>
              <status-tag :status="item.state" :label="stateLabel(item.state)" />
            </div>
            <p class="muted">{{ formatUnix(item.created_at) }} · {{ item.reason || "—" }}</p>
            <pre class="text-block">{{ item.text || "无" }}</pre>
          </article>
        </template>
        <p v-else-if="active" class="muted">没有可显示的 Thread。</p>
      </n-drawer-content>
    </n-drawer>
  </section>
</template>

<style scoped>
.events {
  min-width: 0;
}

.events__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}

.events__head h2 {
  margin: 0;
  color: var(--text);
  font-size: 16px;
  letter-spacing: 0.14em;
}

.events__head p {
  margin: 4px 0 0;
  font-size: 12px;
}

.events__meta {
  display: flex;
  align-items: center;
  gap: 14px;
  font-size: 11px;
  letter-spacing: 0.08em;
}

.ghost {
  padding: 4px 12px 6px;
  border: none;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.ghost:hover:not(:disabled) {
  color: var(--accent);
}

.filters {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  margin-bottom: 10px;
  font-size: 12px;
  color: var(--muted);
}

.filters label {
  display: flex;
  align-items: center;
  gap: 8px;
}

.filters select,
.filters input {
  padding: 6px 8px;
  border: 1px solid var(--line);
  background: rgba(4, 6, 14, 0.8);
  color: var(--text);
  font: inherit;
  font-size: 12px;
}

.panel {
  border: 1px solid var(--line);
  background: rgba(8, 12, 26, 0.72);
}

.pad {
  padding: 18px;
}

table.dense {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

table.dense th,
table.dense td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--line);
  text-align: left;
  vertical-align: top;
}

table.dense th {
  color: var(--dim);
  font-weight: 500;
  letter-spacing: 0.08em;
}

.row {
  cursor: pointer;
}

.row:hover {
  background: rgba(79, 216, 235, 0.06);
}

.text {
  max-width: 420px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kv {
  display: grid;
  grid-template-columns: 90px 1fr;
  gap: 6px 12px;
  margin: 0 0 16px;
  font-size: 12px;
}

.kv dt {
  color: var(--dim);
}

.kv dd {
  margin: 0;
  color: var(--text);
  word-break: break-word;
}

.list {
  margin: 0 0 16px;
  padding: 0;
  list-style: none;
  display: grid;
  gap: 6px;
  font-size: 12px;
}

.list li {
  display: flex;
  gap: 10px;
  align-items: center;
}

.trigger {
  margin-bottom: 14px;
  padding: 10px;
  border: 1px solid var(--line);
  background: rgba(10, 16, 36, 0.6);
}

.trigger__meta {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  font-size: 12px;
}

.text-block {
  margin: 8px 0 0;
  padding: 8px;
  max-height: 240px;
  overflow: auto;
  background: rgba(4, 6, 14, 0.8);
  color: var(--text);
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
