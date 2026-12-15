<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { NSkeleton } from "naive-ui";
import {
  fetchInbox,
  fetchSignals,
  fetchSummary,
  fetchTickets,
  fetchTopology,
  fetchTriggers,
  type Inbox,
  type Signal,
  type Summary,
  type Ticket,
  type Topology,
  type TriggerRecord,
} from "../api";
import CountUp from "../components/CountUp.vue";
import ErrorBar from "../components/ErrorBar.vue";
import InboxCard from "../components/InboxCard.vue";
import FormationMap from "../components/FormationMap.vue";
import { dispatchStatusLabel, sourceLabel, ticketStatusLabel, triggerStatusLabel } from "../labels";
import { activeDispatches, buildActivity, dedupeStuck, type HomeEvent } from "../home";
import { useLiveStore, type Snapshot } from "../live";
import { useConsoleStore } from "../store";

const INBOX_GROUPS = [
  { key: "review", label: "评审", empty: "没有等待评审的交付。" },
  { key: "decision", label: "决定", empty: "没有等你拍板的选择。" },
  { key: "blocked", label: "阻塞", empty: "没有卡住的调度。" },
  { key: "disclosure", label: "披露", empty: "没有失败的对外回复。" },
] as const;

const router = useRouter();
const live = useLiveStore();
const store = useConsoleStore();

const summary = ref<Summary | null>(null);
const topology = ref<Topology | null>(null);
const signals = ref<Signal[]>([]);
const tickets = ref<Ticket[]>([]);
const triggers = ref<TriggerRecord[]>([]);
const loading = ref(true);
const error = ref<string | null>(null);
const now = ref(Date.now() / 1000);
const fetchedInbox = ref<Inbox | null>(null);
const pinnedInbox = ref<Inbox | null>(null);
const inboxError = ref<string | null>(null);

let alive = true;
let loadSeq = 0;
let inboxSeq = 0;
let pinnedAt = 0;
let timer: number | undefined;
let clock: number | undefined;

const canReview = computed(() => store.can("ticket.review"));
const canFile = computed(() => store.can("ticket.file"));
const canManageNodes = computed(() => store.can("node.manage"));
const canManageConnectors = computed(() => store.can("connector.manage"));

const byStatus = computed<Record<string, number>>(
  () => summary.value?.tickets.by_status ?? {},
);
const reviewCount = computed(() =>
  Math.max(
    byStatus.value.review ?? 0,
    tickets.value.filter((ticket) => ticket.status === "review").length,
  ),
);
const revisingCount = computed(() =>
  Math.max(
    byStatus.value.revising ?? 0,
    tickets.value.filter((ticket) => ticket.status === "revising").length,
  ),
);
const stagedCount = computed(() =>
  Math.max(
    byStatus.value.staged ?? 0,
    tickets.value.filter((ticket) => ticket.status === "staged").length,
  ),
);
const stuck = computed(() => dedupeStuck(signals.value));
const activeCount = computed(() => activeDispatches(topology.value?.dispatches ?? []).length);
const onlineNodes = computed(
  () => topology.value?.nodes.filter((node) => node.status === "online").length ?? 0,
);
const nodesTotal = computed(() => topology.value?.nodes.length ?? 0);
const busyWorkers = computed(
  () => topology.value?.workers.filter((worker) => worker.state === "busy").length ?? 0,
);
const maxReviewAge = computed(() => {
  const list = tickets.value.filter(
    (ticket) => ticket.status === "review" || ticket.status === "revising",
  );
  if (!list.length) return 0;
  return Math.max(0, now.value - Math.min(...list.map((ticket) => ticket.updated_at)));
});
const activity = computed(() => buildActivity(tickets.value, triggers.value, topology.value, 8));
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

function nodeName(id?: string): string {
  if (!id) return "等待接手";
  const node = topology.value?.nodes.find((item) => item.id === id);
  return node?.name || id.slice(0, 8);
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

async function load() {
  const token = ++loadSeq;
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
}

function applySnapshot(snapshot: Snapshot) {
  loadSeq += 1;
  summary.value = snapshot.summary;
  topology.value = snapshot.topology;
  signals.value = snapshot.signals;
  tickets.value = snapshot.tickets;
  triggers.value = snapshot.triggers;
  loading.value = false;
  error.value = null;
  if (snapshot.inbox) inboxError.value = null;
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
      <h2>今日</h2>
      <p class="home__situation">{{ situation }}</p>
    </header>

    <error-bar v-if="bannerMessage" :message="bannerMessage" @retry="load()" />

    <section class="inbox-board" aria-labelledby="inbox-title">
      <header class="inbox-board__head">
        <h3 id="inbox-title">待我处理</h3>
        <p class="muted">需要人处理的评审、决定、阻塞和披露。</p>
      </header>
      <div v-if="!inbox" class="inbox-board__pending" :aria-busy="!inboxError">
        <n-skeleton v-if="!inboxError" text :repeat="4" :animated="false" />
        <p v-else class="inbox-board__empty">待办还没有读到。</p>
      </div>
      <div v-else class="inbox-panel">
        <section
          v-for="group in inboxGroups"
          :key="group.key"
          :class="['inbox-col', `inbox-col--${group.key}`]"
          :aria-label="`${group.label} ${group.count}`"
        >
          <header class="inbox-col__head">
            <i class="inbox-col__dot" aria-hidden="true"></i>
            <span>{{ group.label }}</span>
            <span class="inbox-col__count mono">{{ group.count }}</span>
          </header>
          <div v-if="group.cards.length" class="inbox-col__list">
            <inbox-card
              v-for="(card, index) in group.cards"
              :key="inboxCardKey(group.key, card, index)"
              :group="group.key"
              :card="card"
            />
          </div>
          <p v-else class="inbox-col__empty">{{ group.empty }}</p>
        </section>
      </div>
    </section>

    <section v-if="showOnboarding" class="setup" aria-label="接入引导">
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
        <button v-if="canFile" type="button" class="setup__step" @click="router.push('/tickets')">
          <b class="mono">03</b>
          <span>建一张工单</span>
          <small>也可以先手动开单</small>
        </button>
      </div>
    </section>

    <div class="home__grid">
      <section class="home-card" aria-labelledby="formation-title">
        <header class="home-card__head">
          <h3 id="formation-title">阵势</h3>
          <span class="muted">
            {{ onlineNodes }}/{{ nodesTotal }} 节点在线 · {{ busyWorkers }} 个 Worker 在岗
          </span>
        </header>
        <formation-map
          class="home-card__map"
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
        <div class="stats">
          <button type="button" class="stat" @click="router.push('/tickets?status=review')">
            <span class="stat__label">待你验收</span>
            <b class="stat__value"><count-up :value="reviewCount" /></b>
          </button>
          <button type="button" class="stat" @click="router.push('/tickets?status=staged')">
            <span class="stat__label">待派</span>
            <b class="stat__value"><count-up :value="stagedCount" /></b>
          </button>
          <button type="button" class="stat" @click="router.push('/signals')">
            <span class="stat__label">卡住</span>
            <b class="stat__value"><count-up :value="stuck.length" /></b>
          </button>
          <button type="button" class="stat" @click="router.push('/fleet')">
            <span class="stat__label">正在做</span>
            <b class="stat__value"><count-up :value="activeCount" /></b>
          </button>
        </div>
      </section>

      <section class="home-card" aria-labelledby="feed-title">
        <header class="home-card__head">
          <h3 id="feed-title">阵中动态</h3>
          <router-link to="/events" class="home-card__more">全部事件 →</router-link>
        </header>
        <ol v-if="activity.length" class="feed">
          <li v-for="event in activity" :key="event.id">
            <button
              type="button"
              class="feed__row"
              :class="{ 'is-static': !event.ticketId }"
              @click="openEvent(event)"
            >
              <span class="feed__dot" :class="`tone--${eventTone(event)}`" aria-hidden="true"></span>
              <span class="feed__body">
                <span class="feed__line">
                  <span class="feed__verdict">{{ eventLabel(event) }}</span>
                  <span class="feed__text">{{ event.text }}</span>
                </span>
                <span class="feed__meta">{{ eventMeta(event) }}</span>
              </span>
              <span class="feed__time mono">{{ ago(event.at) }}</span>
            </button>
          </li>
        </ol>
        <p v-else class="home-card__empty">
          还没有动静。反馈进来、派工、验收都会出现在这里。
        </p>
      </section>
    </div>

    <p class="home__provenance">
      总量取控制面摘要；列表取最近 100 张工单、500 次派工与 20 条反馈。
    </p>
  </section>
</template>

<style scoped>
.home {
  width: 100%;
  max-width: 1280px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.home__head {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.home__head h2 {
  margin: 0;
  color: var(--text);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.35;
}

.home__situation {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

/* 待我处理 */
.inbox-board__head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 10px;
}

.inbox-board__head h3 {
  margin: 0;
  color: var(--text);
  font-size: 15px;
  font-weight: 600;
}

.inbox-board__head p {
  margin: 0;
  font-size: 12.5px;
}

.inbox-panel {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  overflow: hidden;
}

.inbox-col {
  min-width: 0;
  padding: 10px 12px 12px;
  border-left: 1px solid var(--line);
}

.inbox-col:first-child {
  border-left: none;
}

.inbox-col__head {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 2px 2px 8px;
  color: var(--text);
  font-size: 12.5px;
  font-weight: 600;
}

.inbox-col__dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--muted);
}

.inbox-col--review .inbox-col__dot {
  background: var(--accent);
}

.inbox-col--decision .inbox-col__dot {
  background: var(--violet);
}

.inbox-col--blocked .inbox-col__dot {
  background: var(--bad);
}

.inbox-col--disclosure .inbox-col__dot {
  background: var(--warn);
}

.inbox-col__count {
  margin-left: auto;
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 400;
}

.inbox-col__list {
  display: flex;
  flex-direction: column;
}

.inbox-col__empty {
  margin: 0;
  padding: 10px 2px;
  color: var(--muted);
  font-size: 12.5px;
}

@media (max-width: 1200px) {
  .inbox-panel {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .inbox-col {
    border-top: 1px solid var(--line);
  }

  .inbox-col:nth-child(-n + 2) {
    border-top: none;
  }

  .inbox-col:nth-child(odd) {
    border-left: none;
  }
}

@media (max-width: 720px) {
  .inbox-panel {
    grid-template-columns: minmax(0, 1fr);
  }

  .inbox-col {
    border-left: none;
    border-top: 1px solid var(--line);
  }

  .inbox-col:first-child {
    border-top: none;
  }
}

.inbox-board__pending,
.inbox-board__empty {
  padding: 16px;
  color: var(--muted);
  font-size: 13px;
}

.inbox-board__pending {
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
}

/* 引导 */
.setup {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 16px;
  padding: 16px 18px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
}

.setup__intro h3 {
  margin: 0 0 4px;
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
}

.setup__intro p {
  margin: 0;
  font-size: 12.5px;
}

.setup__intro {
  flex: 1 1 260px;
  min-width: 0;
}

.setup__steps {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

.setup__step {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 14px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg);
  text-align: left;
  cursor: pointer;
}

.setup__step:hover {
  border-color: var(--accent);
}

.setup__step b {
  color: var(--accent);
  font-size: 12px;
}

.setup__step span {
  font-size: 13.5px;
  font-weight: 500;
  color: var(--text);
}

.setup__step small {
  font-size: 12px;
  color: var(--muted);
}

/* 阵势 + 动态 */
.home__grid {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 0.85fr);
  gap: 14px;
  align-items: start;
}

@media (max-width: 1080px) {
  .home__grid {
    grid-template-columns: minmax(0, 1fr);
  }
}

.home-card {
  display: flex;
  flex-direction: column;
  min-width: 0;
  padding: 16px 18px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
}

.home-card__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 12px;
}

.home-card__head h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
}

.home-card__head .muted {
  font-size: 12px;
}

.home-card__more {
  color: var(--accent);
  font-size: 12.5px;
  text-decoration: none;
  white-space: nowrap;
}

.home-card__more:hover {
  text-decoration: underline;
}

.home-card__map {
  min-height: 220px;
}

.home-card__empty {
  margin: 0;
  padding: 24px 12px;
  color: var(--muted);
  font-size: 12.5px;
  text-align: center;
}

.stats {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(96px, 1fr));
  gap: 8px;
  margin-top: 14px;
}

.stat {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg);
  text-align: left;
  cursor: pointer;
}

.stat:hover {
  border-color: var(--accent);
}

.stat__label {
  color: var(--muted);
  font-size: 12px;
}

.stat__value {
  color: var(--text);
  font-size: 22px;
  font-weight: 600;
  line-height: 1.2;
  font-variant-numeric: tabular-nums;
}

.feed {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
}

.feed__row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  width: 100%;
  padding: 9px 8px;
  border: none;
  border-radius: var(--radius-sm);
  background: none;
  text-align: left;
  cursor: pointer;
}

.feed__row:hover {
  background: var(--bg-sunken);
}

.feed__row.is-static {
  cursor: default;
}

.feed__dot {
  width: 7px;
  height: 7px;
  flex: 0 0 auto;
  margin-top: 6px;
  border-radius: 50%;
  background: var(--muted);
}

.feed__dot.tone--cyan {
  background: var(--accent);
}

.feed__dot.tone--ok {
  background: var(--ok);
}

.feed__dot.tone--bad {
  background: var(--bad);
}

.feed__dot.tone--muted {
  background: var(--line-strong);
}

.feed__body {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.feed__line {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}

.feed__verdict {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 12px;
}

.feed__text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text);
  font-size: 13px;
}

.feed__meta {
  color: var(--muted);
  font-size: 11.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.feed__time {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 11.5px;
}

.home__provenance {
  margin: 0;
  color: var(--muted);
  font-size: 11.5px;
}

@media (max-width: 640px) {
  .inbox-board__groups {
    grid-template-columns: minmax(0, 1fr);
  }

  .home-card {
    padding: 14px;
  }
}
</style>
