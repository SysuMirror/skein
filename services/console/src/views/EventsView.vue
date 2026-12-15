<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { NDrawer, NDrawerContent, NTooltip } from "naive-ui";
import {
  fetchThread,
  fetchTriggers,
  type ThreadDetailResponse,
  type TriggerRecord,
} from "../api";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import StatusTag from "../components/StatusTag.vue";
import { ticketStatusLabel, triggerStatusLabel } from "../labels";
import { useLiveStore } from "../live";
import { formatFull } from "../time";

const POLL_MS = 15000;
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

const live = useLiveStore();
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
let threadSeq = 0;
let timer = 0;
let lastSnapTriggerSig = "";

const snapshotTriggerSig = computed(() => {
  const list = live.snapshot?.triggers;
  if (!list) return "";
  return list.map((item) => `${item.id}:${item.state}:${item.updated_at}`).join(",");
});

const filtered = computed(() => {
  const wanted = source.value.trim().toLowerCase();
  if (!wanted) return triggers.value;
  return triggers.value.filter((item) => item.source.toLowerCase().includes(wanted));
});

const refreshLabel = computed(() =>
  refreshedAt.value == null ? "—" : formatFull(refreshedAt.value, "—", { unit: "millis" }),
);

const emptyDescription = computed(() =>
  state.value || source.value.trim()
    ? "当前筛选没有命中。换一个状态或来源后再看。"
    : "控制面当前没有 trigger。",
);

function preview(text: string): string {
  const value = text.replace(/\s+/g, " ").trim();
  if (!value) return "—";
  const chars = Array.from(value);
  return chars.length <= 120 ? value : `${chars.slice(0, 119).join("")}…`;
}

const PAYLOAD_VALUE_MAX = 80;

interface PayloadLink {
  href: string;
  label: string;
  display: string;
  truncated: boolean;
}

interface PayloadRow {
  key: string;
  highlight: "" | "severity" | "labels" | "links";
  display: string;
  full: string;
  truncated: boolean;
  links: PayloadLink[];
}

function clipText(value: string, limit = PAYLOAD_VALUE_MAX): { display: string; truncated: boolean } {
  const chars = Array.from(value);
  if (chars.length <= limit) return { display: value, truncated: false };
  return { display: `${chars.slice(0, limit - 1).join("")}…`, truncated: true };
}

function httpUrl(value: string): string {
  const text = value.trim();
  if (!text) return "";
  try {
    const url = new URL(text);
    if (url.protocol !== "http:" && url.protocol !== "https:") return "";
    return url.href;
  } catch {
    return "";
  }
}

function stringifyPayloadValue(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (value == null) return "null";
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

function pushLink(out: PayloadLink[], href: string, label = ""): void {
  const safe = httpUrl(href);
  if (!safe) return;
  const text = label.trim() || safe;
  const clipped = clipText(text);
  out.push({ href: safe, label: text, display: clipped.display, truncated: clipped.truncated });
}

function linkEntries(value: unknown): PayloadLink[] {
  const out: PayloadLink[] = [];
  if (typeof value === "string") {
    pushLink(out, value);
    return out;
  }
  if (Array.isArray(value)) {
    for (const item of value) {
      if (typeof item === "string") {
        pushLink(out, item);
      } else if (item && typeof item === "object") {
        const record = item as Record<string, unknown>;
        const href =
          typeof record.url === "string"
            ? record.url
            : typeof record.href === "string"
              ? record.href
              : "";
        const label =
          typeof record.label === "string"
            ? record.label
            : typeof record.title === "string"
              ? record.title
              : typeof record.kind === "string"
                ? record.kind
                : "";
        pushLink(out, href, label);
      }
    }
    return out;
  }
  if (value && typeof value === "object") {
    for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
      if (typeof item === "string") {
        pushLink(out, item, key);
      } else if (item && typeof item === "object" && !Array.isArray(item)) {
        const record = item as Record<string, unknown>;
        const href =
          typeof record.url === "string"
            ? record.url
            : typeof record.href === "string"
              ? record.href
              : "";
        pushLink(out, href, key);
      }
    }
  }
  return out;
}

function payloadRows(payload: TriggerRecord["payload"]): PayloadRow[] {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return [];
  const rows: PayloadRow[] = [];
  for (const [key, value] of Object.entries(payload)) {
    const highlight = key === "severity" || key === "labels" || key === "links" ? key : "";
    if (key === "links") {
      const links = linkEntries(value);
      if (links.length) {
        rows.push({
          key,
          highlight: "links",
          display: "",
          full: links.map((item) => item.href).join("\n"),
          truncated: false,
          links,
        });
        continue;
      }
    }
    const full = stringifyPayloadValue(value);
    const clipped = clipText(full);
    rows.push({
      key,
      highlight,
      display: clipped.display,
      full,
      truncated: clipped.truncated,
      links: [],
    });
  }
  return rows;
}

function linkTooltip(link: PayloadLink): string {
  return link.label === link.href ? link.href : `${link.label}\n${link.href}`;
}

function severityClass(value: string): string {
  const tone = value.trim().toLowerCase();
  if (tone === "critical" || tone === "fatal") return "sev-critical";
  if (tone === "high") return "sev-high";
  if (tone === "low") return "sev-low";
  return "sev-normal";
}

function rowsFor(item: TriggerRecord): PayloadRow[] {
  const own = payloadRows(item.payload);
  if (own.length) return own;
  if (active.value?.id === item.id) return payloadRows(active.value.payload);
  return [];
}

const activePayloadRows = computed(() => {
  if (!active.value || threadLoading.value) return [];
  const rows = payloadRows(active.value.payload);
  if (!rows.length) return [];
  if (detail.value?.triggers.some((item) => item.id === active.value?.id)) return [];
  return rows;
});

async function load(fromUser = false) {
  const token = ++seq;
  const initial = triggers.value.length === 0 && error.value == null;
  if (initial) loading.value = true;
  if (fromUser || initial) refreshing.value = true;
  try {
    const result = await fetchTriggers({
      state: state.value || undefined,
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
  const token = ++threadSeq;
  active.value = item;
  drawerOpen.value = true;
  detail.value = null;
  threadError.value = null;
  if (!item.thread_id) {
    threadLoading.value = false;
    threadError.value = "该 trigger 没有关联 Thread";
    return;
  }
  threadLoading.value = true;
  try {
    const result = await fetchThread(item.thread_id);
    if (!alive || token !== threadSeq) return;
    detail.value = result;
  } catch (err) {
    if (!alive || token !== threadSeq) return;
    threadError.value = err instanceof Error && err.message ? err.message : "读取 Thread 失败";
  } finally {
    if (alive && token === threadSeq) threadLoading.value = false;
  }
}

function closeDrawer() {
  threadSeq += 1;
  drawerOpen.value = false;
}

function onDrawerShow(value: boolean) {
  if (!value) closeDrawer();
}

watch(state, () => {
  void load(true);
});

watch(snapshotTriggerSig, (sig) => {
  if (!sig || sig === lastSnapTriggerSig) return;
  lastSnapTriggerSig = sig;
  const snap = live.snapshot;
  if (snap && !state.value && snap.summary.triggers.total <= snap.triggers.length) {
    seq += 1;
    triggers.value = snap.triggers;
    error.value = null;
    loading.value = false;
    refreshedAt.value = live.updatedAt || Date.now();
    return;
  }
  void load();
});

onMounted(() => {
  lastSnapTriggerSig = snapshotTriggerSig.value;
  const snap = live.snapshot;
  if (snap && !state.value && snap.summary.triggers.total <= snap.triggers.length) {
    triggers.value = snap.triggers;
    refreshedAt.value = live.updatedAt || Date.now();
  } else {
    void load();
  }
  timer = window.setInterval(() => {
    if (!document.hidden && live.state !== "open") void load();
  }, POLL_MS);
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
      <div v-else-if="filtered.length" class="scroll">
        <table class="dense">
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
            <tr
              v-for="item in filtered"
              :key="item.id"
              class="row"
              tabindex="0"
              role="button"
              :aria-label="`查看 ${item.external_id || item.id} 的 Thread`"
              @click="openRow(item)"
              @keydown.enter.self.prevent="openRow(item)"
              @keydown.space.self.prevent="openRow(item)"
            >
              <td class="mono">
                <time>{{ formatFull(item.created_at) }}</time>
              </td>
              <td>{{ item.source || "—" }}</td>
              <td class="mono" :title="item.external_id">{{ item.external_id }}</td>
              <td><status-tag :status="item.state" :label="triggerStatusLabel(item.state)" /></td>
              <td class="mono">
                <router-link
                  v-if="item.ticket_id"
                  :to="`/tickets/${encodeURIComponent(item.ticket_id)}`"
                  class="link"
                  @click.stop
                >
                  {{ item.ticket_id.slice(0, 8) }}
                </router-link>
                <span v-else>—</span>
              </td>
              <td>{{ item.mentioned ? "是" : "否" }}</td>
              <td class="text" :title="item.text">{{ preview(item.text) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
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
            <dd class="mono">{{ formatFull(detail.thread.created_at) }}</dd>
          </dl>
          <h3>工单</h3>
          <p v-if="!detail.tickets.length" class="muted">无</p>
          <ul v-else class="list">
            <li v-for="ticket in detail.tickets" :key="ticket.id">
              <router-link
                :to="`/tickets/${encodeURIComponent(ticket.id)}`"
                class="ticket-link"
                @click="closeDrawer"
              >
                <span class="mono">{{ ticket.code }}</span>
                <span>{{ ticket.title }}</span>
              </router-link>
              <status-tag :status="ticket.status" :label="ticketStatusLabel(ticket.status)" />
            </li>
          </ul>
          <h3>触发</h3>
          <article v-for="item in detail.triggers" :key="item.id" class="trigger">
            <div class="trigger__meta">
              <span class="mono">{{ item.source }} / {{ item.external_id }}</span>
              <status-tag :status="item.state" :label="triggerStatusLabel(item.state)" />
            </div>
            <p class="muted">{{ formatFull(item.created_at) }} · {{ item.reason || "—" }}</p>
            <pre class="text-block">{{ item.text || "无" }}</pre>
            <div v-if="rowsFor(item).length" class="payload">
              <h4>载荷</h4>
              <table class="payload__table">
                <tbody>
                  <tr
                    v-for="row in rowsFor(item)"
                    :key="row.key"
                    :class="row.highlight ? `is-${row.highlight}` : undefined"
                  >
                    <th scope="row">{{ row.key }}</th>
                    <td>
                      <ul v-if="row.links.length" class="payload__links">
                        <li v-for="(link, linkIndex) in row.links" :key="linkIndex">
                          <n-tooltip v-if="link.truncated" placement="top">
                            <template #trigger>
                              <a
                                class="payload__link"
                                :href="link.href"
                                target="_blank"
                                rel="noopener noreferrer"
                              >
                                {{ link.display }}
                              </a>
                            </template>
                            <pre class="payload__full">{{ linkTooltip(link) }}</pre>
                          </n-tooltip>
                          <a
                            v-else
                            class="payload__link"
                            :href="link.href"
                            target="_blank"
                            rel="noopener noreferrer"
                            :title="link.href"
                          >
                            {{ link.display }}
                          </a>
                        </li>
                      </ul>
                      <n-tooltip v-else-if="row.truncated" placement="top">
                        <template #trigger>
                          <span
                            class="payload__clip"
                            :class="row.highlight === 'severity' ? severityClass(row.full) : undefined"
                          >
                            {{ row.display }}
                          </span>
                        </template>
                        <pre class="payload__full">{{ row.full }}</pre>
                      </n-tooltip>
                      <span
                        v-else
                        :class="row.highlight === 'severity' ? severityClass(row.full) : undefined"
                      >
                        {{ row.display }}
                      </span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </article>
        </template>
        <p v-else-if="active && !activePayloadRows.length" class="muted">没有可显示的 Thread。</p>
        <div v-if="activePayloadRows.length" class="payload">
          <h4>载荷</h4>
          <table class="payload__table">
            <tbody>
              <tr
                v-for="row in activePayloadRows"
                :key="row.key"
                :class="row.highlight ? `is-${row.highlight}` : undefined"
              >
                <th scope="row">{{ row.key }}</th>
                <td>
                  <ul v-if="row.links.length" class="payload__links">
                    <li v-for="(link, linkIndex) in row.links" :key="linkIndex">
                      <n-tooltip v-if="link.truncated" placement="top">
                        <template #trigger>
                          <a
                            class="payload__link"
                            :href="link.href"
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            {{ link.display }}
                          </a>
                        </template>
                        <pre class="payload__full">{{ linkTooltip(link) }}</pre>
                      </n-tooltip>
                      <a
                        v-else
                        class="payload__link"
                        :href="link.href"
                        target="_blank"
                        rel="noopener noreferrer"
                        :title="link.href"
                      >
                        {{ link.display }}
                      </a>
                    </li>
                  </ul>
                  <n-tooltip v-else-if="row.truncated" placement="top">
                    <template #trigger>
                      <span
                        class="payload__clip"
                        :class="row.highlight === 'severity' ? severityClass(row.full) : undefined"
                      >
                        {{ row.display }}
                      </span>
                    </template>
                    <pre class="payload__full">{{ row.full }}</pre>
                  </n-tooltip>
                  <span
                    v-else
                    :class="row.highlight === 'severity' ? severityClass(row.full) : undefined"
                  >
                    {{ row.display }}
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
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
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}

.events__head h2 {
  margin: 0;
  color: var(--text);
  font-family: var(--serif);
  font-size: 24px;
  font-weight: 600;
  letter-spacing: 0;
  line-height: 1.35;
}

.events__head p {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.events__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  color: var(--muted);
  font-size: 12px;
  letter-spacing: 0;
}

.ghost {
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

.filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px 16px;
  margin-bottom: 10px;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.4;
}

.filters label {
  display: flex;
  align-items: center;
  gap: 8px;
}

.filters select,
.filters input {
  padding: 5px 10px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: var(--bg-elevated);
  color: var(--text);
  font: 12.5px/1.4 var(--sans);
}

.filters input {
  min-width: 220px;
  border-radius: 999px;
  background: var(--bg-elevated);
}

.filters input::placeholder {
  color: #98a09b;
}

.filters select:focus-visible,
.filters input:focus-visible {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.panel {
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.pad {
  padding: 18px;
}

.scroll {
  overflow-x: auto;
}

table.dense {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

table.dense th {
  padding: 8px 10px;
  text-align: left;
  white-space: nowrap;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  letter-spacing: 0;
  border-bottom: 1px solid var(--line);
}

table.dense td {
  padding: 9px 10px;
  border-bottom: 1px solid var(--line);
  vertical-align: top;
}

table.dense td:nth-child(1),
table.dense td:nth-child(3) {
  font-size: 12px;
}

table.dense td:nth-child(2),
table.dense td:nth-child(5),
table.dense td:nth-child(6) {
  font-size: 12.5px;
}

table.dense tbody tr:hover td,
.row:focus-visible td {
  background: var(--bg-sunken);
}

.row {
  cursor: pointer;
}

.row:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.text {
  max-width: 420px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.events h3 {
  margin: 18px 0 8px;
  color: var(--text);
  font-family: var(--sans);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0;
}

.kv {
  display: grid;
  grid-template-columns: 90px 1fr;
  gap: 6px 12px;
  margin: 0 0 16px;
  font-size: 13px;
}

.kv dt {
  color: var(--muted);
  font-size: 12px;
}

.kv dd {
  margin: 0;
  color: var(--text);
  word-break: break-word;
}

.kv dd.mono,
.list .mono,
.trigger__meta .mono {
  font-size: 12px;
}

.list {
  margin: 0 0 16px;
  padding: 0;
  list-style: none;
  display: grid;
  gap: 6px;
  font-size: 13px;
}

.list li {
  display: flex;
  gap: 10px;
  align-items: center;
}

.link,
.ticket-link {
  color: var(--accent);
  text-decoration: none;
}

.ticket-link {
  display: inline-flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}

.link:hover,
.link:focus-visible,
.ticket-link:hover,
.ticket-link:focus-visible {
  text-decoration: underline;
}

.trigger {
  margin-bottom: 14px;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.trigger__meta {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  font-size: 12.5px;
}

.text-block {
  margin: 8px 0 0;
  padding: 8px 10px;
  max-height: 240px;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--bg-sunken);
  color: var(--text);
  font: 13px/1.6 var(--sans);
  white-space: pre-wrap;
  word-break: break-word;
}

.payload {
  margin-top: 10px;
}

.payload h4 {
  margin: 0 0 6px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0;
}

.payload__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.payload__table th {
  width: 88px;
  padding: 8px 10px;
  text-align: left;
  white-space: nowrap;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  letter-spacing: 0;
  border-bottom: 1px solid var(--line);
}

.payload__table td {
  padding: 9px 10px;
  border-bottom: 1px solid var(--line);
  vertical-align: top;
  color: var(--text);
  font-size: 13px;
}

.payload__table tbody tr:hover td {
  background: var(--bg-sunken);
}

.payload__clip {
  cursor: help;
  border-bottom: 1px dotted var(--muted);
}

.payload__full {
  margin: 0;
  max-width: 420px;
  max-height: 240px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font: 12px/1.5 var(--mono);
}

.payload__links {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.payload__link {
  color: var(--accent);
  text-decoration: none;
  word-break: break-all;
}

.payload__link:hover,
.payload__link:focus-visible {
  text-decoration: underline;
}

.sev-critical {
  color: var(--bad);
}

.sev-high {
  color: var(--warn);
}

.sev-normal {
  color: var(--text);
}

.sev-low {
  color: var(--muted);
}
</style>
