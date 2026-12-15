<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { fetchNodes, type NodeRecord } from "../api";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import NodeCard from "../components/NodeCard.vue";
import NodeDetailDrawer from "../components/NodeDetailDrawer.vue";
import { NODE_STALE_S, statusLabel as labelOfStatus } from "../labels";
import { useLiveStore } from "../live";
import { formatUnixFull } from "../time";

const POLL_MS = 10000;

interface NodeCardModel {
  key: string;
  title: string;
  nodeId: string;
  status: string;
  statusLabel: string;
  statusCode: string;
  host: string;
  repoTargets: string[];
  capacity: string;
  heartbeat: string;
  heartbeatStale: boolean;
  heartbeatTitle: string;
  statusTitle: string;
  online: boolean;
}

const nodes = ref<NodeRecord[]>([]);
const route = useRoute();
const router = useRouter();
const live = useLiveStore();
const selectedNodeId = ref<string | null>(null);
const loaded = ref(false);
const loading = ref(true);
const error = ref("");
const nowSec = ref(Date.now() / 1000);

let timer: number | undefined;
let disposed = false;
let requestSeq = 0;

function formatAge(age: number | null): string {
  if (age == null || !Number.isFinite(age)) return "";
  if (age < -1) return "时钟超前";
  const seconds = Math.max(0, Math.floor(age));
  if (seconds < 5) return "刚刚";
  if (seconds < 60) return `${seconds} 秒前`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} 分钟前`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours} 小时前`;
  return `${Math.floor(hours / 24)} 天前`;
}

function heartbeatAge(lastSeen: number, now: number): number | null {
  if (typeof lastSeen !== "number" || !Number.isFinite(lastSeen) || lastSeen <= 0) return null;
  if (!Number.isFinite(now)) return null;
  return now - lastSeen;
}

function asText(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function toCard(node: NodeRecord, index: number, now: number): NodeCardModel {
  const name = asText(node.name).trim();
  const nodeId = asText(node.id);
  const rawStatus = asText(node.status).trim();
  const normalized = rawStatus.toLowerCase();
  const offline = normalized === "offline";
  const age = heartbeatAge(node.last_seen, now);
  const fresh = age != null && age <= NODE_STALE_S;
  let status = rawStatus || "neutral";
  let statusLabel = rawStatus || "未知";
  let heartbeatStale = false;
  let online = false;
  if (offline) {
    status = "offline";
    statusLabel = labelOfStatus("offline");
  } else if (!fresh) {
    status = "warn";
    statusLabel = "疑似离线";
    heartbeatStale = true;
  } else if (normalized === "online") {
    status = "online";
    statusLabel = labelOfStatus("online");
    online = true;
  } else if (rawStatus) {
    statusLabel = labelOfStatus(normalized, rawStatus);
  }
  const stamp = formatUnixFull(node.last_seen);
  const relative = formatAge(age);
  const heartbeat = stamp === "—" ? "—" : relative ? `${stamp} ${relative}` : stamp;
  const heartbeatTitle = heartbeatStale
    ? `已超过 ${NODE_STALE_S} 秒没有心跳，记录状态仍不是 offline`
    : "";
  const statusTitle = heartbeatStale
    ? `记录状态 ${rawStatus || "空"}。心跳超过 ${NODE_STALE_S} 秒，不用离线的红色。`
    : rawStatus && statusLabel !== rawStatus
      ? rawStatus
      : "";
  const repoTargets = Array.isArray(node.repo_targets) ? node.repo_targets : [];
  const capacity = Number.isFinite(node.max_workers) ? String(node.max_workers) : "—";
  return {
    key: `${nodeId || "node"}-${index}`,
    title: name || nodeId || "未命名节点",
    nodeId: nodeId || "—",
    status,
    statusLabel,
    statusCode: heartbeatStale && rawStatus ? rawStatus : "",
    host: asText(node.host).trim() || "—",
    repoTargets,
    capacity,
    heartbeat,
    heartbeatStale,
    heartbeatTitle,
    statusTitle,
    online,
  };
}

const cards = computed(() => nodes.value.map((node, index) => toCard(node, index, nowSec.value)));
const selectedNode = computed(
  () => nodes.value.find((node) => node.id === selectedNodeId.value) ?? null,
);

function selectNode(id: string): void {
  selectedNodeId.value = id;
  if (route.params.id !== id) {
    void router.push(`/nodes/${encodeURIComponent(id)}`);
  }
}

function closeNode(): void {
  void router.replace("/nodes");
}

function syncNodeRoute(): void {
  const raw = route.params.id;
  selectedNodeId.value = typeof raw === "string" ? raw : null;
}

watch(() => route.params.id, syncNodeRoute, { immediate: true });
const onlineCount = computed(() => cards.value.filter((card) => card.online).length);
const countText = computed(() => (loaded.value ? `${onlineCount.value} / ${nodes.value.length}` : "—"));

function errorMessage(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  return "加载节点失败";
}

async function load() {
  const seq = ++requestSeq;
  if (!loaded.value) loading.value = true;
  try {
    const body = await fetchNodes();
    if (disposed || seq !== requestSeq) return;
    if (!body || !Array.isArray(body.nodes)) {
      throw new Error("节点响应缺少 nodes");
    }
    nowSec.value = Date.now() / 1000;
    nodes.value = body.nodes;
    error.value = "";
    loaded.value = true;
  } catch (err) {
    if (disposed || seq !== requestSeq) return;
    nowSec.value = Date.now() / 1000;
    error.value = errorMessage(err);
  } finally {
    if (!disposed && seq === requestSeq) loading.value = false;
  }
}

function applyNodes(list: NodeRecord[]) {
  requestSeq += 1;
  nowSec.value = Date.now() / 1000;
  nodes.value = list;
  error.value = "";
  loaded.value = true;
  loading.value = false;
}

watch(
  () => live.snapshot?.topology.nodes,
  (list) => {
    if (Array.isArray(list)) applyNodes(list);
  },
);

onMounted(() => {
  if (Array.isArray(live.snapshot?.topology.nodes)) {
    applyNodes(live.snapshot.topology.nodes);
  } else {
    void load();
  }
  timer = window.setInterval(() => {
    nowSec.value = Date.now() / 1000;
    if (live.state !== "open") void load();
  }, POLL_MS);
});

onBeforeUnmount(() => {
  disposed = true;
  if (timer !== undefined) window.clearInterval(timer);
});
</script>

<template>
  <section class="page" aria-labelledby="nodes-heading">
    <header class="page-head">
      <h2 id="nodes-heading" class="page__title">节点</h2>
      <div class="page-head__actions">
        <p class="count" :title="`在线数 / 总数。在线指状态为 online，且最近心跳不超过 ${NODE_STALE_S} 秒`">
          <span class="muted">在线</span>
          <span class="mono">{{ countText }}</span>
        </p>
        <button type="button" class="ghost" @click="load">刷新</button>
      </div>
    </header>

    <ErrorBar v-if="error" :message="error" @retry="load" />

    <p v-if="loading && !loaded" class="sr">正在加载节点</p>
    <div v-if="loading && !loaded" class="cards" aria-busy="true">
      <div v-for="index in 3" :key="index" class="skeleton" aria-hidden="true">
        <span></span>
        <span></span>
        <span></span>
        <span></span>
      </div>
    </div>
    <EmptyState
      v-else-if="loaded && nodes.length === 0"
      title="尚无节点接入"
      description="在目标机器部署 node agent，拨入后会自动出现在这里。"
    />
    <div v-else-if="cards.length" class="cards">
      <NodeCard
        v-for="card in cards"
        :key="card.key"
        :title="card.title"
        :node-id="card.nodeId"
        :status="card.status"
        :status-label="card.statusLabel"
        :status-code="card.statusCode"
        :host="card.host"
        :repo-targets="card.repoTargets"
        :capacity="card.capacity"
        :heartbeat="card.heartbeat"
        :heartbeat-stale="card.heartbeatStale"
        :heartbeat-title="card.heartbeatTitle"
        :status-title="card.statusTitle"
        @select="selectNode"
      />
    </div>
    <NodeDetailDrawer
      v-if="selectedNode"
      :node="selectedNode"
      @close="closeNode"
    />
  </section>
</template>

<style scoped>
.page {
  container-type: inline-size;
  position: relative;
  width: 100%;
  min-width: 0;
  max-width: 100%;
  overflow-x: clip;
}

.page-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-width: 0;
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

.page-head__actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex: 0 0 auto;
  min-width: 0;
}

.count {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  white-space: nowrap;
}

.count .mono {
  color: var(--muted);
  font-size: 13px;
  font-weight: 400;
}

.ghost {
  flex: 0 0 auto;
  padding: 6px 12px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 13px/1.4 var(--sans);
  letter-spacing: 0;
  cursor: pointer;
}

.ghost:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.ghost:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
  border-color: var(--accent);
  color: var(--accent);
}

.cards {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  min-width: 0;
}

.skeleton {
  min-height: 148px;
  padding: 16px;
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  border-left: 3px solid var(--line-strong);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
}

.skeleton span {
  display: block;
  width: 88%;
  height: 10px;
  margin: 12px 0;
  border-radius: 999px;
  background: var(--bg-sunken);
}

.skeleton span:first-child {
  width: 46%;
  height: 14px;
}

.skeleton span:nth-child(3) {
  width: 72%;
}

.sr {
  position: absolute;
  width: 1px;
  height: 1px;
  margin: -1px;
  padding: 0;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

@container (max-width: 920px) {
  .cards {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@container (max-width: 520px) {
  .cards {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
