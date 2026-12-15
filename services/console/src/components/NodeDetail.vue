<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from "vue";
import {
  fetchWorkers,
  fetchTopology,
  type Dispatch,
  type NodeRecord,
  type WorkerRecord,
} from "../api";
import { dispatchStatusLabel, statusLabel, workerStatusLabel } from "../labels";
import { useLiveStore } from "../live";
import { formatShort } from "../time";
import ErrorBar from "./ErrorBar.vue";
import StatusTag from "./StatusTag.vue";

const props = defineProps<{ node: NodeRecord }>();

const live = useLiveStore();
const workers = ref<WorkerRecord[]>([]);
const dispatches = ref<Dispatch[]>([]);
const loading = ref(false);
const error = ref<string | null>(null);
let alive = true;
let loadSeq = 0;

function fmt(ts: number | null | undefined): string {
  if (!ts || !Number.isFinite(ts)) return "—";
  return formatShort(ts, "—");
}

function applyFromSnapshot(nodeId: string): boolean {
  const topology = live.snapshot?.topology;
  if (!topology) return false;
  workers.value = topology.workers.filter((worker) => worker.node_id === nodeId);
  dispatches.value = topology.dispatches
    .filter((item) => item.node_id === nodeId)
    .slice(0, 30);
  loading.value = false;
  error.value = null;
  return true;
}

async function load(forceRest = false) {
  const nodeId = props.node.id;
  const seq = ++loadSeq;
  if (!forceRest && applyFromSnapshot(nodeId)) return;
  loading.value = true;
  error.value = null;
  try {
    const [workerBody, topology] = await Promise.all([
      fetchWorkers({ limit: 500 }),
      fetchTopology(),
    ]);
    if (!alive || seq !== loadSeq || props.node.id !== nodeId) return;
    workers.value = workerBody.workers.filter((worker) => worker.node_id === nodeId);
    dispatches.value = topology.dispatches
      .filter((item) => item.node_id === nodeId)
      .slice(0, 30);
  } catch (err) {
    if (alive && seq === loadSeq) {
      error.value = err instanceof Error ? err.message : "节点详情加载失败";
    }
  } finally {
    if (alive && seq === loadSeq) loading.value = false;
  }
}

watch(
  () => props.node.id,
  () => void load(false),
  { immediate: true },
);

watch(
  () => live.snapshot?.topology,
  (topology) => {
    if (topology) applyFromSnapshot(props.node.id);
  },
);

onBeforeUnmount(() => {
  alive = false;
});
</script>

<template>
  <aside class="detail" aria-label="节点详情">
    <header class="detail__head">
      <h3>{{ node.name || node.id }}</h3>
      <p class="mono muted">{{ node.id }}</p>
    </header>

    <error-bar v-if="error" :message="error" @retry="load(true)" />
    <p v-if="loading" class="muted pad">加载中…</p>

    <dl class="kv">
      <div>
        <dt>状态</dt>
        <dd><status-tag :status="node.status" :label="statusLabel(node.status)" /></dd>
      </div>
      <div>
        <dt>主机</dt>
        <dd class="mono">{{ node.host || "—" }}</dd>
      </div>
      <div>
        <dt>仓库目标</dt>
        <dd>{{ node.repo_targets.join(" · ") || "—" }}</dd>
      </div>
      <div>
        <dt>容量</dt>
        <dd class="mono">{{ node.max_workers }}</dd>
      </div>
      <div>
        <dt>最近心跳</dt>
        <dd class="mono">{{ fmt(node.last_seen) }}</dd>
      </div>
    </dl>

    <section class="block">
      <header class="block__head">
        <h4>Worker</h4>
        <span class="mono count">{{ workers.length }}</span>
      </header>
      <p v-if="!workers.length" class="muted small">该节点暂无 worker</p>
      <ul v-else class="rows">
        <li v-for="worker in workers" :key="worker.id">
          <span class="row__top">
            <router-link :to="`/workers/${encodeURIComponent(worker.id)}`" class="mono link">
              {{ worker.id.slice(0, 12) }}
            </router-link>
            <status-tag :status="worker.state" :label="workerStatusLabel(worker.state)" />
            <span class="row__time mono">{{ fmt(worker.updated_at) }}</span>
          </span>
          <span class="row__meta">
            <span>
              工单
              <router-link
                v-if="worker.ticket_id"
                :to="`/tickets/${encodeURIComponent(worker.ticket_id)}`"
                class="mono link"
              >{{ worker.ticket_id.slice(0, 8) }}</router-link>
              <template v-else>—</template>
            </span>
            <span class="mono">{{ worker.branch || "无分支" }}</span>
          </span>
        </li>
      </ul>
    </section>

    <section class="block">
      <header class="block__head">
        <h4>派工</h4>
        <span class="mono count">{{ dispatches.length }}</span>
      </header>
      <p v-if="!dispatches.length" class="muted small">该节点暂无派工记录</p>
      <ul v-else class="rows">
        <li v-for="item in dispatches" :key="item.id">
          <span class="row__top">
            <router-link :to="`/tickets/${encodeURIComponent(item.ticket_id)}`" class="mono link">
              {{ item.ticket_id.slice(0, 8) }}
            </router-link>
            <span class="state" :class="`state--${item.state}`">{{ dispatchStatusLabel(item.state) }}</span>
            <span class="row__time mono">{{ fmt(item.updated_at) }}</span>
          </span>
          <span class="row__meta">
            <span class="mono">{{ item.repo_target || "—" }}</span>
            <router-link
              v-if="item.worker_id"
              :to="`/workers/${encodeURIComponent(item.worker_id)}`"
              class="mono link"
            >{{ item.worker_id.slice(0, 8) }}</router-link>
            <span v-else class="mono muted">—</span>
          </span>
        </li>
      </ul>
    </section>
  </aside>
</template>

<style scoped>
.detail {
  padding: 14px 16px;
  min-width: 0;
}

.detail__head {
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line);
}

.detail__head h3 {
  margin: 0;
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.detail__head p {
  margin: 3px 0 0;
  font-size: 12px;
  overflow-wrap: anywhere;
}

.kv {
  display: flex;
  flex-direction: column;
  margin: 4px 0 0;
  font-size: 13px;
}

.kv div {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding: 7px 0;
  border-bottom: 1px solid var(--line);
}

.kv dt {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  flex: 0 0 auto;
}

.kv dd {
  margin: 0;
  min-width: 0;
  text-align: right;
  overflow-wrap: anywhere;
}

.block {
  margin-top: 14px;
}

.block__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 4px;
}

.block__head h4 {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  font-weight: 600;
}

.count {
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 400;
}

.small {
  margin: 6px 0;
  font-size: 12.5px;
}

.rows {
  list-style: none;
  margin: 0;
  padding: 0;
}

.rows li {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 0;
  border-top: 1px solid var(--line);
}

.row__top {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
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
}

.state {
  font-size: 12px;
  color: var(--muted);
}

.state--done {
  color: var(--ok);
}

.state--failed {
  color: var(--bad);
}

.state--dispatched,
.state--running {
  color: var(--accent);
}

.muted {
  color: var(--muted);
}

.mono {
  font-family: var(--mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.pad {
  padding: 8px 0;
  font-size: 13px;
}

.link {
  color: var(--accent);
  text-decoration: none;
}

.link:hover,
.link:focus-visible {
  text-decoration: underline;
}
</style>
