<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { fetchNodes, type NodeRecord } from "../api";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import NodeDetail from "../components/NodeDetail.vue";
import StatusTag from "../components/StatusTag.vue";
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
      <div class="page-head__lead">
        <h2 id="nodes-heading" class="page__title">节点</h2>
        <p class="page-sub">部署 node agent 的机器，拨入后自动出现。</p>
      </div>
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
    <div v-if="loading && !loaded" class="pane" aria-busy="true">
      <div v-for="index in 3" :key="index" class="skeleton" aria-hidden="true">
        <span></span>
        <span></span>
      </div>
    </div>
    <EmptyState
      v-else-if="loaded && nodes.length === 0"
      title="尚无节点接入"
      description="在目标机器部署 node agent，拨入后会自动出现在这里。"
    />
    <div v-else-if="cards.length" class="split">
      <div class="pane pane--list">
        <div role="list" aria-label="节点列表">
          <button
            v-for="card in cards"
            :key="card.key"
            type="button"
            class="row"
            role="listitem"
            :class="{ 'is-selected': card.nodeId === selectedNodeId }"
            :aria-pressed="card.nodeId === selectedNodeId"
            @click="selectNode(card.nodeId)"
          >
            <span class="row__top">
              <span class="row__name">{{ card.title }}</span>
              <span class="row__status" :title="card.statusTitle || undefined">
                <status-tag :status="card.status" :label="card.statusLabel" />
                <span v-if="card.statusCode" class="mono status-code">{{ card.statusCode }}</span>
              </span>
              <span
                class="row__time mono"
                :class="{ 'is-stale': card.heartbeatStale }"
                :title="card.heartbeatTitle || card.heartbeat"
              >{{ card.heartbeat }}</span>
            </span>
            <span class="row__meta">
              <span class="mono">{{ card.nodeId }}</span>
              <span class="mono">{{ card.host }}</span>
              <span v-for="(tag, index) in card.repoTargets" :key="`${index}-${tag}`" class="tag">{{ tag }}</span>
              <span v-if="!card.repoTargets.length" class="muted">未声明仓库</span>
              <span>容量 {{ card.capacity }}</span>
            </span>
          </button>
        </div>
      </div>
      <div class="pane pane--detail">
        <EmptyState
          v-if="!selectedNode"
          title="未选择节点"
          description="从左侧选择一个节点查看详情。"
        />
        <NodeDetail v-else :node="selectedNode" />
      </div>
    </div>
  </section>
</template>

<style scoped>
.page {
  position: relative;
  width: 100%;
  min-width: 0;
  max-width: 100%;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  min-width: 0;
  margin-bottom: 12px;
}

.page-head__lead {
  min-width: 0;
}

.page-head .page__title {
  min-width: 0;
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
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 13px/1.4 var(--sans);
  cursor: pointer;
}

.ghost:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.ghost:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.split {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(300px, 0.85fr);
  gap: 14px;
  align-items: start;
}

@media (max-width: 960px) {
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

.row {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  padding: 10px 14px;
  border: 0;
  border-top: 1px solid var(--line);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.row:first-child {
  border-top: 0;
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
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.row__name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text);
  font-size: 13.5px;
  font-weight: 600;
}

.row__status {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex: 0 0 auto;
}

.status-code {
  color: var(--muted);
  font-size: 11.5px;
}

.row__time {
  margin-left: auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--muted);
  font-size: 11.5px;
}

.row__time.is-stale {
  color: var(--warn);
}

.row__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 10px;
  min-width: 0;
  color: var(--muted);
  font-size: 12px;
}

.row__meta .mono {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}

.tag {
  padding: 0 7px;
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--text);
  font-size: 11.5px;
  line-height: 1.7;
}

.page :deep(.empty) {
  padding: 30px 18px;
  text-align: center;
}

.skeleton {
  display: grid;
  gap: 8px;
  padding: 14px;
  border-top: 1px solid var(--line);
}

.skeleton:first-child {
  border-top: 0;
}

.skeleton span {
  display: block;
  width: 88%;
  height: 10px;
  border-radius: 4px;
  background: var(--bg-sunken);
}

.skeleton span:first-child {
  width: 46%;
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
</style>
