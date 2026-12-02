<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import {
  fetchWorkers,
  fetchTopology,
  type Dispatch,
  type NodeRecord,
  type WorkerRecord,
} from "../api";
import { dispatchStatusLabel, statusLabel, workerStatusLabel } from "../labels";
import { useLiveStore } from "../live";
import ErrorBar from "./ErrorBar.vue";
import StatusTag from "./StatusTag.vue";

const props = defineProps<{ node: NodeRecord }>();
const emit = defineEmits<{ (event: "close"): void }>();

const live = useLiveStore();
const workers = ref<WorkerRecord[]>([]);
const dispatches = ref<Dispatch[]>([]);
const loading = ref(false);
const error = ref<string | null>(null);
const closeBtn = ref<HTMLButtonElement | null>(null);
let previousFocus: HTMLElement | null = null;
let alive = true;
let loadSeq = 0;

function fmt(ts: number | null | undefined): string {
  if (!ts || !Number.isFinite(ts)) return "—";
  const date = new Date(ts * 1000);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(
    date.getMinutes(),
  )}`;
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

function onKey(event: KeyboardEvent) {
  if (event.key === "Escape") emit("close");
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

onMounted(() => {
  previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  window.addEventListener("keydown", onKey);
  void nextTick(() => closeBtn.value?.focus());
});
onBeforeUnmount(() => {
  alive = false;
  window.removeEventListener("keydown", onKey);
  if (previousFocus && document.contains(previousFocus)) {
    previousFocus.focus();
  }
});
</script>

<template>
  <div class="mask" @click="emit('close')"></div>
  <aside class="drawer" role="dialog" aria-modal="true" aria-label="节点详情">
    <header class="drawer__head">
      <div>
        <h3>{{ node.name || node.id }}</h3>
        <p class="mono muted">{{ node.id }}</p>
      </div>
      <button
        ref="closeBtn"
        type="button"
        class="drawer__close"
        aria-label="关闭"
        @click="emit('close')"
      >
        ×
      </button>
    </header>

    <error-bar v-if="error" :message="error" @retry="load(true)" />
    <p v-if="loading" class="muted pad">加载中…</p>

    <section class="block">
      <h4>节点</h4>
      <dl class="kv">
        <dt>状态</dt>
        <dd><status-tag :status="node.status" :label="statusLabel(node.status)" /></dd>
        <dt>主机</dt>
        <dd class="mono">{{ node.host || "—" }}</dd>
        <dt>仓库目标</dt>
        <dd>{{ node.repo_targets.join(" · ") || "—" }}</dd>
        <dt>容量</dt>
        <dd class="mono">{{ node.max_workers }}</dd>
        <dt>最近心跳</dt>
        <dd class="mono">{{ fmt(node.last_seen) }}</dd>
      </dl>
    </section>

    <section class="block">
      <h4>Worker <span class="muted">{{ workers.length }}</span></h4>
      <div v-if="workers.length" class="rows">
        <div v-for="worker in workers" :key="worker.id" class="row">
          <router-link :to="`/workers/${encodeURIComponent(worker.id)}`" class="mono link">
            {{ worker.id }}
          </router-link>
          <span class="muted">
            工单
            <router-link
              v-if="worker.ticket_id"
              :to="`/tickets/${encodeURIComponent(worker.ticket_id)}`"
              class="mono link"
            >
              {{ worker.ticket_id.slice(0, 8) }}
            </router-link>
            <span v-else>—</span>
          </span>
          <span class="muted">{{ workerStatusLabel(worker.state) }}</span>
          <span class="muted mono">{{ worker.branch || "无分支" }}</span>
          <span class="muted mono">{{ fmt(worker.updated_at) }}</span>
        </div>
      </div>
      <p v-else class="muted">该节点暂无 worker</p>
    </section>

    <section class="block">
      <h4>派工 <span class="muted">{{ dispatches.length }}</span></h4>
      <div v-if="dispatches.length" class="rows">
        <div v-for="item in dispatches" :key="item.id" class="row">
          <router-link :to="`/tickets/${encodeURIComponent(item.ticket_id)}`" class="mono link">
            {{ item.ticket_id.slice(0, 8) }}
          </router-link>
          <router-link
            v-if="item.worker_id"
            :to="`/workers/${encodeURIComponent(item.worker_id)}`"
            class="mono link"
          >
            {{ item.worker_id.slice(0, 8) }}
          </router-link>
          <span v-else class="mono muted">—</span>
          <span class="state" :class="`state--${item.state}`">{{ dispatchStatusLabel(item.state) }}</span>
          <span class="muted mono">{{ item.repo_target || "—" }}</span>
          <span class="muted mono">{{ fmt(item.updated_at) }}</span>
        </div>
      </div>
      <p v-else class="muted">该节点暂无派工记录</p>
    </section>
  </aside>
</template>

<style scoped>
.mask {
  position: fixed;
  inset: 0;
  z-index: 90;
  background: rgba(2, 3, 10, 0.55);
  backdrop-filter: blur(3px);
}

.drawer {
  position: fixed;
  top: 0;
  right: 0;
  z-index: 100;
  width: 560px;
  max-width: 96vw;
  height: 100%;
  overflow-y: auto;
  padding: 20px 22px 40px;
  background: linear-gradient(270deg, rgba(10, 16, 36, 0.98), rgba(6, 9, 20, 0.96));
  box-shadow: -1px 0 0 rgba(79, 216, 235, 0.35), -30px 0 60px rgba(0, 0, 0, 0.6);
  color: var(--text);
}

.drawer__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line);
}

.drawer__head h3 {
  margin: 0;
  font-size: 17px;
  letter-spacing: 0.08em;
  text-shadow: 0 0 12px rgba(79, 216, 235, 0.4);
}

.drawer__head p {
  margin: 4px 0 0;
  font-size: 11px;
}

.drawer__close {
  flex: 0 0 auto;
  padding: 0 6px 4px;
  background: transparent;
  border: none;
  color: var(--muted);
  font-size: 22px;
  line-height: 1;
  cursor: pointer;
}

.drawer__close:hover,
.drawer__close:focus-visible {
  color: var(--cyan);
}

.drawer__close:focus-visible {
  outline: 1px solid var(--cyan);
  outline-offset: 2px;
}

.block {
  margin-top: 16px;
  padding-left: 12px;
  border-left: 1px solid rgba(79, 216, 235, 0.3);
}

.block h4 {
  display: flex;
  gap: 8px;
  margin: 0 0 8px;
  color: var(--cyan);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.18em;
}

.kv {
  display: grid;
  grid-template-columns: 80px 1fr;
  gap: 5px 10px;
  margin: 0;
  font-size: 12px;
}

.kv dt {
  color: var(--muted);
}

.kv dd {
  margin: 0;
  overflow-wrap: anywhere;
}

.rows {
  display: flex;
  flex-direction: column;
}

.row {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
  padding: 6px 0;
  border-bottom: 1px solid rgba(125, 137, 184, 0.1);
  font-size: 12px;
}

.state {
  font-family: var(--mono);
  font-size: 11px;
}

.state--done {
  color: var(--ok);
}

.state--failed {
  color: var(--bad);
}

.state--dispatched {
  color: var(--cyan);
}

.muted {
  color: var(--muted);
}

.mono {
  font-family: var(--mono);
  font-variant-numeric: tabular-nums;
}

.pad {
  padding: 10px 0;
}

.link {
  color: var(--cyan);
  text-decoration: none;
}

.link:hover,
.link:focus-visible {
  text-decoration: underline;
}

.link:focus-visible {
  outline: 1px solid var(--cyan);
  outline-offset: 2px;
}
</style>
