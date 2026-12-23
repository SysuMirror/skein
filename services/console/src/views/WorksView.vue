<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useDialog, useMessage } from "naive-ui";
import { errorText, isNotFound } from "../api";
import {
  cancelAgentWork,
  decideAgentReport,
  dispatchAgentWork,
  fetchAgentReports,
  fetchAgentSessions,
  fetchAgentWork,
  fetchAgentWorks,
  fileAgentWork,
  rerunAgentVerification,
  reviewAgentWork,
  steerAgentWork,
  type AgentProjectSession,
  type AgentReport,
  type AgentSubmission,
  type AgentWork,
  type AgentWorkDetail,
} from "../coreApi";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import ReportCard from "../components/ReportCard.vue";
import StatusTag from "../components/StatusTag.vue";
import {
  WORK_STATUS_LABEL,
  actionLabel,
  decisionResultLabel,
  eventStatusLabel,
  eventTypeLabel,
  reportKindLabel,
  reportStatusLabel,
  sessionStatusLabel,
  submissionStatusLabel,
  verificationLabel,
  workStatusLabel,
  workTone,
} from "../labels";
import { useConsoleStore } from "../store";
import { formatShort } from "../time";

const FILTERS = [
  { value: "", label: "全部" },
  ...Object.entries(WORK_STATUS_LABEL).map(([value, label]) => ({ value, label })),
];

const route = useRoute();
const router = useRouter();
const dialog = useDialog();
const message = useMessage();
const store = useConsoleStore();

const canOperate = computed(() => store.can("work.operate"));
const canReview = computed(() => store.can("work.review"));
const canFile = computed(() => store.can("work.file"));

function filterFromQuery(): string {
  const raw = route.query.status;
  return typeof raw === "string" && raw in WORK_STATUS_LABEL ? raw : "";
}

function sessionFromQuery(): string {
  const raw = route.query.session;
  return typeof raw === "string" ? raw : "";
}

const works = ref<AgentWork[]>([]);
const sessions = ref<AgentProjectSession[]>([]);
const statusFilter = ref(filterFromQuery());
const sessionFilter = ref(sessionFromQuery());
const search = ref("");
const openReports = ref<AgentReport[]>([]);
const loading = ref(true);
const refreshing = ref(false);
const error = ref<string | null>(null);
const sessionCodeById = computed(() => {
  const map = new Map<string, string>();
  for (const item of sessions.value) map.set(item.id, item.code);
  return map;
});
const activeSessions = computed(() => sessions.value.filter((item) => item.status === "active"));
const filteredWorks = computed(() => {
  const needle = search.value.trim().toLowerCase();
  if (!needle) return works.value;
  return works.value.filter((work) => {
    const haystack = [
      work.code,
      work.title,
      work.summary,
      sessionCodeById.value.get(work.session_id) ?? "",
    ]
      .join(" ")
      .toLowerCase();
    return haystack.includes(needle);
  });
});

const detail = ref<AgentWorkDetail | null>(null);
const detailError = ref<string | null>(null);
const detailLoading = ref(false);

const busy = ref("");
const steerText = ref("");
const reviewNote = ref("");
const reviewOverride = ref(false);
const reportBusy = ref("");

const createOpen = ref(false);
const createTitle = ref("");
const createSummary = ref("");
const createAcceptance = ref("");
const createAllow = ref("");
const createDeny = ref("");
const createPlanFirst = ref(true);
const createSession = ref("");
const creating = ref(false);

const selectedRef = computed(() => (typeof route.params.ref === "string" ? route.params.ref : ""));

type DetailTab = "overview" | "trace" | "ledger";

function tabFromQuery(): DetailTab {
  const raw = route.query.tab;
  return raw === "trace" || raw === "ledger" ? raw : "overview";
}

const detailTab = ref<DetailTab>(tabFromQuery());

watch(
  () => route.query.tab,
  () => {
    detailTab.value = tabFromQuery();
  },
);

function setDetailTab(tab: DetailTab) {
  detailTab.value = tab;
  void router.replace({
    query: { ...route.query, tab: tab === "overview" ? undefined : tab },
  });
}

interface TraceItem {
  key: string;
  at: number;
  kind: "event" | "report" | "submission";
  badge: string;
  title: string;
  meta: string;
  body: string;
  details?: string;
}

function submissionVerificationState(sub: AgentSubmission): string {
  return sub.verification?.rerun?.state ?? sub.verification?.state ?? "missing";
}

const submissionList = computed<AgentSubmission[]>(() => {
  const list = detail.value?.submissions ?? [];
  if (list.length) return list;
  return detail.value?.latest_submission ? [detail.value.latest_submission] : [];
});

const traceItems = computed<TraceItem[]>(() => {
  const current = detail.value;
  if (!current) return [];
  const items: TraceItem[] = [];
  for (const event of current.events ?? []) {
    const payload = event.payload ?? {};
    items.push({
      key: `ev:${event.id}`,
      at: Number(event.created_at) || 0,
      kind: "event",
      badge: eventTypeLabel(event.type),
      title: `${eventTypeLabel(event.type)}事件 · ${eventStatusLabel(event.status)}`,
      meta: `${event.source || "system"} · ${event.actor || "系统"} · ${formatShort(event.created_at)}`,
      body: event.text || "（无正文）",
      details: Object.keys(payload).length ? JSON.stringify(payload, null, 2) : undefined,
    });
  }
  for (const report of current.reports) {
    const decision = report.decision
      ? `${report.decision}${report.decided_by ? ` · ${report.decided_by}` : ""}`
      : "等待决定";
    items.push({
      key: `rp:${report.id}`,
      at: Number(report.created_at) || 0,
      kind: "report",
      badge: reportKindLabel(report.kind),
      title: `上报 · ${reportStatusLabel(report.status)}`,
      meta: `${decision}${report.decided_at ? ` · ${formatShort(report.decided_at)}` : ""}`,
      body: report.summary,
      details: report.proposal && Object.keys(report.proposal).length
        ? `${JSON.stringify(report.proposal, null, 2)}${report.decision_note ? `\n\n决定说明：${report.decision_note}` : ""}`
        : report.decision_note || undefined,
    });
  }
  submissionList.value.forEach((sub, index) => {
    const at = Number(sub.created_at) || Number(current.work.updated_at) || 0;
    const scopeLabelText = verificationLabel(sub.scope_check?.state ?? "skipped");
    items.push({
      key: `sub:${sub.id}`,
      at,
      kind: "submission",
      badge: "提交",
      title: `提交 #${index + 1} · ${submissionStatusLabel(sub.status)}`,
      meta: `${sub.branch || "—"} · ${(sub.head_sha || "").slice(0, 10) || "—"} · 验证 ${verificationLabel(
        submissionVerificationState(sub),
      )} · 范围 ${scopeLabelText}`,
      body: sub.summary || "（没有实现说明）",
      details: JSON.stringify(
        {
          branch: sub.branch,
          head_sha: sub.head_sha,
          base_sha: sub.base_sha,
          changed_files: sub.changed_files,
          verification: sub.verification,
          scope_check: sub.scope_check,
          reviewed_by: sub.reviewed_by,
          review_note: sub.review_note,
          review_override: sub.review_override,
        },
        null,
        2,
      ),
    });
  });
  items.sort((left, right) => left.at - right.at || left.key.localeCompare(right.key));
  return items;
});

let alive = true;
let worksSeq = 0;
let detailSeq = 0;
let pollTimer: number | undefined;

async function loadWorks(kind: "load" | "refresh") {
  const seq = ++worksSeq;
  if (kind === "load") loading.value = true;
  else refreshing.value = true;
  error.value = null;
  try {
    const result = await fetchAgentWorks({
      status: statusFilter.value || undefined,
      session: sessionFilter.value || undefined,
      limit: 100,
    });
    if (!alive || seq !== worksSeq) return;
    works.value = result.works;
  } catch (err) {
    if (!alive || seq !== worksSeq) return;
    error.value = errorText(err);
    if (kind === "load") works.value = [];
  } finally {
    if (alive && seq === worksSeq) {
      loading.value = false;
      refreshing.value = false;
    }
  }
}

async function loadReports() {
  try {
    const result = await fetchAgentReports();
    if (!alive) return;
    openReports.value = result.reports;
  } catch {
    // the pending-report strip is auxiliary; list and detail carry their own errors
  }
}

async function loadSessions() {
  try {
    const result = await fetchAgentSessions({ limit: 100 });
    if (!alive) return;
    sessions.value = result.sessions;
  } catch {
    // the session filter degrades to "all" when the list is unavailable
  }
}

async function loadDetail() {
  const ref = selectedRef.value;
  const seq = ++detailSeq;
  if (!ref) {
    detail.value = null;
    detailError.value = null;
    detailLoading.value = false;
    return;
  }
  if (!detail.value || detail.value.work.code.toUpperCase() !== ref.toUpperCase()) {
    detailLoading.value = true;
  }
  detailError.value = null;
  try {
    const result = await fetchAgentWork(ref);
    if (!alive || seq !== detailSeq) return;
    detail.value = result;
  } catch (err) {
    if (!alive || seq !== detailSeq) return;
    if (isNotFound(err)) detailError.value = `没有找到工作项 ${ref}`;
    else detailError.value = errorText(err);
    detail.value = null;
  } finally {
    if (alive && seq === detailSeq) detailLoading.value = false;
  }
}

async function refreshAll() {
  await Promise.all([loadWorks("refresh"), loadReports(), loadDetail()]);
}

function applyFilter(value: string) {
  if (statusFilter.value === value) return;
  statusFilter.value = value;
  void router.replace({
    query: {
      ...route.query,
      status: value || undefined,
      session: sessionFilter.value || undefined,
    },
  });
  void loadWorks("load");
}

function applySessionFilter(value: string) {
  if (sessionFilter.value === value) return;
  sessionFilter.value = value;
  void router.replace({
    query: {
      ...route.query,
      status: statusFilter.value || undefined,
      session: value || undefined,
    },
  });
  void loadWorks("load");
}

function onSessionFilterChange(event: Event) {
  applySessionFilter((event.target as HTMLSelectElement).value);
}

function openWork(work: AgentWork) {
  void router.push({ path: `/works/${encodeURIComponent(work.code)}`, query: route.query });
}

function closeDetail() {
  void router.push({ path: "/works", query: route.query });
}

watch(
  () => route.query.status,
  () => {
    const next = filterFromQuery();
    if (next === statusFilter.value) return;
    statusFilter.value = next;
    void loadWorks("load");
  },
);

watch(
  () => route.query.session,
  () => {
    const next = sessionFromQuery();
    if (next === sessionFilter.value) return;
    sessionFilter.value = next;
    void loadWorks("load");
  },
);

watch(selectedRef, () => {
  steerText.value = "";
  reviewNote.value = "";
  reviewOverride.value = false;
  void loadDetail();
});

function scopeText(work: AgentWork): string {
  const parts: string[] = [];
  if (work.scope?.allow?.length) parts.push(`允许 ${work.scope.allow.join("、")}`);
  if (work.scope?.deny?.length) parts.push(`禁止 ${work.scope.deny.join("、")}`);
  return parts.join(" · ");
}

const workCode = computed(() => detail.value?.work.code ?? "");
const submission = computed<AgentSubmission | null>(() => detail.value?.latest_submission ?? null);
const verificationState = computed(() => submission.value?.verification?.state ?? "missing");
const verificationCommand = computed(() => submission.value?.verification?.command ?? "");
const verificationExit = computed(() => submission.value?.verification?.exit_code ?? null);
const verificationLog = computed(() => submission.value?.verification?.log_tail ?? "");
const rerunVerification = computed(() => submission.value?.verification?.rerun ?? null);
const effectiveVerificationState = computed(
  () => rerunVerification.value?.state ?? verificationState.value,
);
const scopeState = computed(() => submission.value?.scope_check?.state ?? "skipped");
const scopeViolations = computed(() => submission.value?.scope_check?.violations ?? []);
const gateBlocked = computed(
  () => effectiveVerificationState.value === "failed" || scopeState.value === "violated",
);
const canRerunVerification = computed(
  () =>
    canOperate.value &&
    detail.value?.work.status === "review" &&
    submission.value?.status === "pending",
);
const canSteer = computed(() =>
  ["active", "waiting", "review"].includes(detail.value?.work.status ?? ""),
);

function splitList(text: string): string[] {
  return text
    .split(/[\n,，]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function resetCreate() {
  createTitle.value = "";
  createSummary.value = "";
  createAcceptance.value = "";
  createAllow.value = "";
  createDeny.value = "";
  createPlanFirst.value = true;
  createSession.value = "";
}

async function submitCreate() {
  const title = createTitle.value.trim();
  if (!title || creating.value) return;
  creating.value = true;
  try {
    const created = await fileAgentWork({
      title,
      summary: createSummary.value.trim(),
      acceptance: createAcceptance.value
        .split("\n")
        .map((line) => line.trim())
        .filter(Boolean),
      scope: { allow: splitList(createAllow.value), deny: splitList(createDeny.value) },
      plan_first: createPlanFirst.value,
      session: createSession.value,
    });
    message.success(`已建 ${created.code}，交给 Router 安排`);
    createOpen.value = false;
    resetCreate();
    await Promise.all([loadWorks("refresh"), loadSessions()]);
    void loadReports();
    void router.push({
      path: `/works/${encodeURIComponent(created.code)}`,
      query: route.query,
    });
  } catch (err) {
    message.error(errorText(err));
  } finally {
    creating.value = false;
  }
}

async function dispatchWork(work: AgentWork) {
  if (busy.value) return;
  busy.value = `dispatch:${work.code}`;
  try {
    const result = await dispatchAgentWork(work.code);
    const overlap = result.overlap_with?.length
      ? `；范围与 ${result.overlap_with.join("、")} 重叠`
      : "";
    message.success(
      result.work_status === "queued"
        ? `${work.code} 已排队，等空槽后自动开工${overlap}`
        : `${work.code} 已派工${overlap}`,
    );
    await refreshAll();
  } catch (err) {
    message.error(errorText(err));
  } finally {
    busy.value = "";
  }
}

async function steerWork(work: AgentWork) {
  const text = steerText.value.trim();
  if (!text || busy.value) return;
  busy.value = `steer:${work.code}`;
  try {
    const result = await steerAgentWork(work.code, text);
    steerText.value = "";
    message.success(
      result.queued ? "已放入员工收件箱，会在下一个运行边界交付" : "已把指示交给员工",
    );
    await refreshAll();
  } catch (err) {
    message.error(errorText(err));
  } finally {
    busy.value = "";
  }
}

function cancelWork(work: AgentWork) {
  if (busy.value) return;
  dialog.warning({
    title: `取消 ${work.code}？`,
    content: "会停止正在运行的员工会话并关闭方案与提交；已保留的分支不会被删除。",
    positiveText: "取消工作项",
    negativeText: "返回",
    showIcon: false,
    positiveButtonProps: { type: "error" },
    onPositiveClick: async () => {
      busy.value = `cancel:${work.code}`;
      try {
        await cancelAgentWork(work.code, "");
        message.success(`${work.code} 已取消`);
        await refreshAll();
      } catch (err) {
        message.error(errorText(err));
      } finally {
        busy.value = "";
      }
    },
  });
}

async function rerunVerify(work: AgentWork) {
  if (busy.value) return;
  busy.value = `verify:${work.code}`;
  try {
    const result = await rerunAgentVerification(work.code);
    const state =
      result.submission.verification?.rerun?.state ??
      result.submission.verification?.state ??
      "missing";
    message.success(
      state === "passed"
        ? "重新验证通过"
        : state === "failed"
          ? "重新验证未通过"
          : "重新验证未执行检查",
    );
    await refreshAll();
  } catch (err) {
    message.error(errorText(err));
  } finally {
    busy.value = "";
  }
}

async function reviewWork(decision: "approve" | "reject" | "request_changes") {
  const work = detail.value?.work;
  if (!work || busy.value) return;
  const note = reviewNote.value.trim();
  if (decision === "request_changes" && !note) {
    message.warning("退回修改需要写清楚要改什么");
    return;
  }
  const override = decision === "approve" && gateBlocked.value && reviewOverride.value;
  if (decision === "approve" && gateBlocked.value && !override) {
    message.warning("验证失败或超出范围：需勾选越过门禁并填写说明");
    return;
  }
  if (override && !note) {
    message.warning("越过门禁必须填写说明");
    return;
  }
  busy.value = `review:${work.code}`;
  try {
    await reviewAgentWork(work.code, decision, note, override);
    message.success(
      decision === "approve"
        ? override
          ? "已越过门禁通过验收（已记入决策账本；分支仍由你合并）"
          : "已通过验收（分支仍由你合并）"
        : decision === "request_changes"
          ? "已退回修改，员工会按意见重新提交"
          : "已驳回提交",
    );
    reviewNote.value = "";
    reviewOverride.value = false;
    await refreshAll();
  } catch (err) {
    message.error(errorText(err));
  } finally {
    busy.value = "";
  }
}

async function decideReport(
  report: AgentReport,
  decision: "approve" | "reject" | "request_changes",
  note: string,
) {
  if (reportBusy.value) return;
  reportBusy.value = report.id;
  try {
    await decideAgentReport(report.id, decision, note);
    message.success(
      decision === "approve"
        ? "已批准"
        : decision === "request_changes"
          ? "已退回修改，员工会重新出方案"
          : "已拒绝",
    );
    await refreshAll();
  } catch (err) {
    message.error(errorText(err));
  } finally {
    reportBusy.value = "";
  }
}

onMounted(() => {
  void loadSessions();
  void loadWorks("load");
  void loadReports();
  void loadDetail();
  pollTimer = window.setInterval(() => {
    if (busy.value || reportBusy.value || creating.value || document.hidden) return;
    void loadSessions();
    void loadWorks("refresh");
    void loadReports();
    void loadDetail();
  }, 6000);
});

onBeforeUnmount(() => {
  alive = false;
  if (pollTimer !== undefined) window.clearInterval(pollTimer);
});
</script>

<template>
  <section class="page works-page">
    <header class="page-head">
      <div>
        <p class="eyebrow">Workspace</p>
        <h1>工作项</h1>
        <p class="page-sub">
          每件事登记成一个工作项：先出方案等你批准，实施后提交等你验收；验收只记录结论，合并不在这里。
        </p>
      </div>
      <div class="page-head__side">
        <button type="button" class="btn" :disabled="refreshing" @click="refreshAll">
          {{ refreshing ? "刷新中" : "刷新" }}
        </button>
        <button v-if="canFile" type="button" class="btn btn--primary" @click="createOpen = !createOpen">
          {{ createOpen ? "收起" : "＋ 新建工作项" }}
        </button>
      </div>
    </header>

    <form v-if="createOpen && canFile" class="card create" @submit.prevent="submitCreate">
      <header class="create__head">
        <div>
          <h3>新建工作项</h3>
          <p>不经过对话，直接交给 Router 安排。</p>
        </div>
      </header>
      <div class="create__grid">
        <label class="field">
          标题
          <input v-model="createTitle" class="input" type="text" placeholder="一句话说清要做什么" maxlength="200" />
        </label>
        <label class="field">
          归属项目会话（可选）
          <select v-model="createSession" class="select">
            <option value="">自动（按标题归入或新建）</option>
            <option v-for="session in activeSessions" :key="session.code" :value="session.code">
              {{ session.code }} · {{ session.title }}
            </option>
          </select>
        </label>
        <label class="field create__wide">
          说明
          <textarea v-model="createSummary" class="textarea" rows="2" placeholder="背景、现状、期望；越具体，方案越准"></textarea>
        </label>
        <label class="field create__wide">
          验收标准（每行一条）
          <textarea v-model="createAcceptance" class="textarea" rows="3" placeholder="可检查的一条规定一行"></textarea>
        </label>
        <label class="field">
          范围允许（逗号或换行分隔，可空）
          <input v-model="createAllow" class="input" type="text" placeholder="例如 backend/**, docs/**" />
        </label>
        <label class="field">
          范围禁止（可空）
          <input v-model="createDeny" class="input" type="text" placeholder="例如 frontend/**" />
        </label>
      </div>
      <div class="create__foot">
        <label class="toggle">
          <input v-model="createPlanFirst" type="checkbox" />
          <span class="toggle__track" aria-hidden="true"><span class="toggle__thumb"></span></span>
          <span>先出方案，经你批准后再实施（推荐）</span>
        </label>
        <div class="create__actions">
          <button type="button" class="btn" @click="createOpen = false">取消</button>
          <button type="submit" class="btn btn--primary" :disabled="creating || !createTitle.trim()">
            {{ creating ? "创建中" : "创建并通知 Router" }}
          </button>
        </div>
      </div>
    </form>

    <section v-if="openReports.length" class="pending" aria-label="待决定的上报">
      <h2 class="section-title">
        待决定的上报
        <span class="chip chip--warn">{{ openReports.length }}</span>
      </h2>
      <div class="pending__grid">
        <ReportCard
          v-for="report in openReports"
          :key="report.id"
          :report="report"
          :can-review="canReview"
          :busy="reportBusy === report.id"
          @decide="decideReport"
        />
      </div>
    </section>

    <div class="toolbar">
      <div class="seg toolbar__seg" role="group" aria-label="状态筛选">
        <button
          v-for="item in FILTERS"
          :key="item.value || 'all'"
          type="button"
          class="seg__item"
          :class="{ on: statusFilter === item.value }"
          :aria-pressed="statusFilter === item.value"
          @click="applyFilter(item.value)"
        >
          {{ item.label }}
        </button>
      </div>
      <div class="toolbar__right">
        <select class="select session-select" aria-label="项目会话筛选" :value="sessionFilter" @change="onSessionFilterChange">
          <option value="">全部项目会话</option>
          <option v-for="session in sessions" :key="session.code" :value="session.code">
            {{ session.code }} · {{ session.title }}{{ session.status === "archived" ? "（已归档）" : "" }}
          </option>
        </select>
        <label class="search-box">
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true">
            <circle cx="7" cy="7" r="4.2" />
            <path d="m10.4 10.4 3 3" />
          </svg>
          <input v-model="search" type="search" placeholder="搜索编号、标题…" />
        </label>
      </div>
    </div>

    <ErrorBar v-if="error" :message="error" @retry="loadWorks('load')" />

    <div class="split">
      <div class="split__list">
        <div v-if="loading" class="callout" aria-busy="true">正在读取工作项…</div>
        <div v-else-if="!filteredWorks.length" class="card">
          <EmptyState
            :title="search.trim() ? '没有匹配的工作项' : statusFilter || sessionFilter ? '这个筛选下没有工作项' : '还没有工作项'"
            :description="
              search.trim()
                ? '换个关键词试试。'
                : statusFilter || sessionFilter
                  ? '换一个状态或项目会话看看。'
                  : '和超级代理说一句，或在右上角新建一个，它会先出方案再动手。'
            "
          >
            <button v-if="canFile && !search.trim()" type="button" class="btn btn--primary btn--sm" @click="createOpen = true">
              新建工作项
            </button>
            <button v-if="statusFilter || sessionFilter || search.trim()" type="button" class="btn btn--sm" @click="applyFilter(''); applySessionFilter(''); search = ''">
              清除筛选
            </button>
          </EmptyState>
        </div>
        <div v-else class="work-list" role="list">
          <button
            v-for="work in filteredWorks"
            :key="work.id"
            type="button"
            class="work-row"
            :class="[{ on: selectedRef.toUpperCase() === work.code.toUpperCase() }, `work-row--${workTone(work.status)}`]"
            role="listitem"
            :aria-current="selectedRef.toUpperCase() === work.code.toUpperCase() ? 'true' : undefined"
            @click="openWork(work)"
          >
            <span class="work-row__top">
              <span class="work-row__code mono">{{ work.code }}</span>
              <StatusTag :status="work.status" :label="workStatusLabel(work.status)" :tone="workTone(work.status)" />
              <span v-if="sessionCodeById.get(work.session_id)" class="chip mono">{{ sessionCodeById.get(work.session_id) }}</span>
              <span v-if="work.plan_first" class="chip">先出方案</span>
            </span>
            <span class="work-row__title">{{ work.title }}</span>
            <span class="work-row__meta">
              <span>{{ formatShort(work.updated_at) }} 更新</span>
              <span v-if="work.acceptance.length">{{ work.acceptance.length }} 条验收</span>
            </span>
          </button>
        </div>
      </div>

      <div class="split__detail">
        <div v-if="!selectedRef" class="card detail-empty">
          <EmptyState title="选一个工作项" description="从左边选一个，查看它的方案、提交、会话和决策记录。" />
        </div>
        <ErrorBar v-else-if="detailError" :message="detailError" @retry="loadDetail" />
        <div v-else-if="detailLoading && !detail" class="callout" aria-busy="true">正在读取 {{ selectedRef }}…</div>

        <article v-else-if="detail" class="card detail">
          <header class="detail__hero">
            <div class="detail__hero-main">
              <div class="detail__title">
                <span class="code mono">{{ detail.work.code }}</span>
                <StatusTag
                  :status="detail.work.status"
                  :label="workStatusLabel(detail.work.status)"
                  :tone="workTone(detail.work.status)"
                />
                <span v-if="detail.work.plan_first" class="chip">先出方案</span>
                <button type="button" class="btn--link detail__close" @click="closeDetail">收起</button>
              </div>
              <h2>{{ detail.work.title }}</h2>
              <p class="muted detail__meta">
                创建 {{ formatShort(detail.work.created_at) }} · 更新 {{ formatShort(detail.work.updated_at) }}
                <template v-if="detail.project_session">
                  · 项目会话
                  <router-link :to="`/works?session=${encodeURIComponent(detail.project_session.code)}`" class="mono detail__meta-link">
                    {{ detail.project_session.code }}
                  </router-link>
                  {{ detail.project_session.title }}
                </template>
                <template v-if="detail.thread">
                  · <router-link :to="`/chat/${detail.thread.id}`" class="detail__meta-link">来源对话</router-link>
                </template>
              </p>
            </div>
          </header>

          <p v-if="detail.work.summary" class="detail__summary">{{ detail.work.summary }}</p>

          <div v-if="detail.overlaps?.length" class="overlap-alert" role="note">
            <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M6.2 9.8a2.4 2.4 0 0 0 3.4 0l2-2a2.4 2.4 0 0 0-3.4-3.4l-.7.7M9.8 6.2a2.4 2.4 0 0 0-3.4 0l-2 2a2.4 2.4 0 0 0 3.4 3.4l.7-.7" />
            </svg>
            <div>
              <strong>范围与同项目会话的其他工作项重叠</strong>
              <p>
                这些工作项各自在独立分支上提交，Skein 不会自动合并；合并时可能需要手动解决冲突。
                <router-link
                  v-for="item in detail.overlaps"
                  :key="item.id"
                  :to="`/works/${encodeURIComponent(item.code)}`"
                  class="overlap-link"
                >
                  {{ item.code }} · {{ workStatusLabel(item.status) }}
                </router-link>
              </p>
            </div>
          </div>

          <nav class="detail-tabs" role="tablist" aria-label="工作项视图">
            <button
              type="button"
              role="tab"
              class="detail-tab"
              :class="{ on: detailTab === 'overview' }"
              :aria-selected="detailTab === 'overview'"
              @click="setDetailTab('overview')"
            >
              概览
            </button>
            <button
              type="button"
              role="tab"
              class="detail-tab"
              :class="{ on: detailTab === 'trace' }"
              :aria-selected="detailTab === 'trace'"
              @click="setDetailTab('trace')"
            >
              执行轨迹
              <span class="detail-tab__count">{{ traceItems.length }}</span>
            </button>
            <button
              type="button"
              role="tab"
              class="detail-tab"
              :class="{ on: detailTab === 'ledger' }"
              :aria-selected="detailTab === 'ledger'"
              @click="setDetailTab('ledger')"
            >
              决策账本
              <span class="detail-tab__count">{{ detail.decisions.length }}</span>
            </button>
          </nav>

          <template v-if="detailTab === 'overview'">
          <div class="facts">
            <div v-if="detail.work.acceptance.length" class="block">
              <h4>验收标准</h4>
              <ul class="acceptance">
                <li v-for="(item, index) in detail.work.acceptance" :key="index">{{ item }}</li>
              </ul>
            </div>
            <div v-if="scopeText(detail.work)" class="block">
              <h4>范围</h4>
              <div class="scope-pills">
                <span v-for="pattern in detail.work.scope.allow ?? []" :key="`allow-${pattern}`" class="chip chip--ok mono">允许 {{ pattern }}</span>
                <span v-for="pattern in detail.work.scope.deny ?? []" :key="`deny-${pattern}`" class="chip chip--bad mono">禁止 {{ pattern }}</span>
              </div>
            </div>
          </div>

          <div v-if="canOperate" class="detail__actions">
            <button
              v-if="detail.work.status === 'open'"
              type="button"
              class="btn btn--primary"
              :disabled="busy === `dispatch:${workCode}`"
              @click="dispatchWork(detail.work)"
            >
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M3.2 8h9.3M8.8 4.2 12.5 8l-3.7 3.8" />
              </svg>
              {{ busy === `dispatch:${workCode}` ? "派工中" : "派工" }}
            </button>
            <template v-if="canSteer">
              <input
                v-model="steerText"
                class="input steer-input"
                type="text"
                :placeholder="
                  detail.work.status === 'active'
                    ? '给正在工作的员工补充指示…'
                    : '给员工的收件箱留一句话，下次运行时交付…'
                "
                @keydown.enter.prevent="steerWork(detail.work)"
              />
              <button
                type="button"
                class="btn"
                :disabled="busy === `steer:${workCode}` || !steerText.trim()"
                @click="steerWork(detail.work)"
              >
                指示
              </button>
            </template>
            <button
              v-if="detail.work.status !== 'done' && detail.work.status !== 'cancelled'"
              type="button"
              class="btn btn--danger detail__cancel"
              :disabled="busy === `cancel:${workCode}`"
              @click="cancelWork(detail.work)"
            >
              取消工作项
            </button>
          </div>

          <section v-if="submission" class="submission">
            <header class="submission__head">
              <h4>提交验收</h4>
              <StatusTag :status="submission.status" :label="submissionStatusLabel(submission.status)" />
            </header>
            <p class="muted sub-meta">
              分支 <span class="mono">{{ submission.branch || "—" }}</span>
              <template v-if="submission.head_sha">
                · 提交 <span class="mono">{{ submission.head_sha.slice(0, 12) }}</span>
              </template>
              <template v-if="submission.base_sha">
                · 基准 <span class="mono">{{ submission.base_sha.slice(0, 12) }}</span>
              </template>
            </p>
            <ul v-if="submission.changed_files.length" class="files">
              <li v-for="file in submission.changed_files" :key="file" class="mono">{{ file }}</li>
            </ul>
            <div class="check-grid">
              <div class="check-card">
                <div class="check-card__head">
                  <StatusTag :status="verificationState" :label="verificationLabel(verificationState)" />
                  <button
                    v-if="canRerunVerification"
                    type="button"
                    class="btn btn--sm"
                    :disabled="busy === `verify:${workCode}`"
                    @click="rerunVerify(detail.work)"
                  >
                    {{ busy === `verify:${workCode}` ? "验证中" : "重新验证" }}
                  </button>
                </div>
                <p v-if="verificationCommand" class="mono muted check-card__cmd">{{ verificationCommand }}</p>
                <p v-if="verificationExit !== null" class="muted check-card__meta">exit code {{ verificationExit }}</p>
                <p v-else-if="!verificationCommand" class="muted check-card__meta">没有配置验证命令</p>
              </div>
              <div class="check-card">
                <div class="check-card__head">
                  <StatusTag :status="scopeState" :label="verificationLabel(scopeState)" />
                  <span class="muted check-card__label">范围检查</span>
                </div>
                <p v-if="scopeViolations.length" class="check-card__violations">
                  <span v-for="file in scopeViolations" :key="file" class="chip chip--bad mono">{{ file }}</span>
                </p>
                <p v-else class="muted check-card__meta">
                  {{ scopeState === "skipped" ? "未设置范围限制" : "改动文件均在允许范围内" }}
                </p>
              </div>
            </div>
            <p v-if="gateBlocked && submission.status === 'pending'" class="gate-warning" role="status">
              验证未通过或改动超出范围：直接通过会被门禁拦截；确需通过请勾选越过门禁并写明理由。
            </p>
            <details v-if="verificationLog" class="fold">
              <summary>验证日志</summary>
              <pre>{{ verificationLog }}</pre>
            </details>
            <template v-if="rerunVerification">
              <p class="verify verify--rerun">
                <span class="muted">最近一次重新验证</span>
                <StatusTag
                  :status="rerunVerification.state ?? 'missing'"
                  :label="verificationLabel(rerunVerification.state ?? '')"
                />
                <span v-if="rerunVerification.command" class="mono muted">{{ rerunVerification.command }}</span>
                <span v-if="rerunVerification.exit_code !== null && rerunVerification.exit_code !== undefined" class="chip mono">
                  exit {{ rerunVerification.exit_code }}
                </span>
                <span v-if="rerunVerification.actor" class="muted">{{ rerunVerification.actor }}</span>
                <span v-if="rerunVerification.at" class="muted">{{ formatShort(rerunVerification.at) }}</span>
              </p>
              <details v-if="rerunVerification.log_tail" class="fold">
                <summary>重新验证日志</summary>
                <pre>{{ rerunVerification.log_tail }}</pre>
              </details>
            </template>
            <details v-if="submission.summary" class="fold">
              <summary>员工的实现说明</summary>
              <pre class="pre--text">{{ submission.summary }}</pre>
            </details>

            <div v-if="submission.status === 'pending' && canReview" class="decide">
              <textarea
                v-model="reviewNote"
                class="textarea"
                rows="2"
                :placeholder="
                  gateBlocked
                    ? '验收意见（退回修改必填；越过门禁时说明理由必填）'
                    : '验收意见（退回修改必填：写清楚要改什么；驳回时说明原因）'
                "
                :disabled="busy === `review:${workCode}`"
              ></textarea>
              <label v-if="gateBlocked" class="decide__override">
                <input v-model="reviewOverride" type="checkbox" :disabled="busy === `review:${workCode}`" />
                <span>越过门禁通过（验证失败/范围越界仍批准，会记入决策账本）</span>
              </label>
              <div class="decide__actions">
                <button
                  type="button"
                  class="btn btn--primary"
                  :disabled="busy === `review:${workCode}`"
                  @click="reviewWork('approve')"
                >
                  通过验收
                </button>
                <button
                  type="button"
                  class="btn"
                  :disabled="busy === `review:${workCode}`"
                  @click="reviewWork('request_changes')"
                >
                  退回修改
                </button>
                <button
                  type="button"
                  class="btn btn--danger"
                  :disabled="busy === `review:${workCode}`"
                  @click="reviewWork('reject')"
                >
                  驳回
                </button>
              </div>
              <p class="muted hint-inline">
                通过验收只记录结论，不会自动合并分支；退回修改会让同一个员工按你的意见重新提交。
              </p>
            </div>
            <p v-else-if="submission.status !== 'pending'" class="muted resolved-line">
              {{
                submission.status === "approved"
                  ? "已通过验收"
                  : submission.status === "rejected"
                    ? "已驳回"
                    : "已退回修改，员工正在按意见修改并会重新提交"
              }}
              <template v-if="submission.review_override"> · 越过门禁</template>
              <template v-if="submission.reviewed_by"> · {{ submission.reviewed_by }}</template>
              <template v-if="submission.reviewed_at"> · {{ formatShort(submission.reviewed_at) }}</template>
              <template v-if="submission.review_note"> · {{ submission.review_note }}</template>
            </p>
            <p v-else class="muted hint-inline">只有管理员或负责人可以验收。</p>
          </section>

          <section v-if="detail.reports.length" class="block reports-block">
            <h4>上报记录</h4>
            <div class="report-list">
              <ReportCard
                v-for="report in detail.reports"
                :key="report.id"
                :report="report"
                :can-review="canReview"
                :busy="reportBusy === report.id"
                @decide="decideReport"
              />
            </div>
          </section>
          </template>

          <template v-else-if="detailTab === 'trace'">
            <section class="trace-path" aria-label="逐层追踪">
              <div class="trace-path__head">
                <span class="trace-path__step">
                  <span class="trace-path__label">对话</span>
                  <router-link v-if="detail.thread" :to="`/chat/${detail.thread.id}`" class="trace-path__link">
                    {{ detail.thread.title || "来源对话" }}
                  </router-link>
                  <span v-else class="muted">—</span>
                </span>
                <span class="trace-path__arrow" aria-hidden="true">→</span>
                <span class="trace-path__step">
                  <span class="trace-path__label">项目会话</span>
                  <router-link
                    v-if="detail.project_session"
                    :to="`/works?session=${encodeURIComponent(detail.project_session.code)}`"
                    class="trace-path__link mono"
                  >
                    {{ detail.project_session.code }}
                  </router-link>
                  <span v-if="detail.project_session" class="muted">{{ detail.project_session.title }}</span>
                  <span v-else class="muted">—</span>
                </span>
                <span class="trace-path__arrow" aria-hidden="true">→</span>
                <span class="trace-path__step">
                  <span class="trace-path__label">工作项</span>
                  <span class="trace-path__link mono">{{ detail.work.code }}</span>
                  <StatusTag
                    :status="detail.work.status"
                    :label="workStatusLabel(detail.work.status)"
                    :tone="workTone(detail.work.status)"
                  />
                </span>
              </div>
              <p class="trace-path__hint">
                从上到下逐层追踪：对话如何发起、项目会话里有哪些工作项、每次 Worker 运行与提交、验证和验收结论。
              </p>
            </section>

            <section class="trace-section">
              <div class="trace-section__head">
                <h4>Worker Session 运行记录</h4>
                <span class="chip">{{ detail.sessions.length }}</span>
              </div>
              <div v-if="detail.sessions.length" class="trace-sessions">
                <article v-for="worker in detail.sessions" :key="worker.id" class="trace-session">
                  <div class="trace-session__head">
                    <span class="mono trace-session__id">{{ worker.id }}</span>
                    <StatusTag :status="worker.status" :label="sessionStatusLabel(worker.status)" />
                    <span class="muted trace-session__time mono">更新 {{ formatShort(worker.updated_at) }}</span>
                  </div>
                  <p class="trace-session__branch mono">
                    分支 {{ worker.branch || "—" }}
                    <template v-if="worker.head_sha"> · HEAD {{ worker.head_sha.slice(0, 12) }}</template>
                  </p>
                  <p v-if="worker.summary" class="trace-session__summary">{{ worker.summary }}</p>
                </article>
              </div>
              <p v-else class="muted trace-empty">还没有 Worker Session。派工后这里会出现员工的每次运行。</p>
            </section>

            <section class="trace-section">
              <div class="trace-section__head">
                <h4>执行时间线</h4>
                <span class="chip">{{ traceItems.length }} 条记录</span>
              </div>
              <ol v-if="traceItems.length" class="timeline">
                <li v-for="item in traceItems" :key="item.key" class="timeline__item" :class="`timeline__item--${item.kind}`">
                  <span class="timeline__dot" aria-hidden="true"></span>
                  <div class="timeline__body">
                    <div class="timeline__head">
                      <span class="timeline__badge">{{ item.badge }}</span>
                      <span class="timeline__title">{{ item.title }}</span>
                      <span class="timeline__time mono">{{ formatShort(item.at) }}</span>
                    </div>
                    <p class="timeline__meta">{{ item.meta }}</p>
                    <p class="timeline__text">{{ item.body }}</p>
                    <details v-if="item.details" class="payload">
                      <summary>查看原始数据</summary>
                      <pre>{{ item.details }}</pre>
                    </details>
                  </div>
                </li>
              </ol>
              <p v-else class="muted trace-empty">还没有可追踪的执行事件。</p>
            </section>
          </template>

          <template v-else>
            <section class="trace-section">
              <div class="trace-section__head">
                <h4>决策账本</h4>
                <span class="chip">{{ detail.decisions.length }} 条</span>
              </div>
              <ul v-if="detail.decisions.length" class="ledger ledger--full">
                <li v-for="item in detail.decisions" :key="item.id" :class="{ failed: item.result.ok === false }">
                  <span class="mono muted">{{ formatShort(item.created_at) }}</span>
                  <span class="ledger__actor">{{ item.actor || "系统" }}</span>
                  <span class="ledger__action">{{ actionLabel(item.action) }}</span>
                  <span class="ledger__result mono">{{ decisionResultLabel(item) }}</span>
                </li>
              </ul>
              <p v-else class="muted trace-empty">还没有决策记录。</p>
            </section>
          </template>
        </article>
      </div>
    </div>
  </section>
</template>

<style scoped>
.works-page {
  max-width: 1440px;
}

/* ---------- Create form ---------- */

.create {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 16px 18px;
  border-color: color-mix(in srgb, var(--accent) 22%, var(--line));
}

.create__head h3 {
  margin: 0;
  color: var(--text);
  font-size: 14.5px;
  font-weight: 680;
}

.create__head p {
  margin: 3px 0 0;
  color: var(--muted);
  font-size: 12px;
}

.create__grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.create__wide {
  grid-column: 1 / -1;
}

.create__foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.create__actions {
  display: flex;
  gap: 8px;
}

/* ---------- Toggle ---------- */

.toggle {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  color: var(--text-soft);
  font-size: 12.5px;
  cursor: pointer;
  user-select: none;
}

.toggle input {
  position: absolute;
  opacity: 0;
  pointer-events: none;
}

.toggle__track {
  position: relative;
  width: 28px;
  height: 16px;
  flex: 0 0 auto;
  border-radius: 999px;
  background: var(--line-strong);
  transition: background 0.15s ease;
}

.toggle__thumb {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: #fff;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.2);
  transition: transform 0.15s ease;
}

.toggle input:checked + .toggle__track {
  background: var(--accent);
}

.toggle input:checked + .toggle__track .toggle__thumb {
  transform: translateX(12px);
}

.toggle input:focus-visible + .toggle__track {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

/* ---------- Pending reports ---------- */

.pending {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.pending__grid {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

/* ---------- Toolbar ---------- */

.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.toolbar__seg {
  flex: 0 1 auto;
}

.toolbar__right {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  flex: 1 1 auto;
  justify-content: flex-end;
}

.session-select {
  width: auto;
  min-width: 190px;
  max-width: 290px;
  min-height: 36px;
  font-size: 12.5px;
}

.search-box {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 190px;
  height: 36px;
  padding: 0 10px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--faint);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.search-box:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.search-box input {
  flex: 1 1 auto;
  min-width: 0;
  border: none;
  background: transparent;
  color: var(--text);
  font: 12.5px/1.4 var(--sans);
  outline: none;
}

/* ---------- Split layout ---------- */

.split {
  display: grid;
  grid-template-columns: minmax(280px, 350px) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

.split__list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}

.work-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.work-row {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 5px;
  width: 100%;
  padding: 11px 13px 10px 15px;
  border: 1px solid var(--line);
  border-radius: 13px;
  background: var(--bg-elevated);
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  box-shadow: var(--shadow-1);
  transition: border-color 0.15s ease, transform 0.15s ease, box-shadow 0.15s ease;
}

.work-row::before {
  content: "";
  position: absolute;
  left: 0;
  top: 12px;
  bottom: 12px;
  width: 3px;
  border-radius: 3px;
  background: var(--line-strong);
}

.work-row--info::before { background: var(--accent); }
.work-row--warn::before { background: var(--warn); }
.work-row--ok::before { background: var(--ok); }
.work-row--bad::before { background: var(--bad); }

.work-row:hover {
  border-color: color-mix(in srgb, var(--accent) 35%, var(--line));
  transform: translateY(-1px);
  box-shadow: 0 8px 20px -14px rgba(0, 0, 0, 0.28);
}

.work-row.on {
  border-color: color-mix(in srgb, var(--accent) 50%, var(--line));
  background: linear-gradient(135deg, var(--accent-soft), var(--bg-elevated) 55%);
}

.work-row__top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.work-row__code {
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 650;
}

.work-row__title {
  color: var(--text);
  font-size: 13.5px;
  line-height: 1.5;
  font-weight: 600;
}

.work-row__meta {
  display: flex;
  gap: 10px;
  color: var(--faint);
  font-size: 11px;
}

.split__detail {
  min-width: 0;
}

.detail-empty {
  padding: 10px;
}

/* ---------- Detail ---------- */

.detail {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 20px 22px 22px;
}

.detail__hero {
  display: flex;
  justify-content: space-between;
  gap: 16px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line);
}

.detail__title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
}

.code {
  color: var(--accent);
  font-size: 12.5px;
  font-weight: 700;
}

.detail__close {
  margin-left: auto;
}

.detail__hero h2 {
  margin: 10px 0 0;
  color: var(--text);
  font-size: 21px;
  font-weight: 720;
  letter-spacing: -0.02em;
  line-height: 1.35;
}

.detail__meta {
  margin: 8px 0 0;
  font-size: 12px;
  line-height: 1.7;
}

.detail__meta-link {
  font-weight: 600;
}

.detail__summary {
  margin: 0;
  color: var(--text-soft);
  font-size: 13.5px;
  line-height: 1.75;
  white-space: pre-wrap;
}

.overlap-alert {
  display: flex;
  gap: 10px;
  padding: 11px 13px;
  border: 1px solid color-mix(in srgb, var(--warn) 32%, var(--line));
  border-radius: 12px;
  background: var(--warn-soft);
  color: var(--warn);
  font-size: 12.5px;
  line-height: 1.6;
}

.overlap-alert svg {
  flex: 0 0 auto;
  margin-top: 2px;
}

.overlap-alert strong {
  font-weight: 680;
}

.overlap-alert p {
  margin: 3px 0 0;
  color: var(--text-soft);
}

.overlap-link {
  display: inline-block;
  margin-left: 8px;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--bg-elevated);
  font-family: var(--mono);
  font-size: 11px;
  font-weight: 650;
}

.facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 14px;
}

.block h4,
.submission__head h4,
.reports-block h4 {
  margin: 0 0 8px;
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 680;
  letter-spacing: 0.04em;
  text-transform: uppercase;
}

.acceptance {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.acceptance li {
  position: relative;
  padding-left: 17px;
  color: var(--text-soft);
  font-size: 13px;
  line-height: 1.6;
}

.acceptance li::before {
  content: "";
  position: absolute;
  left: 2px;
  top: 8px;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  border: 1.5px solid var(--accent);
}

.scope-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.detail__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 11px 12px;
  border: 1px solid var(--line);
  border-radius: 13px;
  background: var(--bg-hover);
}

.steer-input {
  flex: 1 1 240px;
  min-height: 34px;
}

.detail__cancel {
  margin-left: auto;
}

/* ---------- Submission ---------- */

.submission {
  display: flex;
  flex-direction: column;
  gap: 11px;
  padding: 15px 16px;
  border: 1px solid color-mix(in srgb, var(--accent) 18%, var(--line));
  border-radius: 15px;
  background: linear-gradient(180deg, color-mix(in srgb, var(--accent) 4%, var(--bg-elevated)), var(--bg-elevated));
}

.submission__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.submission__head h4 {
  margin: 0;
  color: var(--text);
  font-size: 13.5px;
  font-weight: 680;
  letter-spacing: 0;
  text-transform: none;
}

.sub-meta {
  margin: 0;
  font-size: 12px;
  line-height: 1.7;
}

.files {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.files li {
  padding: 2px 7px;
  border-radius: 6px;
  background: var(--bg-sunken);
  color: var(--text-soft);
  font-size: 11px;
}

.check-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 9px;
}

.check-card {
  padding: 10px 11px;
  border: 1px solid var(--line);
  border-radius: 11px;
  background: var(--bg-elevated);
}

.check-card__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.check-card__label {
  font-size: 11px;
}

.check-card__cmd {
  margin: 7px 0 0;
  font-size: 11px;
  word-break: break-all;
  line-height: 1.55;
}

.check-card__meta {
  margin: 5px 0 0;
  font-size: 11.5px;
}

.check-card__violations {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin: 7px 0 0;
}

.verify {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  margin: 0;
  font-size: 12px;
}

.verify--rerun {
  padding: 8px 10px;
  border-radius: 10px;
  background: var(--bg-hover);
  border: 1px solid var(--line);
}

.gate-warning {
  margin: 0;
  padding: 9px 11px;
  border: 1px solid color-mix(in srgb, var(--warn) 35%, var(--line));
  border-radius: 10px;
  background: var(--warn-soft);
  color: var(--warn);
  font-size: 12.5px;
  line-height: 1.55;
}

.fold pre {
  margin: 7px 0 0;
  max-height: 180px;
  overflow: auto;
  padding: 9px 10px;
  border-radius: 9px;
  background: var(--bg-sunken);
  color: var(--text-soft);
  font: 11px/1.55 var(--mono);
  white-space: pre-wrap;
  word-break: break-word;
}

.pre--text {
  white-space: pre-wrap;
  font-family: var(--sans) !important;
  font-size: 12px !important;
}

.decide {
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}

.decide__override {
  display: flex;
  align-items: center;
  gap: 7px;
  color: var(--warn);
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
}

.decide__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.hint-inline,
.resolved-line {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
}

.hint-inline {
  color: var(--faint);
}

.resolved-line {
  padding: 8px 10px;
  border-radius: 9px;
  background: var(--bg-hover);
  border: 1px solid var(--line);
}

.reports-block {
  padding-top: 14px;
  border-top: 1px solid var(--line);
}

.report-list {
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.sessions,
.ledger {
  list-style: none;
  margin: 8px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.sessions li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 7px 9px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--bg-hover);
  font-size: 11.5px;
}

.ledger li {
  display: grid;
  grid-template-columns: 86px 90px minmax(90px, 0.6fr) minmax(0, 1fr);
  gap: 8px;
  align-items: baseline;
  padding: 7px 9px;
  border-radius: 9px;
  background: var(--bg-hover);
  font-size: 11.5px;
  line-height: 1.5;
}

.ledger li.failed {
  background: var(--bad-soft);
}

.ledger li.failed .ledger__action,
.ledger li.failed .ledger__result {
  color: var(--bad);
}

.ledger__actor {
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ledger__action {
  color: var(--accent);
  font-weight: 600;
}

.ledger__result {
  word-break: break-word;
}

.detail-tabs {
  display: flex;
  gap: 4px;
  padding: 4px;
  border: 1px solid var(--line);
  border-radius: 11px;
  background: var(--bg-sunken);
  width: fit-content;
  max-width: 100%;
}

.detail-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 13px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  font: 550 12.5px/1.4 var(--sans);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease, box-shadow 0.15s ease;
}

.detail-tab:hover {
  color: var(--text);
}

.detail-tab.on {
  background: var(--bg-elevated);
  color: var(--text);
  font-weight: 650;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.08);
}

.detail-tab__count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--muted);
  font: 650 10px/1 var(--mono);
}

.detail-tab.on .detail-tab__count {
  background: var(--accent-soft);
  color: var(--accent);
}

/* ---------- Execution trace ---------- */

.trace-path {
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 13px 14px;
  border: 1px solid color-mix(in srgb, var(--accent) 22%, var(--line));
  border-radius: 13px;
  background:
    radial-gradient(70% 120% at 0% 0%, color-mix(in srgb, var(--accent) 8%, transparent), transparent 70%),
    var(--bg-hover);
}

.trace-path__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.trace-path__step {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 12px;
}

.trace-path__label {
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  color: var(--muted);
  font-size: 10.5px;
  font-weight: 650;
}

.trace-path__link {
  color: var(--text);
  font-weight: 650;
  font-size: 12.5px;
}

.trace-path__link.mono {
  color: var(--accent);
}

.trace-path__arrow {
  color: var(--faint);
  font-size: 13px;
}

.trace-path__hint {
  margin: 0;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.55;
}

.trace-section {
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.trace-section__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.trace-section__head h4 {
  margin: 0;
  color: var(--text);
  font-size: 13px;
  font-weight: 680;
}

.trace-sessions {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
  gap: 9px;
}

.trace-session {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 11px 12px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--bg-hover);
}

.trace-session__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
}

.trace-session__id {
  color: var(--text);
  font-size: 11px;
  font-weight: 650;
}

.trace-session__time {
  margin-left: auto;
  font-size: 10.5px;
}

.trace-session__branch {
  margin: 0;
  color: var(--muted);
  font-size: 11px;
  word-break: break-all;
}

.trace-session__summary {
  margin: 0;
  color: var(--text-soft);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
  display: -webkit-box;
  -webkit-line-clamp: 4;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.timeline {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 0;
}

.timeline__item {
  position: relative;
  display: flex;
  gap: 12px;
  padding-bottom: 13px;
}

.timeline__item::before {
  content: "";
  position: absolute;
  left: 5.5px;
  top: 15px;
  bottom: 0;
  width: 1.5px;
  background: var(--line);
}

.timeline__item:last-child::before {
  display: none;
}

.timeline__dot {
  position: relative;
  z-index: 1;
  flex: 0 0 auto;
  width: 12px;
  height: 12px;
  margin-top: 5px;
  border-radius: 50%;
  border: 2px solid var(--bg-elevated);
  background: var(--muted);
  box-shadow: 0 0 0 1.5px var(--line-strong);
}

.timeline__item--event .timeline__dot {
  background: var(--accent);
  box-shadow: 0 0 0 1.5px color-mix(in srgb, var(--accent) 50%, transparent);
}

.timeline__item--report .timeline__dot {
  background: var(--accent-2);
  box-shadow: 0 0 0 1.5px color-mix(in srgb, var(--accent-2) 55%, transparent);
}

.timeline__item--submission .timeline__dot {
  background: var(--ok);
  box-shadow: 0 0 0 1.5px color-mix(in srgb, var(--ok) 55%, transparent);
}

.timeline__body {
  flex: 1 1 auto;
  min-width: 0;
  padding: 9px 11px;
  border: 1px solid var(--line);
  border-radius: 11px;
  background: var(--bg-hover);
}

.timeline__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
}

.timeline__badge {
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  color: var(--text-soft);
  font-size: 10.5px;
  font-weight: 650;
}

.timeline__item--event .timeline__badge {
  background: var(--accent-soft);
  border-color: transparent;
  color: var(--accent);
}

.timeline__item--report .timeline__badge {
  background: var(--accent-2-soft);
  border-color: transparent;
  color: var(--accent-2);
}

.timeline__item--submission .timeline__badge {
  background: var(--ok-soft);
  border-color: transparent;
  color: var(--ok);
}

.timeline__title {
  color: var(--text);
  font-size: 12.5px;
  font-weight: 620;
}

.timeline__time {
  margin-left: auto;
  color: var(--faint);
  font-size: 10.5px;
}

.timeline__meta {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 11px;
  word-break: break-word;
}

.timeline__text {
  margin: 6px 0 0;
  color: var(--text-soft);
  font-size: 12.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.timeline .payload summary {
  margin-top: 6px;
  color: var(--accent);
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}

.timeline .payload pre {
  margin: 6px 0 0;
  max-height: 200px;
  overflow: auto;
  padding: 9px 10px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--bg-sunken);
  color: var(--text-soft);
  font: 10.5px/1.55 var(--mono);
  white-space: pre-wrap;
  word-break: break-word;
}

.trace-empty {
  margin: 0;
  padding: 14px;
  border: 1px dashed var(--line-strong);
  border-radius: 11px;
  text-align: center;
  font-size: 12px;
}

.ledger--full {
  margin-top: 0;
}

.ledger--full li {
  background: var(--bg-hover);
  border: 1px solid var(--line);
}

@media (max-width: 1040px) {
  .split {
    grid-template-columns: 1fr;
  }

  .work-list {
    max-height: 320px;
    overflow: auto;
  }
}

@media (max-width: 720px) {
  .create__grid {
    grid-template-columns: 1fr;
  }

  .page-head {
    flex-direction: column;
  }

  .ledger li {
    grid-template-columns: 76px 1fr;
  }

  .ledger__action,
  .ledger__result {
    grid-column: 2;
  }
}
</style>
