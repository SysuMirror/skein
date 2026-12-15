<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { fetchSummary, fetchTopology, type Summary, type Topology } from "../api";
import ErrorBar from "../components/ErrorBar.vue";
import MeshGraph from "../components/MeshGraph.vue";
import StatusTag from "../components/StatusTag.vue";
import { dispatchStatusLabel } from "../labels";
import { useLiveStore, type Snapshot } from "../live";
import { formatShort } from "../time";

const POLL_MS = 10000;
const DISPATCH_ROWS = 8;

const live = useLiveStore();

const summary = ref<Summary | null>(null);
const topology = ref<Topology | null>(null);
const error = ref<string | null>(null);
const loading = ref(false);

let alive = true;
let seq = 0;
let timer = 0;

const byStatus = computed<Record<string, number>>(
  () => summary.value?.tickets.by_status ?? {},
);
const reviewCount = computed(() => byStatus.value.review ?? 0);
const stagedCount = computed(() => byStatus.value.staged ?? 0);
const runningCount = computed(() => (byStatus.value.assigned ?? 0) + (byStatus.value.running ?? 0));
const workerCount = computed(() =>
  Object.values(summary.value?.workers.by_state ?? {}).reduce((total, value) => total + value, 0),
);
const activeCount = computed(() => stagedCount.value + runningCount.value);
const finishedCount = computed(() =>
  (byStatus.value.done ?? 0) + (byStatus.value.rejected ?? 0),
);
const onlineNodes = computed(
  () => topology.value?.nodes.filter((node) => node.status === "online").length ?? 0,
);
const nodesTotal = computed(() => topology.value?.nodes.length ?? 0);

function detailText(detail: unknown): string {
  if (detail == null) return "";
  if (typeof detail === "string") return detail;
  try {
    return JSON.stringify(detail);
  } catch {
    return String(detail);
  }
}

const recentDispatches = computed(() => {
  const tickets = new Map<string, string>();
  for (const item of topology.value?.tickets ?? []) tickets.set(item.id, item.code);
  return [...(topology.value?.dispatches ?? [])]
    .sort((a, b) => b.updated_at - a.updated_at)
    .slice(0, DISPATCH_ROWS)
    .map((item) => ({
      id: item.id,
      ticketId: item.ticket_id,
      code: tickets.get(item.ticket_id) ?? item.ticket_id.slice(0, 8),
      repo_target: item.repo_target || "—",
      nodeId: item.node_id,
      node: item.node_id || "—",
      state: item.state,
      stateLabel: dispatchStatusLabel(item.state),
      detail: detailText(item.detail),
      at: formatShort(item.updated_at, "—", { precision: "seconds" }),
      failed: item.state === "failed",
    }));
});

function errorMessage(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  return "网络错误";
}

async function load() {
  const token = ++seq;
  const initial = summary.value == null && topology.value == null;
  if (initial) loading.value = true;
  try {
    const [summaryResult, topologyResult] = await Promise.allSettled([
      fetchSummary(),
      fetchTopology(),
    ]);
    if (!alive || token !== seq) return;
    let nextError: string | null = null;
    if (summaryResult.status === "fulfilled") summary.value = summaryResult.value;
    else nextError = errorMessage(summaryResult.reason);
    if (topologyResult.status === "fulfilled") topology.value = topologyResult.value;
    else nextError = nextError ?? errorMessage(topologyResult.reason);
    error.value = nextError;
  } finally {
    if (alive && token === seq) loading.value = false;
  }
}

function applySnapshot(snap: Snapshot) {
  seq += 1;
  summary.value = snap.summary;
  topology.value = snap.topology;
  loading.value = false;
  error.value = null;
}

watch(
  () => live.snapshot,
  (snap) => {
    if (snap) applySnapshot(snap);
  },
);

onMounted(() => {
  if (live.snapshot) applySnapshot(live.snapshot);
  else void load();
  timer = window.setInterval(() => {
    if (live.state !== "open") void load();
  }, POLL_MS);
});

onUnmounted(() => {
  alive = false;
  window.clearInterval(timer);
});
</script>

<template>
  <section class="page">
    <header class="page-head">
      <div class="page-head__lead">
        <h2 class="page__title">总览</h2>
        <p class="page-sub">控制面的运行态势：待办、最近派工与节点拓扑。</p>
      </div>
      <div class="page-head__actions">
        <button type="button" class="ghost" :disabled="loading" @click="load()">刷新</button>
      </div>
    </header>

    <ErrorBar v-if="error" :message="error" @retry="load()" />
    <p v-if="loading && !summary && !topology" class="muted load">加载中…</p>

    <div v-if="summary" class="strip" role="group" aria-label="总览数字">
      <router-link to="/tickets?status=review" class="stat stat--attention">
        <span class="stat__label">待验收</span>
        <span class="stat__value">{{ reviewCount }}</span>
        <span class="stat__hint">需要人做决定</span>
      </router-link>
      <router-link to="/tickets" class="stat">
        <span class="stat__label">进行中</span>
        <span class="stat__value">{{ activeCount }}</span>
        <span class="stat__hint">待派 {{ stagedCount }} · 在做 {{ runningCount }}</span>
      </router-link>
      <router-link to="/tickets" class="stat">
        <span class="stat__label">已结束</span>
        <span class="stat__value">{{ finishedCount }}</span>
        <span class="stat__hint">已验收或已驳回</span>
      </router-link>
      <router-link to="/events" class="stat">
        <span class="stat__label">触发</span>
        <span class="stat__value">{{ summary.triggers.total }}</span>
        <span class="stat__hint">全部来源事件</span>
      </router-link>
      <router-link to="/workers" class="stat">
        <span class="stat__label">Worker</span>
        <span class="stat__value">{{ workerCount }}</span>
        <span class="stat__hint">{{ onlineNodes }}/{{ nodesTotal }} 节点在线</span>
      </router-link>
    </div>

    <div class="layout">
      <section class="pane pane--graph" aria-label="拓扑">
        <header class="pane__head">
          <h3>拓扑</h3>
          <span class="muted">节点 · 工单 · Worker</span>
        </header>
        <MeshGraph
          v-if="topology"
          :nodes="topology.nodes"
          :tickets="topology.tickets"
          :dispatches="topology.dispatches"
          :workers="topology.workers"
        />
        <p v-else class="pane__empty muted">还没有拓扑数据。</p>
      </section>

      <aside class="pane pane--list" aria-label="最近派工">
        <header class="pane__head">
          <h3>最近派工</h3>
          <router-link to="/events" class="pane__more">事件 →</router-link>
        </header>
        <div v-if="recentDispatches.length" class="rows" role="list">
          <router-link
            v-for="row in recentDispatches"
            :key="row.id"
            :to="`/tickets/${encodeURIComponent(row.ticketId)}`"
            class="row"
            :class="{ 'is-failed': row.failed }"
            role="listitem"
          >
            <span class="row__top">
              <span class="row__code mono">{{ row.code }}</span>
              <status-tag :status="row.state" :label="row.stateLabel" />
              <span class="row__time mono">{{ row.at }}</span>
            </span>
            <span class="row__meta">
              <span class="mono">{{ row.node }}</span>
              <span class="mono">{{ row.repo_target }}</span>
              <span v-if="row.detail" class="row__detail" :title="row.detail">{{ row.detail }}</span>
            </span>
          </router-link>
        </div>
        <p v-else class="pane__empty">还没有派工记录。</p>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.page {
  min-width: 0;
  max-width: 100%;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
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

.page-head__actions {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 10px;
}

.ghost {
  flex: 0 0 auto;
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

.load {
  margin: 0 0 10px;
  font-size: 13px;
}

/* 汇总条：一个面板，发丝线分格 */
.strip {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  margin-bottom: 14px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  overflow: hidden;
}

.stat {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
  padding: 10px 14px;
  border-left: 1px solid var(--line);
  color: inherit;
  text-decoration: none;
}

.stat:first-child {
  border-left: none;
}

.stat:hover {
  background: var(--bg-sunken);
}

.stat__label {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.stat__value {
  color: var(--text);
  font-size: 22px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  line-height: 1.25;
}

.stat--attention .stat__value {
  color: var(--accent);
}

.stat__hint {
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.5;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@media (max-width: 1000px) {
  .strip {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }

  .stat:nth-child(4) {
    border-left: none;
  }

  .stat:nth-child(n + 4) {
    border-top: 1px solid var(--line);
  }
}

@media (max-width: 600px) {
  .strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .stat {
    border-left: 1px solid var(--line);
    border-top: 1px solid var(--line);
  }

  .stat:nth-child(odd) {
    border-left: none;
  }

  .stat:nth-child(-n + 2) {
    border-top: none;
  }
}

.layout {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(300px, 0.85fr);
  gap: 14px;
  align-items: start;
}

@media (max-width: 980px) {
  .layout {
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

.pane--graph {
  padding: 12px 14px 6px;
}

.pane__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
}

.pane__head h3 {
  margin: 0;
  color: var(--text);
  font-size: 13.5px;
  font-weight: 600;
}

.pane__head .muted {
  font-size: 11.5px;
}

.pane__more {
  color: var(--accent);
  font-size: 12.5px;
  text-decoration: none;
  white-space: nowrap;
}

.pane__more:hover {
  text-decoration: underline;
}

.pane__empty {
  margin: 0;
  padding: 18px 14px;
  color: var(--muted);
  font-size: 12.5px;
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
  color: inherit;
  text-decoration: none;
}

.rows > .row:first-child {
  border-top: none;
}

.row:hover {
  background: var(--bg-sunken);
}

.row.is-failed {
  box-shadow: inset 3px 0 0 var(--bad);
}

.row__top {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.row__code {
  color: var(--accent);
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
}

.row__time {
  margin-left: auto;
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 11.5px;
}

.row__meta {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 10px;
  color: var(--muted);
  font-size: 12px;
  min-width: 0;
}

.row__meta .mono {
  font-size: 12px;
}

.row__detail {
  flex: 1 1 120px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
