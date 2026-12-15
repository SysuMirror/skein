<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import {
  fetchWorker,
  fetchWorkers,
  type WorkerDetailResponse,
  type WorkerRecord,
} from "../api";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import StatusTag from "../components/StatusTag.vue";
import { dispatchStatusLabel, workerStatusLabel } from "../labels";
import { useLiveStore } from "../live";
import { formatUnixFull } from "../time";

const POLL_MS = 10000;

const route = useRoute();
const router = useRouter();
const live = useLiveStore();
const workers = ref<WorkerRecord[]>([]);
const loaded = ref(false);
const loading = ref(true);
const error = ref("");
const selectedId = ref<string | null>(null);
const detail = ref<WorkerDetailResponse | null>(null);
const detailLoading = ref(false);
const detailError = ref("");

let timer: number | undefined;
let disposed = false;
let listSeq = 0;
let detailSeq = 0;

const rows = computed(() => workers.value);
const countText = computed(() => (loaded.value ? String(workers.value.length) : "—"));

function errorMessage(err: unknown, fallback: string): string {
  if (err instanceof Error && err.message) return err.message;
  return fallback;
}

async function loadList() {
  const seq = ++listSeq;
  if (!loaded.value) loading.value = true;
  try {
    const body = await fetchWorkers({ limit: 500 });
    if (disposed || seq !== listSeq) return;
    if (!body || !Array.isArray(body.workers)) throw new Error("worker 响应缺少 workers");
    workers.value = body.workers;
    error.value = "";
    loaded.value = true;
  } catch (err) {
    if (disposed || seq !== listSeq) return;
    error.value = errorMessage(err, "加载 worker 失败");
  } finally {
    if (!disposed && seq === listSeq) loading.value = false;
  }
}

async function loadDetail(id: string) {
  const seq = ++detailSeq;
  detailLoading.value = true;
  if (detail.value?.worker.id !== id) detail.value = null;
  try {
    const body = await fetchWorker(id);
    if (disposed || seq !== detailSeq || selectedId.value !== id) return;
    detail.value = body;
    detailError.value = "";
  } catch (err) {
    if (disposed || seq !== detailSeq || selectedId.value !== id) return;
    detailError.value = errorMessage(err, "读取 worker 失败");
  } finally {
    if (!disposed && seq === detailSeq) detailLoading.value = false;
  }
}

function selectWorker(worker: WorkerRecord) {
  selectedId.value = worker.id;
  if (route.params.id !== worker.id) {
    void router.push(`/workers/${encodeURIComponent(worker.id)}`);
  }
  void loadDetail(worker.id);
}

function syncRoute(): void {
  const raw = route.params.id;
  const id = typeof raw === "string" ? raw : "";
  if (!id) {
    selectedId.value = null;
    detail.value = null;
    return;
  }
  if (selectedId.value !== id) {
    selectedId.value = id;
    void loadDetail(id);
  }
}

watch(() => route.params.id, syncRoute, { immediate: true });

function applyWorkers(list: WorkerRecord[]) {
  listSeq += 1;
  workers.value = list;
  error.value = "";
  loaded.value = true;
  loading.value = false;
}

watch(
  () => live.snapshot?.topology.workers,
  (list) => {
    if (Array.isArray(list)) applyWorkers(list);
  },
);

async function refresh() {
  await loadList();
  if (selectedId.value) await loadDetail(selectedId.value);
}

onMounted(() => {
  if (Array.isArray(live.snapshot?.topology.workers)) {
    applyWorkers(live.snapshot.topology.workers);
  } else {
    void loadList();
  }
  timer = window.setInterval(() => {
    if (live.state !== "open") void loadList();
  }, POLL_MS);
});

onBeforeUnmount(() => {
  disposed = true;
  if (timer !== undefined) window.clearInterval(timer);
});
</script>

<template>
  <section class="page" :class="{ 'page--error': error }" aria-labelledby="workers-heading">
    <header class="page-head">
      <div class="page-head__lead">
        <h2 id="workers-heading" class="page__title">Worker 执行</h2>
        <p class="page-sub">每个派工一个隔离执行会话；与 Router 的对话在左侧「对话」里。</p>
        <p class="count" title="当前列表中的 worker 总数">
          <span class="muted">总数</span>
          <span class="mono">{{ countText }}</span>
        </p>
      </div>
      <div class="page-head__actions">
        <button type="button" class="ghost" @click="refresh">刷新</button>
      </div>
    </header>

    <ErrorBar v-if="error" :message="error" @retry="refresh" />

    <p v-if="loading && !loaded" class="sr">正在加载 worker</p>
    <div v-if="loading && !loaded" class="split" aria-busy="true">
      <div class="pane">
        <div v-for="index in 4" :key="index" class="skeleton" aria-hidden="true">
          <span></span>
          <span></span>
          <span></span>
        </div>
      </div>
      <div class="pane">
        <div class="skeleton skeleton--tall" aria-hidden="true">
          <span></span>
          <span></span>
          <span></span>
        </div>
      </div>
    </div>
    <EmptyState
      v-else-if="loaded && workers.length === 0"
      title="暂无 worker"
      description="派工后节点会创建隔离的 worker，并在这里显示状态与转录。"
    />
    <div v-else-if="workers.length" class="split">
      <div class="pane pane--list">
        <div role="list" aria-label="worker 列表">
        <button
          v-for="row in rows"
          :key="row.id"
          type="button"
          class="session"
          role="listitem"
          :class="{ 'is-selected': row.id === selectedId }"
          :aria-pressed="row.id === selectedId"
          @click="selectWorker(row)"
        >
          <span class="session__top">
            <span class="worker-id mono" :title="row.id">{{ row.id }}</span>
            <StatusTag :status="row.state" :label="workerStatusLabel(row.state)" />
            <span class="session__time mono">{{ formatUnixFull(row.last_seen) }}</span>
          </span>
          <span class="session__meta">
            <span>{{ row.ticket_id ? `工单 #${row.ticket_id.slice(0, 8)}` : "未挂工单" }}</span>
            <span v-if="row.node_id">{{ row.node_id }}</span>
            <span v-if="row.repo_target">{{ row.repo_target }}</span>
            <span v-if="row.branch" class="mono">{{ row.branch }}</span>
          </span>
        </button>
        </div>
      </div>
      <div class="pane pane--transcript">
        <EmptyState
          v-if="!selectedId"
          title="未选择 worker"
          description="从左侧选择一条 worker 读取详情与转录。"
        />
        <ErrorBar v-else-if="detailError" :message="detailError" @retry="loadDetail(selectedId)" />
        <div v-else-if="detailLoading && !detail" class="muted pad">读取中…</div>
        <div v-else-if="detail" class="worker-detail">
          <header class="worker-detail__head">
            <h3>Worker 执行会话</h3>
            <p class="muted mono">{{ detail.worker.id }}</p>
          </header>
          <dl class="kv">
            <dt>Worker</dt>
            <dd class="mono">{{ detail.worker.id }}</dd>
            <dt>节点</dt>
            <dd class="mono">
              <router-link
                v-if="detail.worker.node_id"
                :to="`/nodes/${encodeURIComponent(detail.worker.node_id)}`"
                class="link"
              >
                {{ detail.worker.node_id }}
              </router-link>
              <span v-else>—</span>
            </dd>
            <dt>仓库目标</dt>
            <dd class="mono">{{ detail.worker.repo_target }}</dd>
            <dt>工单</dt>
            <dd class="mono">
              <router-link
                v-if="detail.worker.ticket_id"
                :to="`/tickets/${encodeURIComponent(detail.worker.ticket_id)}`"
                class="link"
              >
                {{ detail.worker.ticket_id }}
              </router-link>
              <span v-else>—</span>
            </dd>
            <dt>状态</dt>
            <dd>
              <StatusTag
                :status="detail.worker.state"
                :label="workerStatusLabel(detail.worker.state)"
              />
            </dd>
            <dt>分支</dt>
            <dd class="mono">{{ detail.worker.branch || "—" }}</dd>
            <dt>Head</dt>
            <dd class="mono">{{ detail.worker.head_sha || "—" }}</dd>
            <dt>Agent 会话</dt>
            <dd class="mono">{{ detail.worker.agent_session_id || "—" }}</dd>
            <dt>最近</dt>
            <dd class="mono">{{ formatUnixFull(detail.worker.last_seen) }}</dd>
          </dl>

          <h3>最近派工</h3>
          <p v-if="!detail.dispatch" class="muted">无</p>
          <dl v-else class="kv">
            <dt>状态</dt>
            <dd>
              <StatusTag
                :status="detail.dispatch.state"
                :label="dispatchStatusLabel(detail.dispatch.state)"
              />
            </dd>
            <dt>仓库目标</dt>
            <dd class="mono">{{ detail.dispatch.repo_target }}</dd>
            <dt>推送</dt>
            <dd>{{ detail.dispatch.pushed ? "已推送" : "未推送" }}</dd>
            <template v-if="detail.dispatch.push_error">
              <dt>推送错误</dt>
              <dd class="bad">{{ detail.dispatch.push_error }}</dd>
            </template>
            <dt>PR</dt>
            <dd class="mono">
              <a v-if="detail.dispatch.pr_url" :href="detail.dispatch.pr_url" target="_blank" rel="noreferrer">
                {{ detail.dispatch.pr_url }}
              </a>
              <span v-else>—</span>
            </dd>
          </dl>

          <h3>执行转录</h3>
          <p v-if="!detail.turns.length" class="muted">暂无轮次。节点上传执行转录后会显示在这里。</p>
          <div v-else class="turns">
            <article v-for="turn in detail.turns" :key="turn.turn_index" class="turn">
              <header class="turn__meta">
                <span class="mono">第 {{ turn.turn_index + 1 }} 轮</span>
                <span class="mono">{{ turn.head_sha ? turn.head_sha.slice(0, 12) : "—" }}</span>
                <span class="mono">{{ formatUnixFull(turn.created_at) }}</span>
              </header>
              <pre class="turn__text">{{ turn.text || "（转录未上传）" }}</pre>
            </article>
          </div>
        </div>
      </div>
    </div>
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
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  min-width: 0;
  margin-bottom: 14px;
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
  letter-spacing: 0;
  line-height: 1.35;
}

.page-head__actions {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 10px;
}

.page-sub {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.count {
  display: flex;
  gap: 8px;
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.count .mono {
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

.ghost:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.ghost:disabled {
  opacity: 0.45;
  cursor: default;
}

.page :deep(.empty) {
  padding: 36px 24px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  text-align: center;
}

.split {
  display: grid;
  grid-template-columns: minmax(0, 1.6fr) minmax(280px, 0.9fr);
  gap: 12px;
  align-items: start;
}

@media (max-width: 900px) {
  .split {
    grid-template-columns: 1fr;
  }
}

.pane {
  min-height: 240px;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.pane--list {
  overflow-x: auto;
}

.pane--transcript {
  padding: 16px;
}

.pane :deep(.empty) {
  border: none;
  border-radius: 0;
  background: transparent;
  box-shadow: none;
}

.session {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  padding: 10px 14px;
  border: 0;
  border-bottom: 1px solid var(--line);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.session:last-child {
  border-bottom: 0;
}

.session:hover {
  background: var(--bg-sunken);
}

.session.is-selected {
  background: var(--accent-soft);
}

.session:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.session__top {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.session__time {
  margin-left: auto;
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 11.5px;
}

.session__meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  color: var(--muted);
  font-size: 12px;
  min-width: 0;
}

.session__meta span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}

.worker-id {
  overflow: hidden;
  color: var(--accent);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mono {
  font-family: var(--mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.worker-detail__head {
  margin-bottom: 10px;
}

.worker-detail__head h3 {
  margin: 0 0 2px;
}

.worker-detail__head p {
  margin: 0;
  font-size: 11.5px;
  word-break: break-all;
}

.turns {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.worker-detail h3 {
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
  margin: 0;
}

.kv dt {
  color: var(--muted);
  font-size: 12px;
}

.kv dd {
  margin: 0;
  color: var(--text);
  font-size: 13px;
  word-break: break-word;
}

.kv dd.mono,
.turn__meta .mono {
  font-family: var(--mono);
  font-size: 12px;
}

.link,
.worker-detail a {
  color: var(--accent);
  text-decoration: none;
}

.link:hover,
.link:focus-visible,
.worker-detail a:hover,
.worker-detail a:focus-visible {
  text-decoration: underline;
}

.link:focus-visible,
.worker-detail a:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.bad {
  color: var(--bad);
}

.turn {
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--bg-sunken);
}

.turn__meta {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  padding: 6px 8px;
  border-bottom: 1px solid var(--line);
  color: var(--muted);
  font-size: 12px;
}

.turn__text {
  margin: 0;
  max-height: 260px;
  padding: 8px;
  overflow: auto;
  color: var(--text);
  font-family: var(--mono);
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-word;
}

.pad {
  padding: 16px;
  color: var(--muted);
  font-size: 13px;
}

.sr {
  margin: 0 0 8px;
  color: var(--muted);
  font-size: 13px;
}

.skeleton {
  display: grid;
  gap: 8px;
  padding: 14px;
}

.skeleton span {
  height: 10px;
  border-radius: 4px;
  background: var(--bg-sunken);
}

.skeleton--tall span {
  height: 16px;
}
</style>
