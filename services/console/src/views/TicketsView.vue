<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { NInput, NModal, useMessage } from "naive-ui";
import { createManualTicket, fetchTickets, type Ticket } from "../api";
import ErrorBar from "../components/ErrorBar.vue";
import StatusTag from "../components/StatusTag.vue";
import { TICKET_STATUS_LABEL, sourceLabel, ticketStatusLabel } from "../labels";
import { useLiveStore, type Snapshot } from "../live";
import { useConsoleStore } from "../store";

const FILTERS = [
  { value: "", label: "全部" },
  ...Object.entries(TICKET_STATUS_LABEL).map(([value, label]) => ({ value, label })),
];

const route = useRoute();
const router = useRouter();
const message = useMessage();
const live = useLiveStore();
const store = useConsoleStore();
const canFile = computed(() => store.can("ticket.file"));

function filterFromQuery(): string {
  const raw = route.query.status;
  return typeof raw === "string" && raw in TICKET_STATUS_LABEL ? raw : "";
}

const tickets = ref<Ticket[]>([]);
const statusFilter = ref(filterFromQuery());
const loading = ref(true);
const refreshing = ref(false);
const error = ref<string | null>(null);

const createOpen = ref(false);
const createTitle = ref("");
const createSummary = ref("");
const creating = ref(false);

let alive = true;
let loadSeq = 0;

onBeforeUnmount(() => {
  alive = false;
});

const countText = computed(() => (loading.value ? "读取中" : `${tickets.value.length} 条`));
const empty = computed(() => !loading.value && !error.value && tickets.value.length === 0);

function errorText(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  return "请求失败";
}

function timeAgo(ts: number): string {
  const seconds = Math.max(0, Math.round(Date.now() / 1000 - ts));
  if (seconds < 60) return "刚刚";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`;
  return `${Math.floor(seconds / 86400)} 天前`;
}

async function load(kind: "load" | "refresh"): Promise<void> {
  const token = ++loadSeq;
  if (kind === "load") loading.value = true;
  else refreshing.value = true;
  error.value = null;
  try {
    const result = await fetchTickets({
      status: statusFilter.value || undefined,
      limit: 100,
    });
    if (!alive || token !== loadSeq) return;
    if (!Array.isArray(result.tickets)) throw new Error("工单列表格式错误");
    tickets.value = result.tickets;
  } catch (err) {
    if (!alive || token !== loadSeq) return;
    error.value = errorText(err);
    if (kind === "load") tickets.value = [];
  } finally {
    if (alive && token === loadSeq) {
      loading.value = false;
      refreshing.value = false;
    }
  }
}

function applySnapshotTickets(snap: Snapshot, initial: boolean): boolean {
  const filter = statusFilter.value;
  if (!filter) {
    loadSeq += 1;
    tickets.value = snap.tickets;
    loading.value = false;
    refreshing.value = false;
    error.value = null;
    return true;
  }
  if (snap.summary.tickets.total <= snap.tickets.length) {
    loadSeq += 1;
    tickets.value = snap.tickets.filter((item) => item.status === filter);
    loading.value = false;
    refreshing.value = false;
    error.value = null;
    return true;
  }
  if (!initial) {
    void load("refresh");
  }
  return false;
}

function applyFilter(value: string): void {
  if (statusFilter.value === value) return;
  statusFilter.value = value;
  void router.replace({ path: "/tickets", query: value ? { status: value } : {} });
  if (live.snapshot && applySnapshotTickets(live.snapshot, true)) return;
  void load("load");
}

watch(
  () => route.query.status,
  () => {
    const next = filterFromQuery();
    if (next === statusFilter.value) return;
    statusFilter.value = next;
    if (live.snapshot && applySnapshotTickets(live.snapshot, true)) return;
    void load("load");
  },
);

watch(
  () => route.query.new,
  (value) => {
    if (value !== "1" || !canFile.value) return;
    createOpen.value = true;
    void router.replace({ query: {} });
  },
  { immediate: true },
);

watch(
  () => live.snapshot,
  (snap) => {
    if (snap) applySnapshotTickets(snap, false);
  },
);

function open(ticket: Ticket): void {
  void router.push(`/tickets/${encodeURIComponent(ticket.id)}`);
}


function openCreate(): void {
  if (!canFile.value) return;
  createOpen.value = true;
}

async function submitCreate(): Promise<void> {
  if (!canFile.value) return;
  const title = createTitle.value.trim();
  if (!title || creating.value) {
    if (!title) message.warning("请填写标题");
    return;
  }
  creating.value = true;
  try {
    const result = await createManualTicket({
      title,
      text: createSummary.value.trim() || title,
    });
    createOpen.value = false;
    createTitle.value = "";
    createSummary.value = "";
    message.success("已建单，接下来派给一个仓库");
    await router.push(`/tickets/${encodeURIComponent(result.ticket_id)}`);
  } catch (err) {
    message.error(errorText(err));
  } finally {
    creating.value = false;
  }
}

if (!live.snapshot || !applySnapshotTickets(live.snapshot, true)) {
  void load("load");
}
</script>

<template>
  <section class="tickets">
    <header class="head">
      <div>
        <h2>工单</h2>
        <p class="muted">所有从人和来源进来的事，最后都停在这里等派、等验收。</p>
      </div>
      <div class="head__side">
        <span class="count mono">{{ countText }}</span>
        <button type="button" class="ghost" :disabled="refreshing" @click="load('refresh')">
          {{ refreshing ? "刷新中" : "刷新" }}
        </button>
        <button v-if="canFile" type="button" class="primary" @click="openCreate">建单</button>
      </div>
    </header>

    <div class="filters" role="group" aria-label="状态筛选">
      <button
        v-for="item in FILTERS"
        :key="item.value || 'all'"
        type="button"
        class="filter"
        :class="{ on: statusFilter === item.value }"
        :aria-pressed="statusFilter === item.value"
        @click="applyFilter(item.value)"
      >
        {{ item.label }}
      </button>
    </div>

    <error-bar v-if="error" :message="error" @retry="load(tickets.length ? 'refresh' : 'load')" />

    <div v-if="loading" class="hint" aria-busy="true">正在读取工单…</div>

    <div v-else-if="empty" class="empty">
      <h3>{{ statusFilter ? "这个状态下没有工单" : "还没有工单" }}</h3>
      <p class="muted">
        {{
          statusFilter
            ? "换一个状态看看。"
            : "建一张工单，或者接入一条来源，让反馈自己走进来。"
        }}
      </p>
      <div class="empty__actions">
        <button v-if="canFile" type="button" class="primary" @click="openCreate">建一张工单</button>
        <button type="button" class="ghost" @click="applyFilter('')">看全部</button>
      </div>
    </div>

    <div v-else class="list" role="list">
      <button
        v-for="ticket in tickets"
        :key="ticket.id"
        type="button"
        class="row"
        role="listitem"
        @click="open(ticket)"
      >
        <span class="row__code mono">{{ ticket.code }}</span>
        <span class="row__main">
          <span class="row__title">{{ ticket.title }}</span>
          <span class="row__meta">
            {{ sourceLabel(ticket.source) }} · {{ timeAgo(ticket.updated_at) }}更新
          </span>
        </span>
        <status-tag :status="ticket.status" :label="ticketStatusLabel(ticket.status)" />
        <span class="row__go" aria-hidden="true">→</span>
      </button>
    </div>

    <n-modal
      v-model:show="createOpen"
      preset="card"
      title="新建工单"
      :style="{ width: '480px' }"
      class="dialog-card"
    >
      <div class="create-form">
        <label class="create-form__label">
          标题
          <n-input v-model:value="createTitle" placeholder="一句话说清是什么问题" size="small" />
        </label>
        <label class="create-form__label">
          说明（可选）
          <n-input
            v-model:value="createSummary"
            type="textarea"
            :autosize="{ minRows: 4, maxRows: 10 }"
            placeholder="复现步骤、期望结果、相关链接；粘贴进来的内容会原样进入工单"
          />
        </label>
      </div>
      <template #footer>
        <div class="dialog-actions">
          <button type="button" class="ghost" @click="createOpen = false">取消</button>
          <button type="button" class="primary" :aria-busy="creating" @click="submitCreate">
            {{ creating ? "建单中" : "建单" }}
          </button>
        </div>
      </template>
    </n-modal>
  </section>
</template>

<style scoped>
.tickets {
  width: 100%;
  max-width: 1080px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
}

.head h2 {
  margin: 0;
  color: var(--text);
  font-family: var(--serif);
  font-size: 24px;
  font-weight: 600;
  letter-spacing: 0;
  line-height: 1.35;
}

.head p {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.head__side {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 10px;
}

.count {
  color: var(--muted);
  font-size: 12px;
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

.primary {
  padding: 8px 16px;
  border: 1px solid var(--accent);
  border-radius: 8px;
  background: var(--accent);
  color: #fff;
  font: 600 13px/1.4 var(--sans);
  cursor: pointer;
  transition: background 0.15s ease;
}

.primary:hover:not(:disabled) {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
}

.primary:disabled {
  opacity: 0.45;
  cursor: default;
}

.filters {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.filter {
  padding: 4px 12px;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font: 500 12.5px/1.4 var(--sans);
  cursor: pointer;
}

.filter:hover:not(.on) {
  border-color: var(--accent);
  color: var(--accent);
}

.filter.on {
  border-color: transparent;
  background: var(--accent-soft);
  color: var(--accent);
}

.hint {
  padding: 16px 18px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  color: var(--muted);
  font-size: 13px;
}

.empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 36px 24px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  text-align: center;
}

.empty h3 {
  margin: 0;
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
}

.empty p {
  margin: 8px 0 0;
  font-size: 13px;
  line-height: 1.7;
}

.empty__actions {
  display: flex;
  justify-content: center;
  gap: 8px;
  margin-top: 18px;
}

.empty .primary,
.empty .ghost {
  padding: 5px 12px;
  font-size: 12.5px;
}

.list {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.row {
  display: grid;
  grid-template-columns: 105px minmax(0, 1fr) auto 18px;
  align-items: center;
  gap: 14px;
  width: 100%;
  padding: 12px 16px;
  border: 0;
  border-bottom: 1px solid var(--line);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.row:last-child {
  border-bottom: 0;
}

.row:hover {
  background: var(--bg-sunken);
}

.row__code {
  color: var(--muted);
  font-size: 12px;
}

.row__main {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.row__title {
  overflow: hidden;
  color: var(--text);
  font-size: 13.5px;
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.row__meta {
  color: var(--muted);
  font-size: 12px;
}

.row__go {
  color: var(--muted);
  font-size: 13px;
}

.row:hover .row__go {
  color: var(--accent);
}

.create-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.create-form__label {
  display: flex;
  flex-direction: column;
  gap: 6px;
  color: var(--muted);
  font-size: 12px;
}

.create-form :deep(.n-input) {
  --n-color: #fff !important;
  --n-color-focus: #fff !important;
  --n-color-hover: #fff !important;
  --n-text-color: var(--text) !important;
  --n-caret-color: var(--text) !important;
  --n-placeholder-color: #98a09b !important;
  --n-border: 1px solid var(--line-strong) !important;
  --n-border-hover: 1px solid var(--accent) !important;
  --n-border-focus: 1px solid var(--accent) !important;
  --n-box-shadow-focus: 0 0 0 3px var(--accent-soft) !important;
  --n-border-radius: 8px !important;
  background-color: #fff !important;
  border-radius: 8px !important;
}

.dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

@media (max-width: 720px) {
  .head {
    flex-direction: column;
  }

  .head__side {
    align-self: stretch;
    justify-content: flex-end;
  }

  .row {
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 6px 12px;
  }

  .row__code {
    grid-column: 1 / -1;
  }

  .row__go {
    display: none;
  }
}
</style>
