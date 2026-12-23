<script setup lang="ts">
import { usePhone } from "../phone";
import MobileSheet from "../components/MobileSheet.vue";
import Icon from "../components/Icon.vue";
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useMessage } from "naive-ui";
import { errorText } from "../api";
import {
  fetchAgentDecisions,
  fetchAgentEvents,
  fetchAgentState,
  fetchWatchdogFindings,
  resolveWatchdogFinding,
  retryAgentEvent,
  type AgentDecision,
  type AgentEvent,
  type AgentFinding,
  type AgentState,
} from "../coreApi";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import StateBar from "../components/StateBar.vue";
import {
  actionLabel,
  decisionResultLabel,
  eventStatusLabel,
  eventTypeLabel,
} from "../labels";
import { useConsoleStore } from "../store";
import { formatShort } from "../time";

const message = useMessage();
const phone = usePhone();
const store = useConsoleStore();
const canOperate = computed(() => store.can("work.operate"));

const section = ref("events");
const showState = ref(false);
const state = ref<AgentState | null>(null);
const events = ref<AgentEvent[]>([]);
const decisions = ref<AgentDecision[]>([]);
const findings = ref<AgentFinding[]>([]);
const loading = ref(true);
const refreshing = ref(false);
const error = ref<string | null>(null);
const auto = ref(true);
const retrying = ref("");
const resolving = ref("");

let alive = true;
let seq = 0;
let timer: number | undefined;

const openFindings = computed(() => findings.value.filter((item) => item.status === "open").length);

async function load(kind: "load" | "refresh") {
  const token = ++seq;
  if (kind === "load") loading.value = true;
  else refreshing.value = true;
  error.value = null;
  try {
    const [stateBody, eventBody, decisionBody, findingBody] = await Promise.all([
      fetchAgentState(),
      fetchAgentEvents(80),
      fetchAgentDecisions({ limit: 80 }),
      fetchWatchdogFindings({ limit: 50 }),
    ]);
    if (!alive || token !== seq) return;
    state.value = stateBody;
    events.value = eventBody.events;
    decisions.value = decisionBody.decisions;
    findings.value = findingBody.findings;
  } catch (err) {
    if (!alive || token !== seq) return;
    error.value = errorText(err);
  } finally {
    if (alive && token === seq) {
      loading.value = false;
      refreshing.value = false;
    }
  }
}

async function retryEvent(event: AgentEvent) {
  if (retrying.value) return;
  retrying.value = event.id;
  try {
    await retryAgentEvent(event.id);
    message.success("事件已重新排队");
    await load("refresh");
  } catch (err) {
    message.error(errorText(err));
  } finally {
    retrying.value = "";
  }
}

async function toggleFinding(finding: AgentFinding) {
  if (resolving.value) return;
  resolving.value = finding.id;
  try {
    await resolveWatchdogFinding(finding.id, finding.status !== "resolved");
    message.success(finding.status === "resolved" ? "已重新打开发现" : "已标记为解决");
    await load("refresh");
  } catch (err) {
    message.error(errorText(err));
  } finally {
    resolving.value = "";
  }
}

function findingTone(severity: string): string {
  return severity === "critical" || severity === "high" || severity === "error" ? "is-bad" : "is-warn";
}

function toggleAuto() {
  auto.value = !auto.value;
  if (auto.value) void load("refresh");
}

function argsSummary(decision: AgentDecision): string {
  const args = decision.args ?? {};
  return String(args.title || args.text || args.note || args.content || args.query || "").slice(0, 180);
}

function eventTone(type: string): string {
  switch (type) {
    case "message":
      return "is-flow";
    case "trigger":
    case "tick":
      return "is-context";
    case "report":
    case "submission":
      return "is-warn";
    case "worker_failed":
    case "notice":
      return "is-bad";
    default:
      return "is-neutral";
  }
}

onMounted(() => {
  void load("load");
  timer = window.setInterval(() => {
    if (auto.value && !document.hidden) void load("refresh");
  }, 5000);
});

onBeforeUnmount(() => {
  alive = false;
  if (timer !== undefined) window.clearInterval(timer);
});
</script>

<template>
  <section class="page activity-page">
    <header class="page-head">
      <div>
        <h1>动态</h1>
        <p class="page-sub">查看系统事件与调度决定，处理执行异常。</p>
      </div>
      <div class="page-head__side">
        <button v-if="phone" class="btn" @click="showState = true">运行状态</button>
        <button type="button" class="btn" @click="toggleAuto">
          <span class="live-dot" :class="{ off: !auto }" aria-hidden="true"></span>
          {{ phone ? auto ? "自动" : "已暂停" : auto ? "暂停自动刷新" : "继续自动刷新" }}
        </button>
        <button type="button" class="btn" :disabled="refreshing" @click="load('refresh')">
          {{ refreshing ? "刷新中" : "刷新" }}
        </button>
      </div>
    </header>

    <div v-if="phone" class="seg">
      <button v-for="(label, key) in { events: '事件', decisions: '调度', findings: '异常' }" :key="key"
        class="seg__item" :class="{ on: section === key }" :aria-pressed="section === key" @click="section = key">
        {{ label }}{{ key === 'findings' && openFindings ? ' ' + openFindings : '' }}
      </button>
    </div>
    <MobileSheet v-if="phone && showState" title="运行状态" @close="showState = false">
      <StateBar :state="state" />
    </MobileSheet>
    <div v-if="!phone" class="card state-card">
      <StateBar :state="state" />
    </div>

    <ErrorBar v-if="error" :message="error" @retry="load('refresh')" />

    <div v-if="loading" class="callout" aria-busy="true">正在读取动态…</div>
    <div v-else-if="!events.length && !decisions.length && !findings.length" class="card">
      <EmptyState title="还没有动态" description="在对话里说一句话，或建一个任务，这里就会出现事件与决定。" />
    </div>

    <template v-else>
      <EmptyState v-if="phone && section === 'findings' && !findings.length" title="暂无异常" />
      <section v-if="findings.length && (!phone || section === 'findings')" class="panel" aria-label="巡检异常">
        <h2 class="section-title">
          巡检异常
          <span class="chip" :class="openFindings ? 'chip--bad' : 'chip--ok'">
            {{ openFindings }} 未解决 / {{ findings.length }}
          </span>
        </h2>
        <ul class="findings">
          <li
            v-for="finding in findings"
            :key="finding.id"
            class="card finding"
            :class="{ 'finding--resolved': finding.status === 'resolved' }"
          >
            <div class="event__head">
              <span class="type" :class="findingTone(finding.severity)">{{ findingTone(finding.severity) === "is-bad" ? "严重" : "提醒" }}</span>

              <span class="event__status" :class="finding.status === 'open' ? 'is-failed' : 'is-done'">
                {{ finding.status === "open" ? "未解决" : "已解决" }}
              </span>
              <span class="event__time mono">{{ formatShort(finding.updated_at) }}</span>
              <button
                v-if="canOperate"
                type="button"
                class="btn btn--sm"
                :disabled="resolving === finding.id"
                @click="toggleFinding(finding)"
              >
                {{ finding.status === "resolved" ? "重新打开" : "标记已解决" }}
              </button>
            </div>
            <p class="event__text">{{ finding.summary }}</p>
            <details class="payload">
              <summary>详情</summary>
              <pre>{{ JSON.stringify(finding, null, 2) }}</pre>
            </details>
          </li>
        </ul>
      </section>

      <div v-if="!phone || section !== 'findings'" class="columns">
        <section v-if="!phone || section === 'events'" class="panel" aria-label="最近事件">
          <h2 class="section-title">
            <span class="panel__icon panel__icon--flow" aria-hidden="true">
              <Icon name="activity" :size="17" />
            </span>
            最近事件
            <span class="chip">{{ events.length }}</span>
          </h2>
          <EmptyState v-if="!events.length" title="还没有事件" />
          <ul v-else class="events">
            <li v-for="event in events" :key="event.id" class="card event">
              <div class="event__head">
                <span class="type" :class="eventTone(event.type)">{{ eventTypeLabel(event.type) }}</span>
                <span class="event__status" :class="`is-${event.status}`">{{ eventStatusLabel(event.status) }}</span>
                <span class="event__time mono">{{ formatShort(event.created_at) }}</span>
                <button
                  v-if="event.status === 'failed' && canOperate"
                  type="button"
                  class="btn btn--sm"
                  :disabled="retrying === event.id"
                  @click="retryEvent(event)"
                >
                  {{ retrying === event.id ? "重试中" : "重试" }}
                </button>
              </div>
              <p class="event__text">{{ event.text || "（无正文）" }}</p>
              <details class="payload">
                <summary>事件详情</summary>
                <pre>{{ JSON.stringify(event, null, 2) }}</pre>
              </details>
            </li>
          </ul>
        </section>

        <section v-if="!phone || section === 'decisions'" class="panel" aria-label="调度记录">
          <h2 class="section-title">
            <span class="panel__icon panel__icon--ledger" aria-hidden="true">
              <Icon name="list" :size="17" />
            </span>
            调度记录
            <span class="chip">{{ decisions.length }}</span>
          </h2>
          <EmptyState v-if="!decisions.length" title="还没有决定" />
          <ul v-else class="decisions">
            <li
              v-for="item in decisions"
              :key="item.id"
              class="card decision"
              :class="{ failed: item.result.ok === false }"
            >
              <div class="decision__head">

                <span class="decision__action">{{ actionLabel(item.action) }}</span>
                <span class="decision__time mono">{{ formatShort(item.created_at) }}</span>
              </div>
              <p v-if="argsSummary(item)" class="decision__args">{{ argsSummary(item) }}</p>
              <p class="decision__result">{{ decisionResultLabel(item) }}</p>
              <details class="payload">
                <summary>调度详情</summary>
                <pre>{{ JSON.stringify(item, null, 2) }}</pre>
              </details>
            </li>
          </ul>
        </section>
      </div>
    </template>
  </section>
</template>

<style scoped>
.activity-page {
  max-width: 1400px;
}

.live-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--ok);
  box-shadow: 0 0 0 3px var(--ok-soft);
}

.live-dot.off {
  background: var(--faint);
  box-shadow: none;
}

.state-card {
  padding: 11px 13px;
}

.panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}

.panel__icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: 8px;
}

.panel__icon--flow {
  background: var(--accent-soft);
  color: var(--accent);
}

.panel__icon--ledger {
  background: var(--violet-soft);
  color: var(--violet);
}

.findings,
.events,
.decisions {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.columns {
  display: grid;
  grid-template-columns: minmax(0, 1.08fr) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

.finding,
.event,
.decision {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 11px 13px;
}

.finding--resolved {
  opacity: 0.68;
}

.event__head,
.decision__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  line-height: 1.5;
}

.type {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--text-soft);
  font-size: 11px;
  font-weight: 650;
  white-space: nowrap;
}

.type.is-flow {
  background: var(--accent-soft);
  color: var(--accent);
}

.type.is-context {
  background: var(--violet-soft);
  color: var(--violet);
}

.type.is-warn {
  background: var(--warn-soft);
  color: var(--warn);
}

.type.is-bad {
  background: var(--bad-soft);
  color: var(--bad);
}

.src {
  color: var(--muted);
  font-size: 11px;
}

.event__status {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 10.5px;
  font-weight: 600;
  white-space: nowrap;
}

.event__status.is-done {
  background: var(--ok-soft);
  color: var(--ok);
}

.event__status.is-pending,
.event__status.is-processing {
  background: var(--warn-soft);
  color: var(--warn);
}

.event__status.is-failed {
  background: var(--bad-soft);
  color: var(--bad);
}

.event__time,
.decision__time {
  margin-left: auto;
  color: var(--faint);
  font-size: 10.5px;
}

.event__text {
  margin: 0;
  color: var(--text);
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.payload summary {
  color: var(--accent);
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}

.payload pre {
  margin: 6px 0 0;
  max-height: 180px;
  overflow: auto;
  padding: 9px 10px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--bg-sunken);
  color: var(--text-soft);
  font: 11px/1.55 var(--mono);
  white-space: pre-wrap;
  word-break: break-word;
}

.decision {
  background: var(--bg-hover);
  box-shadow: none;
}

.decision__actor {
  font-weight: 650;
  color: var(--text);
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.decision__action {
  color: var(--accent);
  font-weight: 600;
}

.decision__args {
  margin: 0;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.55;
  word-break: break-word;
}

.decision__result {
  margin: 0;
  color: var(--text-soft);
  font-size: 11px;
  line-height: 1.5;
  word-break: break-word;
}

.decision.failed {
  border-color: color-mix(in srgb, var(--bad) 32%, var(--line));
  background: var(--bad-soft);
}

.decision.failed .decision__action,
.decision.failed .decision__result {
  color: var(--bad);
}

@media (max-width: 980px) {
  .columns {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 800px) {
  .page-head__side { gap: 4px; }
  .page-head__side button { padding: 5px 8px; }
  .seg { width: 100%; }
  .seg__item { flex: 1; }
  .section-title { display: none; }
  .payload summary { color: var(--muted); font-weight: 400; font-size: 12px; padding: 4px 0; }
  .event__time, .decision__time { font-size: 12px; }
  .events, .decisions, .findings { gap: 0; border-radius: 12px; overflow: hidden; }
  .event, .decision, .finding { border: 0; border-radius: 0; padding: 12px; border-bottom: 1px solid var(--line); gap: 5px; }
  .event__text, .decision__args { font-size: 14px; line-height: 1.55; }
}
</style>
