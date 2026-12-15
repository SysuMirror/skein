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
const workerCount = computed(() =>
  Object.values(summary.value?.workers.by_state ?? {}).reduce((total, value) => total + value, 0),
);
const activeCount = computed(() =>
  ["staged", "assigned", "running"].reduce((total, key) => total + (byStatus.value[key] ?? 0), 0),
);
const finishedCount = computed(() =>
  ["done", "rejected"].reduce((total, key) => total + (byStatus.value[key] ?? 0), 0),
);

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
      <h2 class="page__title">
        总览
        <span v-if="live.state === 'open'" class="page__note">实时</span>
      </h2>
      <button type="button" class="ghost" :disabled="loading" @click="load()">刷新</button>
    </header>
    <ErrorBar v-if="error" :message="error" @retry="load()" />
    <p v-if="loading && !summary && !topology" class="muted load">加载中</p>

    <div v-if="summary" class="metrics">
      <div class="metric metric--attention">
        <span class="metric__label">待验收</span>
        <span class="metric__value">{{ reviewCount }}</span>
        <span class="metric__hint">需要人做决定</span>
      </div>
      <div class="metric">
        <span class="metric__label">进行中</span>
        <span class="metric__value">{{ activeCount }}</span>
        <span class="metric__hint">待派 / 已派 / 正在做</span>
      </div>
      <div class="metric">
        <span class="metric__label">已结束</span>
        <span class="metric__value">{{ finishedCount }}</span>
        <span class="metric__hint">已验收或已驳回</span>
      </div>
      <div class="metrics__aside">
        <span>触发 <b class="mono">{{ summary.triggers.total }}</b></span>
        <span>Worker <b class="mono">{{ workerCount }}</b></span>
      </div>
    </div>

    <section v-if="recentDispatches.length" class="dispatches">
      <h3>最近派工</h3>
      <div class="scroll">
        <table class="dense">
          <thead>
            <tr>
              <th scope="col">时间</th>
              <th scope="col">工单</th>
              <th scope="col">仓库目标</th>
              <th scope="col">节点</th>
              <th scope="col">状态</th>
              <th scope="col">说明</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in recentDispatches"
              :key="row.id"
              :class="{ 'is-failed': row.failed }"
            >
              <td class="mono">{{ row.at }}</td>
              <td class="mono">
                <router-link :to="`/tickets/${encodeURIComponent(row.ticketId)}`" class="link">
                  {{ row.code }}
                </router-link>
              </td>
              <td class="meta-cell">{{ row.repo_target }}</td>
              <td class="meta-cell">
                <router-link
                  v-if="row.nodeId"
                  :to="`/nodes/${encodeURIComponent(row.nodeId)}`"
                  class="link"
                >
                  {{ row.node }}
                </router-link>
                <span v-else>—</span>
              </td>
              <td><status-tag :status="row.state" :label="row.stateLabel" /></td>
              <td>
                <span class="detail" :title="row.detail || undefined">{{ row.detail || "—" }}</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <MeshGraph
      v-if="topology"
      :nodes="topology.nodes"
      :tickets="topology.tickets"
      :dispatches="topology.dispatches"
      :workers="topology.workers"
    />
  </section>
</template>

<style scoped>
.page {
  min-width: 0;
  max-width: 100%;
  overflow-x: clip;
}

.page-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
}

.page-head .page__title {
  min-width: 0;
  margin: 0;
  color: var(--text);
  font-family: var(--serif);
  font-size: 24px;
  font-weight: 600;
  letter-spacing: 0;
  line-height: 1.35;
}

.page__note {
  margin-left: 10px;
  color: var(--muted);
  font-family: var(--sans);
  font-size: 13px;
  font-weight: 400;
  letter-spacing: 0;
  line-height: 1.6;
  vertical-align: 2px;
}

.ghost {
  flex: 0 0 auto;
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

.ghost:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.ghost:disabled {
  opacity: 0.45;
  cursor: default;
}

.load {
  margin: 0 0 10px;
}

.metrics {
  display: flex;
  flex-wrap: wrap;
  align-items: stretch;
  gap: 12px;
  min-width: 0;
  max-width: 100%;
  margin: 0 0 16px;
}

.metric {
  display: flex;
  flex: 1 1 160px;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  min-width: 132px;
  max-width: 100%;
  padding: 12px 16px;
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
}

.metric__label {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.metric__value {
  color: var(--text);
  font-family: var(--serif);
  font-size: 26px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  line-height: 1.15;
}

.metric__hint {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.metric--attention .metric__value {
  color: var(--seal);
}

.metrics__aside {
  display: flex;
  align-items: center;
  gap: 16px;
  margin-left: auto;
  color: var(--muted);
  font-size: 12px;
}

.metrics__aside b {
  margin-left: 4px;
  color: var(--text);
  font-weight: 600;
}

.dispatches {
  margin: 0 0 16px;
  padding: 14px 16px 8px;
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
}

.dispatches h3 {
  margin: 0 0 8px;
  color: var(--text);
  font-family: var(--sans);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0;
}

.scroll {
  max-width: 100%;
  overflow-x: auto;
}

.dense {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.dense th {
  padding: 8px 10px;
  border-bottom: 1px solid var(--line);
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  letter-spacing: 0;
  text-align: left;
  white-space: nowrap;
}

.dense td {
  padding: 9px 10px;
  border-bottom: 1px solid var(--line);
  text-align: left;
  vertical-align: top;
  overflow-wrap: anywhere;
}

.dense tbody tr:hover td {
  background: var(--bg-sunken);
}

.dense tr.is-failed td:first-child {
  box-shadow: inset 2px 0 0 var(--bad);
}

.mono {
  font-family: var(--mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.meta-cell {
  font-size: 12.5px;
}

.detail {
  display: block;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.link {
  color: var(--accent);
  text-decoration: none;
}

.link:hover,
.link:focus-visible {
  text-decoration: underline;
}

.link:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
</style>
