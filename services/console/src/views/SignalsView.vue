<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { fetchSignals, type Signal } from "../api";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import SignalCard from "../components/SignalCard.vue";
import { useLiveStore } from "../live";
import { formatShort } from "../time";

interface SignalField {
  label: string;
  value: string;
  mono: boolean;
  wide?: boolean;
  to?: string;
}

interface SignalGroup {
  kind: string;
  title: string;
  tone: "bad" | "warn" | "muted";
  items: Signal[];
}

const GROUP_ORDER = [
  "dispatch_timeout",
  "dispatch_stalled",
  "dispatch_failed",
  "node_offline_with_work",
] as const;

const KNOWN_KINDS = new Set<string>(GROUP_ORDER);
const POLL_MS = 10_000;

const live = useLiveStore();
const signals = ref<Signal[] | null>(null);
const error = ref("");
const refreshing = ref(false);
const lastRefreshAt = ref<number | null>(null);

let pollTimer: ReturnType<typeof setInterval> | undefined;
let requestSeq = 0;

const groups = computed(() => groupSignals(signals.value ?? []));
const countText = computed(() => (signals.value == null ? "—" : `共 ${signals.value.length} 条`));
const refreshText = computed(() =>
  lastRefreshAt.value == null ? "—" : formatShort(lastRefreshAt.value, "—"),
);
const showSkeleton = computed(() => signals.value === null && error.value === "");
const showEmpty = computed(
  () => signals.value !== null && signals.value.length === 0 && error.value === "",
);

function text(value: string | null | undefined): string {
  if (value == null || value.trim() === "") return "—";
  return value;
}

function field(
  label: string,
  value: string | null | undefined,
  mono: boolean,
  wide = false,
  to?: string,
): SignalField {
  const item: SignalField = { label, value: text(value), mono };
  if (wide) item.wide = true;
  if (to) item.to = to;
  return item;
}

function ticketLink(id?: string | null): string | undefined {
  return id && id.trim() ? `/tickets/${encodeURIComponent(id)}` : undefined;
}

function nodeLink(id?: string | null): string | undefined {
  return id && id.trim() ? `/nodes/${encodeURIComponent(id)}` : undefined;
}

function formatMinutes(ageS: number | undefined): string {
  if (typeof ageS !== "number" || !Number.isFinite(ageS)) return "—";
  return `${Math.max(0, Math.round(ageS / 60))} 分钟`;
}

function kindOf(signal: Signal): string {
  const kind = signal.kind.trim();
  return kind || "unknown";
}

function toneOf(kind: string): "bad" | "warn" | "muted" {
  if (kind === "dispatch_timeout" || kind === "dispatch_stalled") return "warn";
  if (kind === "dispatch_failed" || kind === "node_offline_with_work") {
    return "bad";
  }
  return "muted";
}

function titleOf(kind: string): string {
  switch (kind) {
    case "dispatch_timeout":
      return "派单超时";
    case "dispatch_stalled":
      return "执行长时间无进展";
    case "dispatch_failed":
      return "派工失败";
    case "node_offline_with_work":
      return "节点离线但有在途工单";
    default:
      return kind;
  }
}

function fieldsOf(signal: Signal): SignalField[] {
  switch (kindOf(signal)) {
    case "dispatch_timeout":
      return [
        field("工单", signal.ticket_id, true, false, ticketLink(signal.ticket_id)),
        field("节点", signal.node_id, true, false, nodeLink(signal.node_id)),
        field("已等待", formatMinutes(signal.age_s), true),
      ];
    case "dispatch_stalled":
      return [
        field("工单", signal.ticket_id, true, false, ticketLink(signal.ticket_id)),
        field("节点", signal.node_id, true, false, nodeLink(signal.node_id)),
        field("无进展", formatMinutes(signal.age_s), true),
        field("最后进度", signal.detail, false, true),
      ];
    case "dispatch_failed":
      return [
        field("工单", signal.ticket_id, true, false, ticketLink(signal.ticket_id)),
        field("节点", signal.node_id, true, false, nodeLink(signal.node_id)),
        field("详情", signal.detail, false, true),
      ];
    case "node_offline_with_work":
      return [
        field("节点", signal.node_id, true, false, nodeLink(signal.node_id)),
        field("工单", signal.ticket_id, true, false, ticketLink(signal.ticket_id)),
      ];
    default:
      return unknownFields(signal);
  }
}

function unknownFields(signal: Signal): SignalField[] {
  const items: SignalField[] = [];
  if (signal.ticket_id) {
    items.push(field("工单", signal.ticket_id, true, false, ticketLink(signal.ticket_id)));
  }
  if (signal.node_id) {
    items.push(field("节点", signal.node_id, true, false, nodeLink(signal.node_id)));
  }
  if (typeof signal.age_s === "number") items.push(field("已等待", formatMinutes(signal.age_s), true));
  if (signal.detail) items.push(field("详情", signal.detail, false, true));
  if (items.length === 0) items.push(field("类型", signal.kind, true));
  return items;
}

function groupSignals(list: Signal[]): SignalGroup[] {
  const buckets = new Map<string, Signal[]>();
  for (const signal of list) {
    const kind = kindOf(signal);
    const found = buckets.get(kind);
    if (found) found.push(signal);
    else buckets.set(kind, [signal]);
  }
  const ordered = [
    ...GROUP_ORDER.filter((kind) => buckets.has(kind)),
    ...[...buckets.keys()].filter((kind) => !KNOWN_KINDS.has(kind)).sort(),
  ];
  return ordered.map((kind) => ({
    kind,
    title: titleOf(kind),
    tone: toneOf(kind),
    items: buckets.get(kind) ?? [],
  }));
}

function errorMessage(err: unknown): string {
  if (err instanceof Error && err.message.trim()) return err.message;
  return "信号加载失败";
}

async function load(): Promise<void> {
  const seq = ++requestSeq;
  const initial = signals.value === null;
  refreshing.value = true;
  if (initial) error.value = "";
  try {
    const result = await fetchSignals();
    if (seq !== requestSeq) return;
    signals.value = Array.isArray(result.signals) ? result.signals : [];
    error.value = "";
    lastRefreshAt.value = Date.now();
  } catch (err: unknown) {
    if (seq !== requestSeq) return;
    error.value = errorMessage(err);
  } finally {
    if (seq === requestSeq) refreshing.value = false;
  }
}

function applySignals(list: Signal[], updatedAt: number): void {
  requestSeq += 1;
  signals.value = list;
  error.value = "";
  lastRefreshAt.value = updatedAt || Date.now();
  refreshing.value = false;
}

watch(
  () => live.snapshot,
  (snap) => {
    if (snap && Array.isArray(snap.signals)) {
      applySignals(snap.signals, live.updatedAt);
    }
  },
);

function refresh(): void {
  void load();
  startPoll();
}

function startPoll(): void {
  stopPoll();
  pollTimer = setInterval(() => {
    if (live.state !== "open") void load();
  }, POLL_MS);
}

function stopPoll(): void {
  if (pollTimer !== undefined) {
    clearInterval(pollTimer);
    pollTimer = undefined;
  }
}

onMounted(() => {
  if (live.snapshot && Array.isArray(live.snapshot.signals)) {
    applySignals(live.snapshot.signals, live.updatedAt);
  } else {
    void load();
  }
  startPoll();
});

onBeforeUnmount(() => {
  requestSeq += 1;
  stopPoll();
});
</script>

<template>
  <section class="page" :aria-busy="refreshing">
    <header class="page-head">
      <div class="page-head__lead">
        <h2 class="page__title">信号</h2>
        <p class="page-sub">派工超时、派工失败、节点离线但有在途工单。</p>
      </div>
      <div class="page-head__actions">
        <p class="count">
          <span class="mono">{{ countText }}</span>
          <span class="muted">· 最近刷新 <span class="mono">{{ refreshText }}</span></span>
        </p>
        <button type="button" class="ghost" aria-label="刷新信号" :aria-busy="refreshing" @click="refresh">
          刷新
        </button>
      </div>
    </header>

    <ErrorBar v-if="error" :message="error" @retry="refresh" />

    <div v-if="showSkeleton" class="pane" aria-busy="true">
      <p class="pad muted">加载中…</p>
    </div>
    <EmptyState
      v-else-if="showEmpty"
      title="暂无信号"
      description="派工超时、派工失败、节点离线但有在途工单会出现在这里。"
    />
    <div v-else-if="groups.length > 0" class="pane">
      <section v-for="group in groups" :key="group.kind" class="group">
        <header class="group__head">
          <span class="group__dot" :class="`tone-${group.tone}`" aria-hidden="true"></span>
          <h3>{{ group.title }}</h3>
          <span class="group__count mono">{{ group.items.length }} 条</span>
        </header>
        <SignalCard
          v-for="(signal, index) in group.items"
          :key="`${group.kind}:${signal.id}:${index}`"
          :id="signal.id"
          :tone="group.tone"
          :fields="fieldsOf(signal)"
        />
      </section>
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
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px 16px;
  margin-bottom: 12px;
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
  align-items: center;
  gap: 14px;
  flex: 0 0 auto;
}

.count {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 6px;
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}

.count .mono {
  font-size: 12px;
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

.ghost[aria-busy="true"] {
  opacity: 0.55;
}

.pane {
  min-width: 0;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  overflow: hidden;
}

.pad {
  padding: 16px 14px;
  margin: 0;
  font-size: 13px;
}

.page :deep(.empty) {
  padding: 30px 18px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  text-align: center;
}

.group + .group {
  border-top: 1px solid var(--line-strong);
}

.group__head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 14px;
  background: var(--bg-sunken);
}

.group__head h3 {
  margin: 0;
  color: var(--text);
  font-size: 12px;
  font-weight: 600;
}

.group__dot {
  width: 7px;
  height: 7px;
  flex: 0 0 auto;
  border-radius: 50%;
  background: var(--muted);
}

.group__dot.tone-bad {
  background: var(--bad);
}

.group__dot.tone-warn {
  background: var(--warn);
}

.group__count {
  margin-left: auto;
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 400;
}
</style>
