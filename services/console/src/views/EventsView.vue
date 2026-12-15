<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { NTooltip } from "naive-ui";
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
import { formatFull, formatShort } from "../time";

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

const emptyDescription = computed(() =>
  state.value || source.value.trim()
    ? "当前筛选没有命中。换一个状态或来源后再看。"
    : "控制面当前没有 trigger。",
);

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
    return;
  }
  void load();
});

onMounted(() => {
  lastSnapTriggerSig = snapshotTriggerSig.value;
  const snap = live.snapshot;
  if (snap && !state.value && snap.summary.triggers.total <= snap.triggers.length) {
    triggers.value = snap.triggers;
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
    <header class="page-head">
      <div class="page-head__lead">
        <h2 class="page__title">触发</h2>
        <p class="page-sub">任何来源的事件先进入这里；由程序决定忽略、记录、建单或直通。</p>
      </div>
      <div class="page-head__actions">
        <button type="button" class="ghost" :disabled="refreshing" @click="load(true)">
          {{ refreshing ? "刷新中" : "刷新" }}
        </button>
      </div>
    </header>

    <error-bar v-if="error" :message="error" @retry="load(true)" />

    <div class="toolbar">
      <label class="filter">
        <span>状态</span>
        <select v-model="state" aria-label="状态">
          <option v-for="item in STATE_FILTERS" :key="item.value" :value="item.value">
            {{ item.label }}
          </option>
        </select>
      </label>
      <label class="filter">
        <span>来源</span>
        <input v-model="source" type="search" placeholder="chat / forum / monitoring" aria-label="来源" />
      </label>
      <span class="toolbar__count mono">{{ filtered.length }} 条</span>
    </div>

    <div class="split">
      <section class="pane pane--list" aria-label="事件列表">
        <div v-if="loading" class="pad muted">正在读取触发…</div>
        <div v-else-if="filtered.length" class="rows" role="list">
          <div
            v-for="item in filtered"
            :key="item.id"
            class="row"
            :class="{ 'is-selected': active?.id === item.id }"
            role="listitem"
            tabindex="0"
            :aria-label="`查看 ${item.external_id || item.id} 的 Thread`"
            @click="openRow(item)"
            @keydown.enter.self.prevent="openRow(item)"
            @keydown.space.self.prevent="openRow(item)"
          >
            <span class="row__top">
              <time class="row__time mono">{{ formatShort(item.created_at) }}</time>
              <span class="row__source">{{ item.source || "—" }}</span>
              <status-tag :status="item.state" :label="triggerStatusLabel(item.state)" />
              <router-link
                v-if="item.ticket_id"
                :to="`/tickets/${encodeURIComponent(item.ticket_id)}`"
                class="row__ticket mono"
                @click.stop
              >{{ item.ticket_id.slice(0, 8) }}</router-link>
              <span v-if="item.mentioned" class="row__mention" title="被提及">@</span>
            </span>
            <span class="row__body">
              <span class="row__text">{{ item.text || "无正文" }}</span>
              <span class="row__ext mono" :title="item.external_id">{{ item.external_id }}</span>
            </span>
          </div>
        </div>
        <empty-state v-else title="没有触发" :description="emptyDescription" />
      </section>

      <aside class="pane pane--detail" aria-label="Thread 详情">
        <empty-state
          v-if="!active"
          title="未选择事件"
          description="从左侧选择一条事件查看它的 Thread。"
        />
        <template v-else>
          <header class="detail__head">
            <h3>Thread</h3>
            <p class="mono muted">{{ active.source }} / {{ active.external_id }}</p>
          </header>
          <div class="detail__body">
            <error-bar v-if="threadError" :message="threadError" @retry="active && openRow(active)" />
            <p v-else-if="threadLoading" class="muted pad">读取中…</p>
            <template v-else-if="detail">
              <dl class="kv">
                <div><dt>来源</dt><dd>{{ detail.thread.source }}</dd></div>
                <div><dt>话题键</dt><dd class="mono">{{ detail.thread.thread_key }}</dd></div>
                <div><dt>创建</dt><dd class="mono">{{ formatFull(detail.thread.created_at) }}</dd></div>
              </dl>
              <section class="detail-section">
                <h4>工单 <span class="mono muted">{{ detail.tickets.length }}</span></h4>
                <p v-if="!detail.tickets.length" class="muted small">无</p>
                <ul v-else class="ticket-list">
                  <li v-for="ticket in detail.tickets" :key="ticket.id">
                    <router-link
                      :to="`/tickets/${encodeURIComponent(ticket.id)}`"
                      class="ticket-link"
                    >
                      <span class="mono">{{ ticket.code }}</span>
                      <span>{{ ticket.title }}</span>
                    </router-link>
                    <status-tag :status="ticket.status" :label="ticketStatusLabel(ticket.status)" />
                  </li>
                </ul>
              </section>
              <section class="detail-section">
                <h4>触发 <span class="mono muted">{{ detail.triggers.length }}</span></h4>
                <article v-for="item in detail.triggers" :key="item.id" class="trigger">
                  <div class="trigger__meta">
                    <span class="mono">{{ item.source }} / {{ item.external_id }}</span>
                    <status-tag :status="item.state" :label="triggerStatusLabel(item.state)" />
                  </div>
                  <p class="trigger__sub muted">{{ formatFull(item.created_at) }} · {{ item.reason || "—" }}</p>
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
                                    <a class="payload__link" :href="link.href" target="_blank" rel="noopener noreferrer">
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
              </section>
            </template>
            <p v-else-if="active && !activePayloadRows.length" class="muted pad">没有可显示的 Thread。</p>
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
                              <a class="payload__link" :href="link.href" target="_blank" rel="noopener noreferrer">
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
          </div>
        </template>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.events {
  min-width: 0;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 10px;
}

.page-head__lead {
  min-width: 0;
}

.page__title {
  margin: 0;
  color: var(--text);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.35;
}

.page-sub {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.ghost {
  padding: 6px 12px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 13px/1.4 var(--sans);
  white-space: nowrap;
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

.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 14px;
  margin-bottom: 10px;
  color: var(--muted);
  font-size: 12.5px;
}

.filter {
  display: flex;
  align-items: center;
  gap: 6px;
}

.filter select,
.filter input {
  padding: 5px 9px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 12.5px/1.4 var(--sans);
}

.filter input {
  width: 200px;
  max-width: 100%;
}

.filter input::placeholder {
  color: var(--muted);
}

.filter select:focus-visible,
.filter input:focus-visible {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.toolbar__count {
  margin-left: auto;
  font-size: 11.5px;
}

.split {
  display: grid;
  grid-template-columns: minmax(0, 1.05fr) minmax(0, 0.95fr);
  gap: 14px;
  align-items: start;
}

@media (max-width: 980px) {
  .split {
    grid-template-columns: minmax(0, 1fr);
  }
}

.pane {
  min-width: 0;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  overflow: hidden;
}

.pane--detail {
  overflow: visible;
}

.pad {
  padding: 16px 14px;
  margin: 0;
  font-size: 13px;
}

.rows {
  display: flex;
  flex-direction: column;
}

.row {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 9px 14px;
  border-top: 1px solid var(--line);
  cursor: pointer;
}

.rows > .row:first-child {
  border-top: none;
}

.row:hover {
  background: var(--bg-sunken);
}

.row.is-selected {
  background: var(--accent-soft);
}

.row:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.row__top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 8px;
  min-width: 0;
}

.row__time {
  color: var(--muted);
  font-size: 11.5px;
}

.row__source {
  color: var(--text);
  font-size: 12.5px;
}

.row__ticket {
  color: var(--accent);
  font-size: 11.5px;
  text-decoration: none;
}

.row__ticket:hover {
  text-decoration: underline;
}

.row__mention {
  padding: 0 5px;
  border-radius: 4px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 11.5px;
  font-weight: 600;
}

.row__body {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}

.row__text {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text);
  font-size: 13px;
}

.row__ext {
  flex: 0 1 40%;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--muted);
  font-size: 11.5px;
  text-align: right;
}

.detail__head {
  padding: 12px 14px 10px;
  border-bottom: 1px solid var(--line);
}

.detail__head h3 {
  margin: 0;
  color: var(--text);
  font-size: 13.5px;
  font-weight: 600;
}

.detail__head p {
  margin: 2px 0 0;
  font-size: 11.5px;
  overflow-wrap: anywhere;
}

.detail__body {
  padding: 12px 14px 14px;
}

.kv {
  display: flex;
  flex-direction: column;
  margin: 0 0 12px;
  font-size: 13px;
}

.kv div {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding: 6px 0;
  border-bottom: 1px solid var(--line);
}

.kv dt {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 12px;
}

.kv dd {
  margin: 0;
  min-width: 0;
  text-align: right;
  overflow-wrap: anywhere;
}

.detail-section {
  margin-top: 14px;
}

.detail-section h4 {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin: 0 0 6px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 600;
}

.detail-section h4 .muted {
  font-weight: 400;
}

.small {
  margin: 4px 0;
  font-size: 12.5px;
}

.ticket-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
}

.ticket-list li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 10px;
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
  padding: 10px 0;
  border-top: 1px solid var(--line);
}

.trigger:first-of-type {
  border-top: none;
  padding-top: 2px;
}

.trigger__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 10px;
  font-size: 12px;
}

.trigger__meta .mono {
  font-size: 11.5px;
  overflow-wrap: anywhere;
}

.trigger__sub {
  margin: 4px 0 0;
  font-size: 11.5px;
  overflow-wrap: anywhere;
}

.text-block {
  margin: 8px 0 0;
  padding: 8px 10px;
  max-height: 220px;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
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
  margin: 0 0 4px;
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 600;
}

.payload__table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
  table-layout: fixed;
}

.payload__table th {
  width: 82px;
  padding: 6px 8px;
  text-align: left;
  white-space: nowrap;
  vertical-align: top;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  border-bottom: 1px solid var(--line);
}

.payload__table td {
  padding: 6px 8px;
  border-bottom: 1px solid var(--line);
  vertical-align: top;
  color: var(--text);
  font-size: 12.5px;
  overflow-wrap: anywhere;
}

.payload__clip {
  cursor: help;
  border-bottom: 1px dotted var(--muted);
}

.payload__full {
  margin: 0;
  max-width: 380px;
  max-height: 220px;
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
