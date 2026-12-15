<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { NCard, NSkeleton, useMessage } from "naive-ui";
import {
  fetchInbox,
  fetchSignals,
  fetchSummary,
  fetchTickets,
  fetchTopology,
  fetchTriggers,
  request,
  type Dispatch,
  type Inbox,
  type NodeRecord,
  type Signal,
  type Summary,
  type Ticket,
  type Topology,
  type TriggerRecord,
} from "../api";
import CountUp from "../components/CountUp.vue";
import ErrorBar from "../components/ErrorBar.vue";
import InboxCard from "../components/InboxCard.vue";
import FlowRibbon, { type FlowStage } from "../components/FlowRibbon.vue";
import FormationMap from "../components/FormationMap.vue";
import RepoTargetPicker from "../components/RepoTargetPicker.vue";
import StatusTag from "../components/StatusTag.vue";
import {
  NODE_STALE_S,
  dispatchStatusLabel,
  signalLabel,
  sourceLabel,
  ticketStatusLabel,
  triggerStatusLabel,
} from "../labels";
import {
  activeDispatches,
  buildActivity,
  countToday,
  dedupeStuck,
  deliveryBuckets,
  type HomeEvent,
} from "../home";
import { useLiveStore, type Snapshot } from "../live";
import { useConsoleStore } from "../store";

interface DispatchResult {
  ok: boolean;
  reason?: string;
  repo_targets?: string[];
}

interface NodeHealthRow {
  node: NodeRecord;
  busy: number;
  active: number;
  age: number;
  stale: boolean;
}

const DISPATCH_ERRORS: Record<string, string> = {
  no_node: "没有在线机器能接这个仓库",
  repo_target_required: "请选择仓库",
  node_not_connected: "机器刚才掉线了，稍后再试",
  already_dispatched: "这张单已经在做了",
  ticket_not_found: "工单不存在",
};

const FAILURE_REASON: Record<string, string> = {
  node_offline: "机器离线，没能接下这次派工",
  dispatch_timeout: "机器没有回应，派工超时",
  node_not_connected: "机器当时不在线",
  worker_failed: "执行失败",
  verification_failed: "检查没通过",
};

const INBOX_GROUPS = [
  { key: "review", label: "评审", empty: "没有等待评审的交付。" },
  { key: "decision", label: "决定", empty: "没有等你拍板的选择。" },
  { key: "blocked", label: "阻塞", empty: "没有卡住的调度。" },
  { key: "disclosure", label: "披露", empty: "没有失败的对外回复。" },
] as const;

const router = useRouter();
const message = useMessage();
const live = useLiveStore();
const store = useConsoleStore();

const summary = ref<Summary | null>(null);
const topology = ref<Topology | null>(null);
const signals = ref<Signal[]>([]);
const tickets = ref<Ticket[]>([]);
const triggers = ref<TriggerRecord[]>([]);
const loading = ref(true);
const refreshing = ref(false);
const error = ref<string | null>(null);
const now = ref(Date.now() / 1000);
const dispatching = ref<string | null>(null);
const dispatchErrors = ref<Record<string, string>>({});
const picker = ref<{ id: string; code: string; targets: string[] } | null>(null);
const fetchedInbox = ref<Inbox | null>(null);
const pinnedInbox = ref<Inbox | null>(null);
const inboxError = ref<string | null>(null);

let alive = true;
let loadSeq = 0;
let inboxSeq = 0;
let pinnedAt = 0;
let timer: number | undefined;
let clock: number | undefined;

const canOperate = computed(() => store.can("ticket.operate"));
const canReview = computed(() => store.can("ticket.review"));
const canFile = computed(() => store.can("ticket.file"));
const canManageNodes = computed(() => store.can("node.manage"));
const canManageConnectors = computed(() => store.can("connector.manage"));

const byStatus = computed<Record<string, number>>(
  () => summary.value?.tickets.by_status ?? {},
);
const reviewingTickets = computed(() =>
  tickets.value
    .filter((ticket) => ticket.status === "review")
    .sort((a, b) => a.updated_at - b.updated_at),
);
const revisingTickets = computed(() =>
  tickets.value
    .filter((ticket) => ticket.status === "revising")
    .sort((a, b) => a.updated_at - b.updated_at),
);
const reviewTickets = computed(() =>
  [...reviewingTickets.value, ...revisingTickets.value].sort(
    (a, b) => a.updated_at - b.updated_at,
  ),
);
const stagedTickets = computed(() =>
  tickets.value
    .filter((ticket) => ticket.status === "staged")
    .sort((a, b) => a.updated_at - b.updated_at),
);
const stuck = computed(() => {
  const rank: Record<string, number> = {
    node_offline_with_work: 0,
    dispatch_timeout: 1,
    dispatch_failed: 2,
  };
  return dedupeStuck(signals.value).sort(
    (a, b) => (rank[a.kind] ?? 9) - (rank[b.kind] ?? 9) || (b.age_s ?? 0) - (a.age_s ?? 0),
  );
});
const activeDispatchList = computed(() =>
  activeDispatches(topology.value?.dispatches ?? []),
);
const activeCount = computed(() => activeDispatchList.value.length);
const reviewCount = computed(() =>
  Math.max(byStatus.value.review ?? 0, reviewingTickets.value.length),
);
const revisingCount = computed(() =>
  Math.max(byStatus.value.revising ?? 0, revisingTickets.value.length),
);
const pendingReviewCount = computed(() => reviewCount.value + revisingCount.value);
const stagedCount = computed(() =>
  Math.max(byStatus.value.staged ?? 0, stagedTickets.value.length),
);
const doneCount = computed(() => byStatus.value.done ?? 0);
const onlineNodes = computed(
  () => topology.value?.nodes.filter((node) => node.status === "online").length ?? 0,
);
const offlineNodes = computed(
  () => topology.value?.nodes.filter((node) => node.status !== "online").length ?? 0,
);
const nodesTotal = computed(() => topology.value?.nodes.length ?? 0);
const busyWorkers = computed(
  () =>
    topology.value?.workers.filter((worker) => worker.state === "busy").length ?? 0,
);
const repoTargets = computed(() => {
  const found = new Set<string>();
  for (const node of topology.value?.nodes ?? []) {
    if (node.status !== "online") continue;
    for (const target of node.repo_targets ?? []) found.add(target);
  }
  return [...found].sort();
});
const today = computed(() => countToday(tickets.value, triggers.value, now.value));
const activity = computed(() =>
  buildActivity(tickets.value, triggers.value, topology.value, 7),
);
const buckets = computed(() =>
  deliveryBuckets(topology.value?.dispatches ?? [], now.value, 12, 1),
);
const bucketMax = computed(() =>
  Math.max(1, ...buckets.value.map((bucket) => bucket.count)),
);
const delivery12h = computed(() =>
  buckets.value.reduce((total, bucket) => total + bucket.count, 0),
);
const maxReviewAge = computed(() =>
  reviewTickets.value.length
    ? Math.max(0, now.value - reviewTickets.value[0].updated_at)
    : 0,
);
const oldestStaged = computed(() =>
  stagedTickets.value.length
    ? Math.max(0, now.value - stagedTickets.value[0].updated_at)
    : 0,
);
const ticketById = computed(
  () => new Map(tickets.value.map((ticket) => [ticket.id, ticket])),
);
const latestByTicket = computed(() => {
  const map = new Map<string, Dispatch>();
  for (const dispatch of topology.value?.dispatches ?? []) {
    if (!map.has(dispatch.ticket_id)) map.set(dispatch.ticket_id, dispatch);
  }
  return map;
});
const showOnboarding = computed(
  () => !loading.value && !error.value && tickets.value.length === 0,
);

// The open stream's inbox wins. A fetch stays visible only until a newer snapshot,
// and it is what we show while the stream is down.
const inbox = computed(() => {
  const liveInbox = live.snapshot?.inbox ?? null;
  if (live.state !== "open") return fetchedInbox.value ?? liveInbox;
  if (pinnedInbox.value && live.updatedAt <= pinnedAt) return pinnedInbox.value;
  return liveInbox ?? fetchedInbox.value;
});

const inboxGroups = computed(() => {
  const data = inbox.value;
  if (!data) return [];
  return INBOX_GROUPS.map((meta) => {
    const group = data[meta.key];
    const raw = Array.isArray(group?.cards) ? group.cards : [];
    const cards: Record<string, unknown>[] = [];
    for (const item of raw) {
      if (item && typeof item === "object") cards.push(asRecord(item));
    }
    return {
      key: meta.key,
      label: meta.label,
      empty: meta.empty,
      count: typeof group?.count === "number" ? group.count : cards.length,
      cards,
    };
  });
});

const bannerMessage = computed(() =>
  [error.value, inboxError.value].filter((item): item is string => !!item).join("；"),
);

const situation = computed(() => {
  const parts: string[] = [];
  if (reviewCount.value) {
    const who = canReview.value ? "等你验收" : "待验收";
    const wait = maxReviewAge.value ? `（最久 ${formatAge(maxReviewAge.value)}）` : "";
    parts.push(`${reviewCount.value} 件${who}${wait}`);
  }
  if (revisingCount.value) parts.push(`${revisingCount.value} 件正在修改`);
  if (stagedCount.value) parts.push(`${stagedCount.value} 张待派`);
  if (stuck.value.length) parts.push(`${stuck.value.length} 处卡住`);
  if (!parts.length) {
    if (!nodesTotal.value) return "此刻阵况：还没有机器接入；先接入一台，派工才能开始。";
    if (activeCount.value) {
      return `此刻阵况：没有要你动手的事；${activeCount.value} 个派工在阵中运行。`;
    }
    return "此刻阵况：现在没有要你动手的事，阵中安静。";
  }
  return `此刻阵况：${parts.join(" · ")}`;
});

const reviewAging = computed(() => agingBuckets(reviewTickets.value));
const stagedAging = computed(() => agingBuckets(stagedTickets.value));
const stuckBreakdown = computed(() => {
  let timeout = 0;
  let failed = 0;
  let offline = 0;
  for (const item of stuck.value) {
    if (item.kind === "dispatch_timeout") timeout += 1;
    else if (item.kind === "dispatch_failed") failed += 1;
    else if (item.kind === "node_offline_with_work") offline += 1;
  }
  return { timeout, failed, offline };
});

const nodeRows = computed<NodeHealthRow[]>(() => {
  const activeByNode = new Map<string, number>();
  for (const dispatch of activeDispatchList.value) {
    activeByNode.set(
      dispatch.node_id,
      (activeByNode.get(dispatch.node_id) ?? 0) + 1,
    );
  }
  const busyByNode = new Map<string, number>();
  for (const worker of topology.value?.workers ?? []) {
    if (worker.state !== "busy") continue;
    busyByNode.set(
      worker.node_id,
      (busyByNode.get(worker.node_id) ?? 0) + 1,
    );
  }
  return [...(topology.value?.nodes ?? [])]
    .sort((a, b) => {
      const priority = (node: NodeRecord) => {
        if (node.status !== "online") return 0;
        if (activeByNode.get(node.id)) return 1;
        return 2;
      };
      return (
        priority(a) - priority(b) ||
        (a.name || a.id).localeCompare(b.name || b.id)
      );
    })
    .slice(0, 6)
    .map((node) => {
      const age = Math.max(0, now.value - node.last_seen);
      return {
        node,
        busy: busyByNode.get(node.id) ?? 0,
        active: activeByNode.get(node.id) ?? 0,
        age,
        stale: node.status === "online" && age > NODE_STALE_S,
      };
    });
});

const ledger = computed(() => {
  const done = doneCount.value;
  const rejected = byStatus.value.rejected ?? 0;
  const total = done + rejected;
  const rate = total ? Math.round((done / total) * 100) : 0;
  const since = now.value - 24 * 3600;
  const decisions = tickets.value
    .filter(
      (ticket) =>
        (ticket.status === "done" || ticket.status === "rejected") &&
        ticket.updated_at >= since,
    )
    .sort((a, b) => b.updated_at - a.updated_at);
  const latest = tickets.value
    .filter((ticket) => ticket.status === "done" || ticket.status === "rejected")
    .sort((a, b) => b.updated_at - a.updated_at)
    .slice(0, 2);
  const checks = summary.value?.verifications.by_state ?? {};
  return {
    done,
    rejected,
    total,
    rate,
    recent24: decisions.length,
    latest,
    passed: checks.passed ?? 0,
    failed: (checks.failed ?? 0) + (checks.error ?? 0),
  };
});

const flowStages = computed<FlowStage[]>(() => {
  const triggerStates = summary.value?.triggers.by_state ?? {};
  return [
    {
      key: "feedback",
      label: "反馈",
      value: summary.value?.triggers.total ?? triggers.value.length,
      sub: `忽略 ${triggerStates.ignored ?? 0} · 记录 ${triggerStates.recorded ?? 0}`,
      tone: "cyan",
      to: "/events",
    },
    {
      key: "ticket",
      label: "建单",
      value: summary.value?.tickets.total ?? tickets.value.length,
      sub: `待派 ${stagedCount.value}`,
      tone: "violet",
      to: "/tickets",
    },
    {
      key: "dispatch",
      label: "派工",
      value: activeCount.value,
      sub: `${onlineNodes.value}/${nodesTotal.value} 节点在线`,
      tone: "amber",
      to: "/fleet",
    },
    {
      key: "review",
      label: "待验收",
      value: reviewCount.value,
      sub: revisingCount.value
        ? `${revisingCount.value} 张修改中`
        : maxReviewAge.value
          ? `最久等了 ${formatAge(maxReviewAge.value)}`
          : "人审是硬闸",
      tone: "amber",
      to: "/tickets",
    },
    {
      key: "done",
      label: "已验收",
      value: doneCount.value,
      sub: `今日 ${today.value.accepted} 张`,
      tone: "ok",
      to: "/tickets",
    },
  ];
});

function agingBuckets(list: Ticket[]): number[] {
  const counts = [0, 0, 0];
  for (const ticket of list) {
    const age = Math.max(0, now.value - ticket.updated_at);
    counts[age < 3600 ? 0 : age < 4 * 3600 ? 1 : 2] += 1;
  }
  return counts;
}

function agingWidth(count: number, buckets: number[]): string {
  const total = buckets.reduce((sum, value) => sum + value, 0);
  return total ? `${Math.round((count / total) * 100)}%` : "0%";
}

function agingTitle(buckets: number[]): string {
  return `不到 1 小时 ${buckets[0]} · 1–4 小时 ${buckets[1]} · 4 小时以上 ${buckets[2]}`;
}

function formatAge(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 60) return "不到 1 分钟";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时`;
  return `${Math.floor(seconds / 86400)} 天`;
}

function ago(ts: number): string {
  const seconds = Math.max(0, now.value - ts);
  if (seconds < 60) return "刚刚";
  return `${formatAge(seconds)}前`;
}

function waitText(ticket: Ticket): string {
  return formatAge(Math.max(0, now.value - ticket.updated_at));
}

function ageClass(ticket: Ticket): string {
  const age = Math.max(0, now.value - ticket.updated_at);
  if (age >= 4 * 3600) return "row--hot";
  if (age >= 3600) return "row--warm";
  return "row--fresh";
}

function reviewMeta(ticket: Ticket): string {
  const parts: string[] = [];
  if (ticket.status === "revising") parts.push("修改中");
  parts.push(sourceLabel(ticket.source));
  const dispatch = latestByTicket.value.get(ticket.id);
  if (dispatch) {
    parts.push(nodeName(dispatch.node_id));
    parts.push(dispatch.pushed ? "已推送" : "未推送");
  }
  parts.push(
    ticket.status === "revising" ? `已等 ${waitText(ticket)}` : `等验收 ${waitText(ticket)}`,
  );
  return parts.join(" · ");
}

function nodeName(id?: string): string {
  if (!id) return "等待接手";
  const node = topology.value?.nodes.find((item) => item.id === id);
  return node?.name || id.slice(0, 8);
}

function nodeMeta(row: NodeHealthRow): string {
  const parts = [row.node.repo_targets[0] || "未登记仓库"];
  if (row.active) parts.push(`在途 ${row.active}`);
  parts.push(row.stale ? "心跳过期" : `${formatAge(row.age)}前`);
  return parts.join(" · ");
}

function nodePips(row: NodeHealthRow): number {
  return Math.min(row.node.max_workers || 1, 6);
}

function barHeight(count: number): string {
  return `${Math.max(3, Math.round((count / bucketMax.value) * 100))}%`;
}

function eventLabel(event: HomeEvent): string {
  if (event.kind === "feedback") return triggerStatusLabel(event.state);
  if (event.kind === "dispatch") return dispatchStatusLabel(event.state);
  return ticketStatusLabel(event.state);
}

function eventTone(event: HomeEvent): string {
  if (event.kind === "feedback") return event.state === "ignored" ? "muted" : "cyan";
  if (event.kind === "dispatch") {
    if (event.state === "failed") return "bad";
    if (event.state === "done") return "ok";
    return "cyan";
  }
  return event.state === "done" ? "ok" : "bad";
}

function eventMeta(event: HomeEvent): string {
  const parts: string[] = [];
  if (event.ticketCode) parts.push(event.ticketCode);
  if (event.kind === "dispatch") {
    parts.push(nodeName(event.nodeId));
    if (event.repoTarget) parts.push(event.repoTarget);
  } else if (event.source) {
    parts.push(sourceLabel(event.source));
  }
  return parts.join(" · ");
}

function signalReason(item: Signal): string {
  if (item.kind === "dispatch_timeout") {
    return `等了 ${formatAge(item.age_s ?? 0)}，机器没有回应`;
  }
  if (item.kind === "node_offline_with_work") {
    return `${nodeName(item.node_id)} 离线，工单还在途`;
  }
  if (item.kind === "dispatch_failed") {
    return FAILURE_REASON[item.detail ?? ""] ?? "派工失败，打开工单看原因";
  }
  return "打开工单看原因";
}

function signalTicket(item: Signal): Ticket | undefined {
  return item.ticket_id ? ticketById.value.get(item.ticket_id) : undefined;
}

function codeOf(id?: string): string {
  if (!id) return "—";
  return ticketById.value.get(id)?.code ?? id.slice(0, 8);
}

function errorText(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  return "请求失败";
}

function asRecord(card: object): Record<string, unknown> {
  const record: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(card)) record[key] = value;
  return record;
}

function inboxCardKey(group: string, card: Record<string, unknown>, index: number): string {
  const id = typeof card.id === "string" ? card.id : "";
  const ticket = typeof card.ticket_id === "string" ? card.ticket_id : "";
  const kind = typeof card.kind === "string" ? card.kind : "";
  const at = typeof card.at === "number" ? String(card.at) : "";
  return `${group}:${id || `${ticket}:${kind}:${at}`}:${index}`;
}

async function loadInbox(): Promise<string | null> {
  const token = ++inboxSeq;
  const startedAt = live.updatedAt;
  try {
    const next = await fetchInbox();
    if (!alive || token !== inboxSeq) return null;
    fetchedInbox.value = next;
    pinnedInbox.value = next;
    pinnedAt = startedAt;
    inboxError.value = null;
    return null;
  } catch (err) {
    if (!alive || token !== inboxSeq) return null;
    const message = errorText(err);
    if (!live.snapshot?.inbox) inboxError.value = message;
    return message;
  }
}

function openTicket(id?: string) {
  if (!id) return;
  void router.push(`/tickets/${encodeURIComponent(id)}`);
}

function openNode(id: string) {
  void router.push(`/nodes/${encodeURIComponent(id)}`);
}

function openEvent(event: HomeEvent) {
  openTicket(event.ticketId);
}

function openSignal(item: Signal) {
  if (item.ticket_id) openTicket(item.ticket_id);
  else void router.push("/signals");
}

function openTickets(status?: string) {
  void router.push({ path: "/tickets", query: status ? { status } : {} });
}

function scrollTo(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function load(fromUser = false) {
  const token = ++loadSeq;
  if (fromUser) refreshing.value = true;
  if (!summary.value && !topology.value) loading.value = true;
  const inboxTask = loadInbox();
  const results = await Promise.allSettled([
    fetchSummary(),
    fetchTopology(),
    fetchSignals(),
    fetchTickets({ limit: 100 }),
    fetchTriggers({ limit: 20 }),
  ]);
  await inboxTask;
  if (!alive || token !== loadSeq) return;
  const [sum, topo, signalList, ticketList, triggerList] = results;
  if (sum.status === "fulfilled") summary.value = sum.value;
  if (topo.status === "fulfilled") topology.value = topo.value;
  if (signalList.status === "fulfilled") signals.value = signalList.value.signals;
  if (ticketList.status === "fulfilled") tickets.value = ticketList.value.tickets;
  if (triggerList.status === "fulfilled") triggers.value = triggerList.value.triggers;
  const failed = results.filter(
    (item): item is PromiseRejectedResult => item.status === "rejected",
  );
  error.value = failed.length
    ? failed.map((item) => errorText(item.reason)).join("；")
    : null;
  loading.value = false;
  refreshing.value = false;
}

function applySnapshot(snapshot: Snapshot) {
  loadSeq += 1;
  summary.value = snapshot.summary;
  topology.value = snapshot.topology;
  signals.value = snapshot.signals;
  tickets.value = snapshot.tickets;
  triggers.value = snapshot.triggers;
  loading.value = false;
  refreshing.value = false;
  error.value = null;
  if (snapshot.inbox) inboxError.value = null;
}

async function sendDispatch(ticket: Ticket, target: string) {
  if (dispatching.value) return;
  dispatching.value = ticket.id;
  const nextErrors = { ...dispatchErrors.value };
  delete nextErrors[ticket.id];
  dispatchErrors.value = nextErrors;
  try {
    const result = await request<DispatchResult>(
      `/internal/tickets/${encodeURIComponent(ticket.id)}/dispatch?repo_target=${encodeURIComponent(target)}`,
      { method: "POST" },
    );
    if (result.ok) {
      message.success(`已派给 ${target}，正在做`);
      await load(true);
      return;
    }
    if (result.reason === "repo_target_required" && result.repo_targets?.length) {
      picker.value = { id: ticket.id, code: ticket.code, targets: result.repo_targets };
      return;
    }
    throw new Error(DISPATCH_ERRORS[result.reason ?? ""] ?? result.reason ?? "派工失败");
  } catch (err) {
    dispatchErrors.value = {
      ...dispatchErrors.value,
      [ticket.id]: errorText(err),
    };
  } finally {
    if (dispatching.value === ticket.id) dispatching.value = null;
  }
}

function dispatch(ticket: Ticket) {
  if (!canOperate.value || dispatching.value) return;
  const targets = repoTargets.value;
  if (!targets.length) {
    dispatchErrors.value = {
      ...dispatchErrors.value,
      [ticket.id]: "还没有在线机器，先接入一台机器再派工。",
    };
    return;
  }
  if (targets.length === 1) {
    void sendDispatch(ticket, targets[0]);
    return;
  }
  picker.value = { id: ticket.id, code: ticket.code, targets };
}

function dispatchLabel(): string {
  if (repoTargets.value.length === 1) return `派给 ${repoTargets.value[0]}`;
  if (repoTargets.value.length > 1) return "选择仓库";
  return "先接入机器";
}

function pickTarget(target: string | null) {
  const current = picker.value;
  picker.value = null;
  if (!current || !target) return;
  const ticket = ticketById.value.get(current.id);
  if (ticket) void sendDispatch(ticket, target);
}

watch(
  () => live.snapshot,
  (snapshot) => {
    if (snapshot) applySnapshot(snapshot);
  },
);

watch(
  () => live.state,
  (state, prev) => {
    if (state !== "open" || prev === "open") return;
    void loadInbox();
  },
);

onMounted(() => {
  if (live.snapshot) {
    applySnapshot(live.snapshot);
    if (!live.snapshot.inbox) void loadInbox();
  } else {
    void load();
  }
  timer = window.setInterval(() => {
    if (live.state !== "open") void load();
  }, 15000);
  clock = window.setInterval(() => {
    now.value = Date.now() / 1000;
  }, 30000);
});

onUnmounted(() => {
  alive = false;
  if (timer !== undefined) window.clearInterval(timer);
  if (clock !== undefined) window.clearInterval(clock);
});
</script>

<template>
  <section class="home">
    <header class="home__head">
      <div class="home__intro">
        <h2>今日</h2>
        <p class="home__situation">{{ situation }}</p>
      </div>
    </header>

    <error-bar v-if="bannerMessage" :message="bannerMessage" @retry="load(true)" />

    <section class="inbox-board" aria-labelledby="inbox-title">
      <header class="inbox-board__head">
        <h3 id="inbox-title">待我处理</h3>
        <p class="muted">需要人处理的评审、决定、阻塞和披露。</p>
      </header>
      <div v-if="!inbox" class="inbox-board__pending" :aria-busy="!inboxError">
        <n-skeleton v-if="!inboxError" text :repeat="4" :animated="false" />
        <p v-else class="inbox-board__empty">待办还没有读到。</p>
      </div>
      <div v-else class="inbox-board__groups">
        <n-card
          v-for="group in inboxGroups"
          :key="group.key"
          size="small"
          :class="['inbox-group', `inbox-group--${group.key}`]"
          :content-style="{ padding: '0' }"
        >
          <template #header>
            <span class="inbox-group__label">
              {{ group.label }} · <span class="mono">{{ group.count }}</span>
            </span>
          </template>
          <div v-if="group.cards.length">
            <inbox-card
              v-for="(card, index) in group.cards"
              :key="inboxCardKey(group.key, card, index)"
              :group="group.key"
              :card="card"
            />
          </div>
          <p v-else class="inbox-board__empty">{{ group.empty }}</p>
        </n-card>
      </div>
    </section>

    <div v-if="loading && !summary && !topology" class="home__loading" aria-busy="true">
      <n-skeleton text :repeat="8" :animated="false" />
    </div>

    <div v-else class="home__grid">
      <div class="home__main">
        <section class="hero" aria-label="阵势与要你动手的事">
          <formation-map
            class="hero__map"
            :nodes="topology?.nodes ?? []"
            :workers="topology?.workers ?? []"
            :tickets="tickets"
            :dispatches="topology?.dispatches ?? []"
            :signals="signals"
            :now="now"
            @node="openNode"
            @ticket="openTicket"
            @signals="router.push('/signals')"
          />

          <div class="hero__side">
            <div class="tiles">
              <button type="button" class="tile tile--review" @click="scrollTo('lane-review')">
                <span class="tile__label">待你验收</span>
                <b class="tile__value"><count-up :value="reviewCount" /></b>
                <span class="tile__hint">
                  {{
                    reviewCount
                      ? `最久等了 ${formatAge(maxReviewAge)}`
                      : revisingCount
                        ? `${revisingCount} 张正在修改`
                        : "看证据再决定"
                  }}
                </span>
              </button>
              <button type="button" class="tile tile--staged" @click="scrollTo('lane-dispatch')">
                <span class="tile__label">待派</span>
                <b class="tile__value"><count-up :value="stagedCount" /></b>
                <span class="tile__hint">
                  {{ stagedCount ? `最久等了 ${formatAge(oldestStaged)}` : "等一个仓库" }}
                </span>
              </button>
              <button type="button" class="tile tile--stuck" @click="scrollTo('lane-stuck')">
                <span class="tile__label">卡住</span>
                <b class="tile__value"><count-up :value="stuck.length" /></b>
                <span class="tile__hint">机器或派工需要处理</span>
              </button>
              <button type="button" class="tile tile--running" @click="router.push('/fleet')">
                <span class="tile__label">正在做</span>
                <b class="tile__value"><count-up :value="activeCount" /></b>
                <span class="tile__hint">{{ onlineNodes }}/{{ nodesTotal }} 节点在线</span>
              </button>
            </div>

            <div class="today-line">
              <span>今日已验收 <b>{{ today.accepted }}</b></span>
              <span>驳回 <b>{{ today.rejected }}</b></span>
              <span>在途 <b>{{ activeCount }}</b></span>
            </div>

            <div class="spark">
              <div class="spark__bars" aria-hidden="true">
                <i
                  v-for="bucket in buckets"
                  :key="bucket.start"
                  :class="{ 'is-active': bucket.count > 0 }"
                  :style="{ height: barHeight(bucket.count) }"
                  :title="`${bucket.count} 次交付`"
                />
              </div>
              <span class="spark__label">
                过去 12 小时交付 <b>{{ delivery12h }}</b>
              </span>
            </div>
          </div>
        </section>

        <flow-ribbon :stages="flowStages" :active="activeCount" />

        <section v-if="showOnboarding" class="setup">
          <div class="setup__intro">
            <h3>先把第一环接上</h3>
            <p class="muted">来源进来，变成工单，派给机器，最后由人验收。缺哪一步就从哪一步开始。</p>
          </div>
          <div class="setup__steps">
            <button
              v-if="canManageConnectors"
              type="button"
              class="setup__step"
              @click="router.push('/connectors')"
            >
              <b class="mono">01</b>
              <span>接入来源</span>
              <small>Webhook、聊天或巡检</small>
            </button>
            <button
              v-if="canManageNodes"
              type="button"
              class="setup__step"
              @click="router.push('/nodes')"
            >
              <b class="mono">02</b>
              <span>接入机器</span>
              <small>给仓库挂一个 Worker</small>
            </button>
            <button
              v-if="canFile"
              type="button"
              class="setup__step"
              @click="router.push('/tickets')"
            >
              <b class="mono">03</b>
              <span>建一张工单</span>
              <small>也可以先手动开单</small>
            </button>
          </div>
        </section>

        <div class="lanes">
          <section id="lane-review" class="lane lane--review" aria-labelledby="lane-review-title">
            <header class="lane__head">
              <div>
                <h3 id="lane-review-title">{{ canReview ? "待你验收" : "待验收" }}</h3>
                <p>
                  {{ canReview ? "看证据，再做决定" : "等管理员验收" }}
                  <template v-if="maxReviewAge"> · 最久 {{ formatAge(maxReviewAge) }}</template>
                </p>
              </div>
              <span class="lane__count mono">{{ pendingReviewCount }}</span>
              <div class="aging" :title="agingTitle(reviewAging)" aria-hidden="true">
                <i
                  v-for="(count, index) in reviewAging"
                  :key="index"
                  :class="`aging--${index}`"
                  :style="{ width: agingWidth(count, reviewAging) }"
                />
              </div>
            </header>
            <div v-if="reviewTickets.length" class="rows">
              <article
                v-for="ticket in reviewTickets.slice(0, 4)"
                :key="ticket.id"
                class="row"
                :class="ageClass(ticket)"
              >
                <button type="button" class="row__main" @click="openTicket(ticket.id)">
                  <span class="row__code mono">{{ ticket.code }}</span>
                  <span class="row__title">{{ ticket.title }}</span>
                  <span class="row__meta">{{ reviewMeta(ticket) }}</span>
                </button>
                <button type="button" class="row__action" @click="openTicket(ticket.id)">
                  {{ ticket.status === "revising" ? "看进度" : "看证据" }}
                </button>
              </article>
            </div>
            <p v-else class="lane__empty">
              没有等你决定的交付。做完的修改会停在这里，系统不会自己合入。
            </p>
            <button
              v-if="pendingReviewCount > 4"
              type="button"
              class="lane__more"
              @click="openTickets()"
            >
              还有 {{ pendingReviewCount - 4 }} 张 · 全部 →
            </button>
          </section>

          <section id="lane-dispatch" class="lane lane--dispatch" aria-labelledby="lane-dispatch-title">
            <header class="lane__head">
              <div>
                <h3 id="lane-dispatch-title">待派</h3>
                <p>
                  {{ canOperate ? "挑一张，派给能接的仓库" : "等管理员派给仓库" }}
                  <template v-if="stagedCount"> · 最久 {{ formatAge(oldestStaged) }}</template>
                </p>
              </div>
              <span class="lane__count mono">{{ stagedCount }}</span>
              <div class="aging" :title="agingTitle(stagedAging)" aria-hidden="true">
                <i
                  v-for="(count, index) in stagedAging"
                  :key="index"
                  :class="`aging--${index}`"
                  :style="{ width: agingWidth(count, stagedAging) }"
                />
              </div>
            </header>
            <div v-if="stagedTickets.length" class="rows">
              <article
                v-for="ticket in stagedTickets.slice(0, 4)"
                :key="ticket.id"
                class="row"
                :class="ageClass(ticket)"
              >
                <button type="button" class="row__main" @click="openTicket(ticket.id)">
                  <span class="row__code mono">{{ ticket.code }}</span>
                  <span class="row__title">{{ ticket.title }}</span>
                  <span class="row__meta">
                    {{ sourceLabel(ticket.source) }} · 等了 {{ waitText(ticket) }}
                  </span>
                </button>
                <template v-if="canOperate">
                  <button
                    v-if="repoTargets.length"
                    type="button"
                    class="row__action row__action--accent"
                    :disabled="dispatching === ticket.id"
                    @click="dispatch(ticket)"
                  >
                    {{ dispatching === ticket.id ? "派工中" : dispatchLabel() }}
                  </button>
                  <button
                    v-else
                    type="button"
                    class="row__action"
                    @click="router.push('/nodes')"
                  >
                    先接入机器
                  </button>
                </template>
                <span v-else class="row__note">等管理员派工</span>
                <p v-if="dispatchErrors[ticket.id]" class="row__error" role="alert">
                  {{ dispatchErrors[ticket.id] }}
                </p>
              </article>
            </div>
            <p v-else class="lane__empty">没有排队等派的工单。</p>
            <p v-if="!repoTargets.length && stagedTickets.length" class="lane__hint">
              <template v-if="canOperate">
                有 {{ stagedCount }} 张等派，但还没有在线机器。
                <button type="button" class="link" @click="router.push('/nodes')">去接入机器</button>
              </template>
              <template v-else>还没有在线机器，等管理员接入后才能派工。</template>
            </p>
            <button
              v-if="stagedCount > 4"
              type="button"
              class="lane__more"
              @click="openTickets('staged')"
            >
              还有 {{ stagedCount - 4 }} 张 · 全部 →
            </button>
          </section>

          <section id="lane-stuck" class="lane lane--stuck" aria-labelledby="lane-stuck-title">
            <header class="lane__head">
              <div>
                <h3 id="lane-stuck-title">卡住</h3>
                <p>
                  {{
                    stuck.length
                      ? `超时 ${stuckBreakdown.timeout} · 失败 ${stuckBreakdown.failed} · 离线 ${stuckBreakdown.offline}`
                      : "没有超时、失败或离线"
                  }}
                </p>
              </div>
              <span class="lane__count mono">{{ stuck.length }}</span>
            </header>
            <div v-if="stuck.length" class="rows">
              <article
                v-for="item in stuck.slice(0, 4)"
                :key="`${item.kind}-${item.id}`"
                class="row row--hot"
              >
                <button type="button" class="row__main" @click="openSignal(item)">
                  <span class="row__kicker">{{ signalLabel(item.kind) }}</span>
                  <span class="row__title">
                    {{ signalTicket(item)?.code ?? codeOf(item.ticket_id) }}
                    <template v-if="signalTicket(item)"> · {{ signalTicket(item)?.title }}</template>
                  </span>
                  <span class="row__meta">{{ signalReason(item) }}</span>
                </button>
                <button type="button" class="row__action row__action--danger" @click="openSignal(item)">
                  {{ item.ticket_id ? "打开工单" : "查看诊断" }}
                </button>
              </article>
            </div>
            <p v-else class="lane__empty">没有超时、失败或离线的派工。</p>
            <button
              v-if="stuck.length > 4"
              type="button"
              class="lane__more"
              @click="router.push('/signals')"
            >
              还有 {{ stuck.length - 4 }} 条 ·
              查看诊断 →
            </button>
          </section>
        </div>
      </div>

      <aside class="home__rail">
        <section class="panel panel--feed" aria-labelledby="feed-title">
          <header class="panel__head">
            <div>
              <h3 id="feed-title">阵中动态</h3>
              <p>反馈、派工与验收的最近记录</p>
            </div>
            <router-link to="/events" class="panel__more">事件流 →</router-link>
          </header>
          <ol v-if="activity.length" class="feed">
            <li v-for="event in activity" :key="event.id">
              <button
                type="button"
                class="feed__row"
                :class="{ 'is-static': !event.ticketId }"
                @click="openEvent(event)"
              >
                <span class="feed__verdict" :class="`tone--${eventTone(event)}`">
                  {{ eventLabel(event) }}
                </span>
                <span class="feed__body">
                  <span class="feed__text">{{ event.text }}</span>
                  <span class="feed__meta">{{ eventMeta(event) }}</span>
                </span>
                <span class="feed__time mono">{{ ago(event.at) }}</span>
              </button>
            </li>
          </ol>
          <p v-else class="panel__empty">还没有动静。反馈进来、派工、验收都会出现在这里。</p>
        </section>

        <section class="panel panel--health" aria-labelledby="health-title">
          <header class="panel__head">
            <div>
              <h3 id="health-title">机器与 Worker</h3>
              <p>{{ onlineNodes }} 在线 · {{ offlineNodes }} 离线 · {{ busyWorkers }} 个 Worker 在岗</p>
            </div>
            <router-link to="/nodes" class="panel__more">全部节点 →</router-link>
          </header>
          <div v-if="nodeRows.length" class="node-list">
            <button
              v-for="row in nodeRows"
              :key="row.node.id"
              type="button"
              class="node-row"
              :class="{ 'is-offline': row.node.status !== 'online', 'is-stale': row.stale }"
              @click="openNode(row.node.id)"
            >
              <i class="node-row__dot" aria-hidden="true"></i>
              <span class="node-row__name">{{ row.node.name || row.node.id }}</span>
              <span class="node-row__pips" aria-hidden="true">
                <i
                  v-for="index in nodePips(row)"
                  :key="index"
                  :class="{ on: index <= row.busy }"
                />
              </span>
              <span class="node-row__meta">{{ nodeMeta(row) }}</span>
            </button>
          </div>
          <p v-else class="panel__empty">还没有机器接入。派工之前需要先接入一台。</p>
        </section>

        <section class="panel panel--ledger" aria-labelledby="ledger-title">
          <header class="panel__head">
            <div>
              <h3 id="ledger-title">验收账本</h3>
              <p>{{ ledger.recent24 }} 张在近 24 小时内有了结果</p>
            </div>
            <router-link to="/tickets" class="panel__more">工单 →</router-link>
          </header>
          <div v-if="ledger.total" class="ledger">
            <div class="ledger__rate">
              <b class="mono">{{ ledger.rate }}<small>%</small></b>
              <span>通过率</span>
            </div>
            <div
              class="ledger__bar"
              :title="`通过 ${ledger.done} · 驳回 ${ledger.rejected}`"
              aria-hidden="true"
            >
              <i class="is-done" :style="{ width: `${ledger.rate}%` }" />
              <i class="is-rejected" :style="{ width: `${100 - ledger.rate}%` }" />
            </div>
            <p class="ledger__line">
              通过 {{ ledger.done }} · 驳回 {{ ledger.rejected }}
              <template v-if="ledger.passed || ledger.failed">
                · 检查通过 {{ ledger.passed }} / 失败 {{ ledger.failed }}
              </template>
            </p>
            <div v-if="ledger.latest.length" class="decisions">
              <button
                v-for="ticket in ledger.latest"
                :key="ticket.id"
                type="button"
                class="decision"
                @click="openTicket(ticket.id)"
              >
                <span class="mono">{{ ticket.code }}</span>
                <span class="decision__title">{{ ticket.title }}</span>
                <status-tag :status="ticket.status" :label="ticketStatusLabel(ticket.status)" />
              </button>
            </div>
          </div>
          <p v-else class="panel__empty">
            还没有验收记录。第一张交付会停在这里，等人决定。
          </p>
        </section>
      </aside>
    </div>

    <p class="home__provenance">
      总量取控制面摘要；列表取最近 100 张工单、500 次派工与 20 条反馈。
    </p>

    <repo-target-picker
      :show="picker != null"
      :ticket-code="picker?.code"
      :targets="picker?.targets ?? []"
      @select="pickTarget"
      @close="pickTarget(null)"
    />
  </section>
</template>

<style scoped>
.home {
  width: 100%;
  max-width: 1400px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.home__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
}

.home__intro {
  min-width: 0;
}

.home__head h2 {
  margin: 0;
  color: var(--text);
  font-family: var(--serif);
  font-size: 24px;
  font-weight: 600;
  letter-spacing: 0;
  line-height: 1.3;
}

.home__situation {
  margin: 5px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.home__meta {
  display: flex;
  align-items: center;
  gap: 14px;
}

.live {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--ok);
  font-size: 12px;
}

.live__dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: currentColor;
}

.live--idle {
  color: var(--warn);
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

.home :focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.inbox-board {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.inbox-board__head h3 {
  margin: 0;
  color: var(--text);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0;
}

.inbox-board__head p {
  margin: 4px 0 0;
  font-size: 12px;
}

.inbox-board__groups {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
  align-items: start;
}

.inbox-board__pending,
.home__loading {
  padding: 16px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.inbox-board__empty {
  margin: 0;
  padding: 14px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.inbox-group {
  min-width: 0;
  overflow: hidden;
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
  --n-color: var(--bg-elevated);
  --n-color-modal: var(--bg-elevated);
  --n-border-color: var(--line);
  --n-border-radius: var(--radius);
  --n-title-text-color: var(--text);
  --n-text-color: var(--text);
}

.inbox-group :deep(.n-card-header) {
  padding: 12px 14px;
  border-bottom: 1px solid var(--line);
}

.inbox-group :deep(.n-card-header__main) {
  color: var(--text);
  font-weight: 600;
}

.inbox-group__label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--text);
  font-size: 12.5px;
  font-weight: 600;
  letter-spacing: 0;
}

.inbox-group__label::before {
  content: "";
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--muted);
  flex: 0 0 auto;
}

.inbox-group--review .inbox-group__label::before {
  background: var(--seal);
}

.inbox-group--decision .inbox-group__label::before {
  background: var(--info);
}

.inbox-group--blocked .inbox-group__label::before {
  background: var(--bad);
}

.inbox-group--disclosure .inbox-group__label::before {
  background: var(--violet);
}

.inbox-group__label .mono {
  display: inline-flex;
  align-items: center;
  padding: 0 8px;
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--text);
  font-family: var(--mono);
  font-size: 12px;
  font-weight: 500;
  line-height: 1.7;
}

.inbox-group :deep(.inbox-card + .inbox-card) {
  border-top: 1px solid var(--line);
}

.home__grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 340px;
  gap: 12px;
  align-items: start;
}

.home__main {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.home__rail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.hero {
  position: relative;
  display: grid;
  grid-template-columns: minmax(0, 1.18fr) minmax(300px, 0.82fr);
  gap: 14px;
  min-width: 0;
  min-height: 300px;
  padding: 14px;
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
}

.hero__map {
  min-width: 0;
  height: 100%;
}

.hero__side {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.tiles {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.tile {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  min-width: 0;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--bg-elevated);
  color: var(--text);
  text-align: left;
  cursor: pointer;
  transition: background 0.15s ease, border-color 0.15s ease;
}

.tile:hover,
.tile:focus-visible {
  background: #faf9f5;
  border-color: var(--line-strong);
}

.tile__label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--muted);
  font-size: 12px;
  letter-spacing: 0;
}

.tile__label::before {
  content: "";
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--accent);
  flex: 0 0 auto;
}

.tile--review .tile__label::before {
  background: var(--seal);
}

.tile--staged .tile__label::before {
  background: var(--warn);
}

.tile--stuck .tile__label::before {
  background: var(--bad);
}

.tile--running .tile__label::before {
  background: var(--accent);
}

.tile__value {
  color: var(--text);
  font-family: var(--serif);
  font-size: 30px;
  font-weight: 600;
  line-height: 1.1;
  font-variant-numeric: tabular-nums;
}

.tile__value :deep(.mono) {
  color: inherit;
  font-family: var(--serif);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.tile__hint {
  max-width: 100%;
  overflow: hidden;
  color: var(--muted);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.today-line {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 14px;
  padding: 0 2px;
  color: var(--muted);
  font-size: 12.5px;
}

.today-line b {
  color: var(--text);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.spark {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 12px;
  margin-top: auto;
  padding: 0 2px;
}

.spark__bars {
  display: flex;
  flex: 1 1 auto;
  align-items: flex-end;
  gap: 3px;
  height: 28px;
  min-width: 0;
}

.spark__bars i {
  flex: 1 1 0;
  min-width: 2px;
  min-height: 2px;
  border-radius: 2px;
  background: var(--line);
}

.spark__bars i.is-active {
  background: var(--accent);
}

.spark__label {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}

.spark__label b {
  color: var(--text);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.setup {
  display: grid;
  grid-template-columns: minmax(220px, 0.7fr) minmax(0, 1.3fr);
  gap: 18px;
  padding: 16px 18px;
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
}

.setup h3 {
  margin: 0;
  color: var(--text);
  font-size: 15px;
  font-weight: 600;
}

.setup p {
  margin: 6px 0 0;
  font-size: 12px;
  line-height: 1.7;
}

.setup__steps {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: stretch;
}

.setup__step {
  display: flex;
  flex: 1 1 160px;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--bg-elevated);
  color: var(--text);
  text-align: left;
  cursor: pointer;
}

.setup__step:hover {
  border-color: var(--accent);
  background: #faf9f5;
}

.setup__step b {
  color: var(--accent);
  font-family: var(--mono);
  font-size: 12px;
  font-weight: 600;
}

.setup__step span {
  font-size: 13px;
  font-weight: 600;
}

.setup__step small {
  color: var(--muted);
  font-size: 12px;
}

.lanes {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr) minmax(0, 1fr);
  gap: 12px;
  align-items: stretch;
}

.lane {
  display: flex;
  flex-direction: column;
  min-width: 0;
  overflow: hidden;
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
  scroll-margin-top: 12px;
}

.lane__head {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 6px 12px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--line);
}

.lane__head h3 {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  color: var(--text);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0;
}

.lane__head h3::before {
  content: "";
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--muted);
  flex: 0 0 auto;
}

.lane--review .lane__head h3::before {
  background: var(--seal);
}

.lane--dispatch .lane__head h3::before {
  background: var(--warn);
}

.lane--stuck .lane__head h3::before {
  background: var(--bad);
}

.lane__head p {
  margin: 3px 0 0;
  color: var(--muted);
  font-size: 12px;
}

.lane__count {
  align-self: start;
  color: var(--text);
  font-family: var(--mono);
  font-size: 18px;
  font-weight: 600;
  line-height: 1;
}

.aging {
  grid-column: 1 / -1;
  display: flex;
  height: 4px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--line);
}

.aging i {
  display: block;
  height: 100%;
}

.aging--0 {
  background: color-mix(in srgb, var(--accent) 35%, transparent);
}

.aging--1 {
  background: color-mix(in srgb, var(--accent) 65%, transparent);
}

.aging--2 {
  background: var(--accent);
}

.rows {
  display: flex;
  flex-direction: column;
}

.row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 6px 12px;
  padding: 10px 14px 10px 11px;
  border-bottom: 1px solid var(--line);
  border-left: 3px solid color-mix(in srgb, var(--accent) 28%, transparent);
  background: var(--bg-elevated);
}

.row:last-child {
  border-bottom: 0;
}

.row:hover {
  background: #faf9f5;
}

.row--warm {
  border-left-color: color-mix(in srgb, var(--accent) 62%, transparent);
}

.row--hot {
  border-left-color: var(--accent);
}

.lane--stuck .row {
  border-left-color: var(--bad);
}

.row__main {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  min-width: 0;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
}

.row__code {
  color: var(--muted);
  font: 12px/1.4 var(--mono);
}

.row__kicker {
  color: var(--bad);
  font: 600 12px/1.4 var(--sans);
}

.row__main:hover .row__title,
.row__main:focus-visible .row__title {
  color: var(--accent);
}

.row__title {
  display: -webkit-box;
  overflow: hidden;
  color: var(--text);
  font-size: 13px;
  line-height: 1.5;
  word-break: break-word;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-clamp: 2;
}

.row__meta {
  max-width: 100%;
  overflow: hidden;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.row__action {
  align-self: start;
  padding: 6px 12px;
  border: 1px solid var(--accent);
  border-radius: 8px;
  background: var(--accent);
  color: #fff;
  font: 600 13px/1.4 var(--sans);
  white-space: nowrap;
  cursor: pointer;
  transition: background 0.15s ease;
}

.row__action:hover:not(:disabled) {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
  color: #fff;
}

.row__action--danger {
  padding: 6px 12px;
  border: 1px solid color-mix(in srgb, var(--bad) 35%, var(--line));
  border-radius: 8px;
  background: var(--bg-elevated);
  color: var(--bad);
  font: 600 13px/1.4 var(--sans);
}

.row__action--danger:hover:not(:disabled) {
  background: var(--bad-soft);
  border-color: var(--bad);
  color: var(--bad);
}

.row__action:disabled {
  opacity: 0.45;
  cursor: default;
}

.row__note {
  align-self: start;
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}

.row__error {
  grid-column: 1 / -1;
  margin: 0;
  color: var(--bad);
  font-size: 12px;
  line-height: 1.5;
}

.lane__empty,
.lane__hint {
  margin: 0;
  padding: 14px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.lane__hint {
  padding-top: 0;
}

.lane__more {
  margin: 0;
  padding: 10px 14px;
  border: 0;
  border-top: 1px solid var(--line);
  background: transparent;
  color: var(--accent);
  font: 500 12px/1.4 var(--sans);
  text-align: left;
  cursor: pointer;
}

.lane__more:hover {
  background: #faf9f5;
}

.link {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--accent);
  font: inherit;
  text-decoration: underline;
  text-underline-offset: 3px;
  cursor: pointer;
}

.link:hover {
  color: var(--accent-hover);
}

.panel {
  min-width: 0;
  overflow: hidden;
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
}

.panel__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--line);
}

.panel__head h3 {
  margin: 0;
  color: var(--text);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0;
}

.panel__head p {
  margin: 3px 0 0;
  color: var(--muted);
  font-size: 12px;
}

.panel__more {
  color: var(--accent);
  font-size: 12px;
  text-decoration: none;
  white-space: nowrap;
}

.panel__more:hover {
  color: var(--accent-hover);
}

.panel__empty {
  margin: 0;
  padding: 18px 14px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.feed {
  display: flex;
  flex-direction: column;
  margin: 0;
  padding: 0;
  list-style: none;
}

.feed li {
  border-bottom: 1px solid var(--line);
}

.feed li:last-child {
  border-bottom: 0;
}

.feed__row {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: 9px;
  width: 100%;
  padding: 8px 14px;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.feed__row:hover {
  background: #faf9f5;
}

.feed__row.is-static {
  cursor: default;
}

.feed__row.is-static:hover {
  background: transparent;
}

.feed__verdict {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 0;
  border: 0;
  color: var(--accent);
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
}

.feed__verdict::before {
  content: "";
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: currentColor;
  flex: 0 0 auto;
}

.tone--ok {
  color: var(--ok);
}

.tone--bad {
  color: var(--bad);
}

.tone--cyan {
  color: var(--accent);
}

.tone--muted {
  color: var(--muted);
}

.feed__body {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.feed__text {
  overflow: hidden;
  color: var(--text);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.feed__meta {
  overflow: hidden;
  color: var(--muted);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.feed__time {
  color: var(--muted);
  font-size: 11px;
  white-space: nowrap;
}

.node-list {
  display: flex;
  flex-direction: column;
}

.node-row {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  grid-template-areas:
    "dot name pips"
    "meta meta meta";
  align-items: center;
  gap: 2px 8px;
  padding: 8px 14px;
  border: 0;
  border-bottom: 1px solid var(--line);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.node-row:last-child {
  border-bottom: 0;
}

.node-row:hover {
  background: #faf9f5;
}

.node-row__dot {
  grid-area: dot;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--ok);
}

.node-row.is-offline .node-row__dot {
  background: var(--bad);
}

.node-row.is-stale .node-row__dot {
  background: var(--warn);
}

.node-row__name {
  grid-area: name;
  overflow: hidden;
  color: var(--text);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.node-row__pips {
  grid-area: pips;
  display: inline-flex;
  gap: 2px;
}

.node-row__pips i {
  width: 6px;
  height: 6px;
  border-radius: 1px;
  background: var(--line);
}

.node-row__pips i.on {
  background: var(--accent);
}

.node-row__meta {
  grid-area: meta;
  overflow: hidden;
  color: var(--muted);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ledger {
  padding: 12px 14px 14px;
}

.ledger__rate {
  display: flex;
  align-items: baseline;
  gap: 8px;
}

.ledger__rate b {
  color: var(--text);
  font-family: var(--serif);
  font-size: 30px;
  font-weight: 600;
  line-height: 1;
  font-variant-numeric: tabular-nums;
}

.ledger__rate small {
  font-size: 14px;
}

.ledger__rate span {
  color: var(--muted);
  font-size: 12px;
}

.ledger__bar {
  display: flex;
  height: 6px;
  margin-top: 10px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--line);
}

.ledger__bar i {
  display: block;
  height: 100%;
}

.ledger__bar .is-done {
  background: var(--ok);
}

.ledger__bar .is-rejected {
  background: var(--bad);
}

.ledger__line {
  margin: 8px 0 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.decisions {
  display: flex;
  flex-direction: column;
  margin-top: 8px;
  border-top: 1px solid var(--line);
}

.decision {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: 8px;
  padding: 7px 0;
  border: 0;
  border-bottom: 1px solid var(--line);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.decision:last-child {
  border-bottom: 0;
}

.decision:hover {
  background: #faf9f5;
}

.decision:hover .decision__title {
  color: var(--accent);
}

.decision .mono {
  color: var(--muted);
  font-size: 12px;
}

.decision__title {
  overflow: hidden;
  color: var(--text);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.home__provenance {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

@media (max-width: 1280px) {
  .home__grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .home__rail {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    align-items: start;
  }

  .panel--ledger {
    grid-column: 1 / -1;
  }
}

@media (max-width: 1180px) {
  .lanes {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .lane--stuck {
    grid-column: 1 / -1;
  }
}

@media (max-width: 960px) {
  .setup {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 780px) {
  .inbox-board__groups {
    grid-template-columns: minmax(0, 1fr);
  }

  .hero {
    grid-template-columns: minmax(0, 1fr);
  }

  .hero__side {
    order: -1;
  }

  .hero__map {
    min-height: 240px;
    height: 280px;
  }
}

@media (max-width: 820px) {
  .lanes {
    grid-template-columns: minmax(0, 1fr);
  }

  .lane--stuck {
    grid-column: auto;
  }

  .home__rail {
    grid-template-columns: minmax(0, 1fr);
  }

  .panel--ledger {
    grid-column: auto;
  }
}

@media (max-width: 640px) {
  .home__head {
    flex-direction: column;
    gap: 8px;
  }

  .home__meta {
    align-self: stretch;
    justify-content: space-between;
  }

  .hero {
    padding: 8px;
  }

  .tiles {
    gap: 6px;
  }

  .tile__value {
    font-size: 28px;
  }

  .row {
    grid-template-columns: minmax(0, 1fr);
  }

  .row__action,
  .row__note {
    justify-self: start;
  }

  .feed__row {
    grid-template-columns: auto minmax(0, 1fr);
  }

  .feed__time {
    display: none;
  }
}
</style>
