<script setup lang="ts">
import { usePhone } from "../phone";
import MobileSheet from "../components/MobileSheet.vue";
import Icon from "../components/Icon.vue";
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useDialog, useMessage } from "naive-ui";
import { errorText, isNotFound } from "../api";
import {
  cancelAgentWork,
  correctAgentWork,
  decideAgentReport,
  dispatchAgentWork,
  deliverAgentWork,
  previewPath,
  fetchAgentReports,
  fetchAgentSessions,
  fetchAgentWork,
  fetchAgentWorks,
  fetchWorkArchitecture,
  fileAgentWork,
  rerunAgentVerification,
  reviewAgentWork,
  steerAgentWork,
  type AgentProjectSession,
  type AgentReport,
  type AgentSubmission,
  type AgentWork,
  type AgentWorkDetail,
  type AcceptanceReport,
  type CodeReview,
  type WorkArchitecture,
} from "../coreApi";
import ArchitectureDiff from "../components/ArchitectureDiff.vue";
import WorkTrace from "../components/WorkTrace.vue";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import ReportCard from "../components/ReportCard.vue";
import StatusTag from "../components/StatusTag.vue";
import {
  WORK_STATUS_LABEL,
  actionLabel,
  actorLabel,
  decisionResultLabel,
  deliveryLabels,
  submissionStatusLabel,
  verificationLabel,
  workStatusLabel,
  workTone,
} from "../labels";
import { useConsoleStore } from "../store";
import { formatShort } from "../time";
import { previewVerified, reviewStatus } from "../review";

const FILTERS = [
  { value: "", label: "全部" },
  ...Object.entries(WORK_STATUS_LABEL).map(([value, label]) => ({ value, label })),
];

const route = useRoute();
const router = useRouter();
const dialog = useDialog();
const message = useMessage();
const phone = usePhone();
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
const projectById = computed(() => {
  const map = new Map<string, string>();
  for (const item of sessions.value) map.set(item.id, item.title);
  return map;
});
const activeSessions = computed(() => sessions.value.filter((item) => item.status === "active"));
const filteredWorks = computed(() => {
  const needle = search.value.trim().toLowerCase();
  const matched = !needle ? [...works.value] : works.value.filter((work) => {
    const haystack = [
      work.code,
      work.title,
      work.summary,
      projectById.value.get(work.session_id) ?? "",
    ]
      .join(" ")
      .toLowerCase();
    return haystack.includes(needle);
  });
  // Keep the open work visible even when a status/session filter excludes it.
  const current = detail.value?.work;
  if (current && !matched.some(work => work.id === current.id)) {
    matched.unshift(current);
  }
  return matched;
});

const detail = ref<AgentWorkDetail | null>(null);
const detailError = ref<string | null>(null);
const detailLoading = ref(false);

const coordination = computed(() => {
  const peers = detail.value?.overlaps;
  if (!peers?.length) return null;
  const conflict = peers.some(item => item.kind === "intent");
  const uncertain = peers.some(item => item.kind === "unverified");
  const files = peers.some(item => item.files?.length);
  return {
    title: conflict ? "同仓任务的要求可能冲突"
      : uncertain ? "同仓任务的要求待核实"
        : files ? "其他任务也涉及这些文件" : "同仓库有其他任务可能涉及相同范围",
    hint: conflict ? "打开下方任务，对照适用场景。若两项要求互斥，请先确定以哪项为准，必要时退回修改。"
      : uncertain ? "打开下方任务，核对两项要求能否同时满足，再决定是否批准方案。"
        : "请先核对目标是否一致。若要求相互矛盾，请确定实施顺序或缩小修改范围。",
    items: peers.map(item => ({
      ...item,
      issue: item.kind === "intent" ? "要求可能冲突" : item.kind === "unverified" ? "要求待核实" : "",
      // An omitted file list only implies a possible scope overlap on legacy rows.
      paths: item.files?.join("、") || (item.kind ? "" : "范围可能重叠，具体文件待确认"),
    })),
  };
});

// Lock only the work being mutated. Navigating changes the visible lock, never
// the owner of an outstanding request.
const workBusy = ref(new Map<string, string>());
const busy = computed(() => workBusy.value.get(detail.value?.work.id ?? "") ?? "");
const reportBusy = ref(new Set<string>());
const steerText = ref("");

const filtersOpen = ref(false);
const reportsOpen = ref(false);
const sheetError = ref("");
const createOpen = ref(false);
watch([reportsOpen, createOpen], () => { sheetError.value = ""; });
const createTitle = ref("");
const createSummary = ref("");
const createAcceptance = ref("");
const createAllow = ref("");
const createDeny = ref("");
const createPlanFirst = ref(true);
const createPlanApproval = ref<"human" | "router">("human");
const createSession = ref("");
const createProject = ref("");
const creating = ref(false);
let createForm = 0;
watch(createOpen, () => {
  createForm++;
  // A submitted form can finish in the background while another form opens.
  if (!createOpen.value && creating.value) {
    creating.value = false;
    resetCreate();
  }
}, { flush: "sync" });
const availableProjects = computed(() => store.projects);
const projectRequired = computed(() => availableProjects.value.length > 1 && !createProject.value);

const selectedRef = computed(() => (typeof route.params.ref === "string" ? route.params.ref : ""));

type DetailTab = "overview" | "trace" | "architecture" | "ledger";

function tabFromQuery(): DetailTab {
  const raw = route.query.tab;
  return raw === "trace" || raw === "architecture" || raw === "ledger" ? raw : "overview";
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

const submission = computed<AgentSubmission | null>(() => detail.value?.latest_submission ?? null);
const versionKey = computed(() => {
  const current = submission.value;
  return current ? `${detail.value?.work.id}:${current.id}:${current.head_sha}` : "";
});
const workArch = ref<WorkArchitecture | null>(null);
const archError = ref<string | null>(null);
const archLoading = ref(false);
const archRetry = ref(0);
const archDiagram = computed(() => typeof route.query.diagram === "string" ? route.query.diagram : "");

// A diagram belongs to one submission. A poll of the same version can reuse it.
watch([versionKey, archRetry], async ([key], _, onCleanup) => {
  workArch.value = null;
  archError.value = null;
  archLoading.value = !!key;
  const work = detail.value?.work;
  const version = submission.value;
  if (!key || !work || !version) return;
  let current = true;
  onCleanup(() => { current = false; });
  try {
    const result = await fetchWorkArchitecture(work.code);
    if (!current) return;
    const latest = result.history.at(-1);
    const sameVersion = latest?.submission_id === version.id && latest.head_sha === version.head_sha;
    if (result.work.id !== work.id || ((latest || result.diagrams.length) && !sameVersion)) {
      archError.value = "架构记录与当前提交不一致，请刷新任务。";
      return;
    }
    workArch.value = result;
  } catch (err) {
    if (current) archError.value = errorText(err);
  } finally {
    if (current) archLoading.value = false;
  }
}, { flush: "sync" });

let alive = true;
let worksSeq = 0;
let reportsSeq = 0;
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
  const seq = ++reportsSeq;
  try {
    const result = await fetchAgentReports();
    if (!alive || seq !== reportsSeq) return;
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
    detail.value = null;
    detailLoading.value = true;
  }
  detailError.value = null;
  try {
    const result = await fetchAgentWork(ref);
    if (!alive || seq !== detailSeq) return;
    detail.value = result;
  } catch (err) {
    if (!alive || seq !== detailSeq) return;
    if (isNotFound(err)) detailError.value = `没有找到任务 ${ref}`;
    else detailError.value = errorText(err);
    detail.value = null;
  } finally {
    if (alive && seq === detailSeq) detailLoading.value = false;
  }
}

async function refreshWork(workId?: string) {
  if (!alive) return;
  const active = !workId || detail.value?.work.id === workId;
  await Promise.all([loadWorks("refresh"), loadReports(), active && loadDetail()]);
}

async function refreshAll() {
  await refreshWork();
  if (archError.value) archRetry.value++;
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
  filtersOpen.value = reportsOpen.value = createOpen.value = false;
  steerText.value = "";
  correctFor.value = "";
  void loadDetail();
});

const correctFor = ref("");
const correctOpen = computed(() => !!correctFor.value && correctFor.value === detail.value?.work.id);
const correctTitle = ref("");
const correctSummary = ref("");
const correctAcceptance = ref("");
const correctAllow = ref("");
const correctDeny = ref("");
const correctPlanFirst = ref(true);
const correctPlanApproval = ref<"human" | "router">("human");
const correcting = computed(() => busy.value === "correct");

function openCorrect() {
  const work = detail.value?.work;
  if (!work || busy.value) return;
  correctTitle.value = work.title;
  correctSummary.value = work.summary;
  correctAcceptance.value = (work.acceptance ?? []).join("\n");
  correctAllow.value = (work.scope?.allow ?? []).join(", ");
  correctDeny.value = (work.scope?.deny ?? []).join(", ");
  correctPlanFirst.value = work.plan_first;
  correctPlanApproval.value = work.plan_approval === "router" ? "router" : "human";
  correctFor.value = work.id;
}

const correctAcceptanceList = computed(() =>
  correctAcceptance.value.split("\n").map(line => line.trim()).filter(Boolean),
);
const correctScope = computed(() => ({
  allow: splitList(correctAllow.value),
  deny: splitList(correctDeny.value),
}));

async function submitCorrect() {
  const work = detail.value?.work;
  if (!work || !correctOpen.value || busy.value) return;
  if (!correctTitle.value.trim()) {
    message.warning("请填写标题");
    return;
  }
  workBusy.value.set(work.id, "correct");
  try {
    const result = await correctAgentWork(work.code, {
      title: correctTitle.value.trim(),
      summary: correctSummary.value.trim(),
      acceptance: correctAcceptanceList.value,
      scope: correctScope.value,
      plan_first: correctPlanFirst.value,
      plan_approval: correctPlanApproval.value,
    });
    message.success(`已基于确认后的规则新建 ${result.code}${result.superseded ? `，原任务 ${result.superseded} 已保留并取消` : ""}`);
    await Promise.all([loadWorks("refresh"), loadSessions(), loadReports()]);
    if (!alive || correctFor.value !== work.id || !correctOpen.value) return;
    correctFor.value = "";
    await router.push({ path: `/works/${encodeURIComponent(result.code)}`, query: route.query });
  } catch (err) {
    message.error(`${work.code} · ${errorText(err)}`);
  } finally {
    workBusy.value.delete(work.id);
  }
}

function scopeText(work: AgentWork): string {
  const parts: string[] = [];
  if (work.scope?.allow?.length) parts.push(`允许 ${work.scope.allow.join("、")}`);
  if (work.scope?.deny?.length) parts.push(`禁止 ${work.scope.deny.join("、")}`);
  return parts.join(" · ");
}

const workCode = computed(() => detail.value?.work.code ?? "");
const reviewKey = computed(() => submission.value?.status === "pending" ? versionKey.value : "");
const reviewDrafts = ref(new Map<string, string>());
const reviewNote = computed({
  get: () => reviewDrafts.value.get(reviewKey.value) ?? "",
  set: (note: string) => {
    if (reviewKey.value && note) reviewDrafts.value.set(reviewKey.value, note);
    else reviewDrafts.value.delete(reviewKey.value);
  },
});
// An override requires a fresh choice even when returning to a saved draft.
const reviewOverride = ref(false);
watch(reviewKey, () => { reviewOverride.value = false; }, { flush: "sync" });
const scopeState = computed(() => submission.value?.scope_check?.state ?? "skipped");
const scopeViolations = computed(() => submission.value?.scope_check?.violations ?? []);
const pendingFollowups = computed(() => detail.value?.followups?.pending ?? 0);
const review = computed(() => reviewStatus(submission.value?.verification, scopeState.value, pendingFollowups.value));
const blocker = computed(() => review.value.blocker);
const gateBlocked = computed(() => !!blocker.value);
const latestCheck = computed(() => review.value.latest);
const testState = computed(() => review.value.testState);
const verificationLog = computed(() => submission.value?.verification?.log_tail ?? "");
const rerunVerification = computed(() => submission.value?.verification?.rerun ?? null);
const audit = computed(() => latestCheck.value?.acceptance);
const gaps = computed(() => review.value.gaps);
const quality = computed(() => audit.value?.quality);
const reviewAreas = { standards: "仓库规范", correctness: "正确性", maintainability: "可维护性", tests: "测试质量", duplication: "重复代码" };
const verdicts = { pass: "通过", block: "需修改", advice: "建议", uncertain: "待确认" };
const priorFailures = computed(() =>
  (detail.value?.decisions ?? [])
    .filter((d) => d.action === "acceptance_repair" && d.session_id === submission.value?.session_id)
    .flatMap((d) => (d.result.independent as AcceptanceReport["independent"]) ?? [])
    .flatMap((suite) => suite.cases.filter((row) => row.state === "failed").map((row) => ({ suite: suite.name, row }))),
);
const previousIssues = computed(() =>
  (detail.value?.decisions ?? [])
    .filter((d) => d.action === "acceptance_repair" && d.session_id === submission.value?.session_id)
    .flatMap((d) => (d.result.quality as CodeReview | undefined)?.checks ?? [])
    .filter((c) => c.verdict === "block"),
);
const deliveryHeading = computed(() => {
  const item = delivery.value;
  if (!item) return "";
  if (gateBlocked.value && item.state === "waiting") return "自动验收未通过，待处理";
  return deliveryLabels[item.state] ?? item.state;
});
async function scrollToReview() {
  if (detailTab.value !== "overview") setDetailTab("overview");
  await nextTick();
  document.getElementById("submission-review")?.scrollIntoView({ behavior: "smooth", block: "start" });
}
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
  createPlanApproval.value = "human";
  createSession.value = "";
  createProject.value = availableProjects.value.length === 1 ? availableProjects.value[0].id : "";
}

async function submitCreate() {
  sheetError.value = "";
  const title = createTitle.value.trim();
  if (!title || creating.value || !createOpen.value) return;
  const form = createForm;
  if (projectRequired.value) {
    sheetError.value = "请选择目标项目";
    return;
  }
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
      plan_approval: createPlanApproval.value,
      session: createSession.value,
      project: createProject.value || (availableProjects.value.length === 1 ? availableProjects.value[0].id : ""),
    });
    message.success(`已建 ${created.code}，交给调度助手安排`);
    await Promise.all([loadWorks("refresh"), loadSessions(), loadReports()]);
    if (!alive || form !== createForm) return;
    createOpen.value = false;
    void router.push({
      path: `/works/${encodeURIComponent(created.code)}`,
      query: route.query,
    });
  } catch (err) {
    if (phone.value && form === createForm) sheetError.value = errorText(err);
    else message.error(`${title} · ${errorText(err)}`);
  } finally {
    if (form === createForm) creating.value = false;
  }
}

async function runWorkAction(work: AgentWork, action: string, run: () => Promise<void>) {
  if (!alive || detail.value?.work.id !== work.id || workBusy.value.has(work.id)) return;
  workBusy.value.set(work.id, action);
  try {
    await run();
  } catch (err) {
    const reason = errorText(err);
    message.error(`${work.code} · ${reason === "delivery_stale" ? "提交已更新，请核对最新版本后再操作" : reason}`);
  } finally {
    await refreshWork(work.id);
    workBusy.value.delete(work.id);
  }
}

function dispatchWork(work: AgentWork) {
  return runWorkAction(work, "dispatch", async () => {
    const result = await dispatchAgentWork(work.code);
    const note = result.coordination_note?.trim();
    if (note) {
      const step = result.work_status === "queued" ? "已排队，轮到后先出方案" : "已安排出方案";
      message.warning(`${work.code} ${step}，实施前需你批准。${note}`);
      return;
    }
    const overlap = result.overlap_with?.length
      ? `，范围与 ${result.overlap_with.join("、")} 重叠`
      : "";
    message.success(
      result.work_status === "queued"
        ? `${work.code} 已排队，等空槽后自动开工${overlap}`
        : `${work.code} 已分配执行${overlap}`,
    );
  });
}

function steerWork(work: AgentWork) {
  const text = steerText.value.trim();
  if (!text) return;
  return runWorkAction(work, "steer", async () => {
    const result = await steerAgentWork(work.code, text);
    if (detail.value?.work.id === work.id && steerText.value.trim() === text) steerText.value = "";
    const status = result.session_status === "submitted"
      ? "补充要求已排队，请退回修改以继续处理"
      : result.queued ? "已排队，等待执行者接收" : "已发送补充说明";
    message.success(`${work.code} · ${status}`);
  });
}

function cancelWork(work: AgentWork) {
  if (busy.value) return;
  dialog.warning({
    title: `取消 ${work.code}？`,
    content: "会停止正在运行的执行会话并关闭方案与提交，已保留的分支不会被删除。",
    positiveText: "取消任务",
    negativeText: "返回",
    showIcon: false,
    positiveButtonProps: { type: "error" },
    onPositiveClick: () => runWorkAction(work, "cancel", async () => {
      await cancelAgentWork(work.code, "");
      message.success(`${work.code} 已取消`);
    }),
  });
}

function rerunVerify(work: AgentWork) {
  const pending = pendingFollowups.value;
  return runWorkAction(work, "verify", async () => {
    const result = await rerunAgentVerification(work.code);
    const { latest, blocker } = reviewStatus(
      result.submission.verification, result.submission.scope_check?.state, pending,
    );
    if (blocker) message.warning(`${work.code} · ${blocker.title}`);
    else if (latest?.state === "passed") message.success(`${work.code} · 重新验证通过`);
    else message.info(`${work.code} · 重新验证未执行检查`);
  });
}

const delivery = computed(() => detail.value?.delivery);
const deliveryError = computed(() => {
  const version = delivery.value;
  if (version && (version.submission_id !== submission.value?.id || version.head_sha !== submission.value.head_sha)) {
    return "沙箱与当前提交不匹配，请刷新任务后重试。";
  }
  const code = detail.value?.delivery_error || "";
  if (code === "delivery_target_unavailable") return "目标项目的执行环境未就绪；请到项目页重新启用后再验收。";
  if (code === "delivery_config_changed") return "交付配置与提交时不一致，已暂停验收；请恢复原配置后重试。";
  return code;
});
const previewLink = computed(() => {
  const d = delivery.value;
  if (!canReview.value || deliveryError.value || d?.state !== "ready") return "";
  return previewPath(workCode.value, d);
});
const openedCurrentPreview = computed(() => previewVerified(delivery.value, submission.value));
const canIntegrate = computed(() => {
  const d = delivery.value;
  if (deliveryError.value) return false;
  if (!d) return true;
  if (gateBlocked.value) return false;
  if (d.state === "ready") return openedCurrentPreview.value;
  return ["integrating", "integrate_failed", "integrated", "conflict", "stale"].includes(d.state);
});
const approveTitle = computed(() => {
  if (deliveryError.value) return deliveryError.value;
  if (blocker.value) return blocker.value.title;
  if (!canIntegrate.value && delivery.value?.state === "ready") return "请先打开本次预览并核对交互";
  if (!canIntegrate.value) return delivery.value?.reason || deliveryHeading.value;
  return "";
});
function schedulePreviewRefresh() {
  const key = reviewKey.value;
  const refresh = () => { if (alive && reviewKey.value === key) void loadDetail(); };
  window.setTimeout(refresh, 800);
  window.setTimeout(refresh, 2200);
}

function deliver(action: "preview" | "release") {
  const d = delivery.value;
  const work = detail.value?.work;
  if (!work || !d || busy.value || deliveryError.value) return;
  const submit = () => runWorkAction(work, action, async () => {
    if (d.submission_id !== submission.value?.id || d.head_sha !== submission.value.head_sha) {
      message.warning(`${work.code} · 提交已更新，请重新核对`);
      return;
    }
    try {
      await deliverAgentWork(work.code, action, d);
      message.success(`${work.code} · ${action === "preview" ? "预览已就绪" : "已发布"}`);
    } catch (err) {
      const reason = action === "preview" ? "预览未就绪" : "请核对集成分支最新版本和发布状态";
      message.error(`${work.code} · ${reason} · ${errorText(err)}`);
    }
  });
  if (action === "preview") return submit();
  dialog.warning({
    title: "确认发布到生产环境？",
    content: `${work.project_title || work.repository || work.code} 将发布集成分支截至 ${d.head_sha.slice(0, 10)} 的全部改动。请确认本次发布范围。`,
    positiveText: "确认发布", negativeText: "取消", onPositiveClick: submit,
  });
}

async function reviewWork(decision: "approve" | "reject" | "request_changes") {
  const work = detail.value?.work;
  const candidate = submission.value;
  const key = reviewKey.value;
  if (!work || !candidate || !key || busy.value) return;
  if (deliveryError.value) {
    message.warning(deliveryError.value);
    return;
  }
  const note = reviewNote.value.trim();
  if (decision === "request_changes" && !note) {
    message.warning("退回修改需要写清楚要改什么");
    return;
  }
  const override = decision === "approve" && gateBlocked.value && reviewOverride.value;
  if (decision === "approve" && gateBlocked.value && !override) {
    message.warning("还有未解决的验收问题，请退回修改或填写例外说明");
    return;
  }
  if (override && !note) {
    message.warning("越过门禁必须填写说明");
    return;
  }
  const version = delivery.value;
  return runWorkAction(work, "review", async () => {
    const result = await reviewAgentWork(work.code, decision, note, override, {
      submission_id: candidate.id, head_sha: candidate.head_sha,
    });
    let status: string;
    if (result.work_status === "queued") {
      status = decision === "approve"
        ? "尚未合入，已退回原执行者排队修改，提交后需重新验收"
        : "已退回修改，原执行者正在排队";
    } else if (version && decision === "approve") {
      status = result.resumed ? "基线已变化，原执行者将合并修改并重新提交验收"
        : version.preview_only ? "已记录验收并回收环境" : "已合入集成分支";
    } else {
      status = decision === "approve"
        ? override ? "已记录例外验收，分支仍需手动合并" : "已通过验收（分支仍由你合并）"
        : decision === "request_changes" ? "已退回修改，将按意见重新提交" : "已驳回提交";
    }
    message.success(`${work.code} · ${status}`);
    reviewDrafts.value.delete(key);
    if (reviewKey.value === key) reviewOverride.value = false;
  });
}

async function decideReport(
  report: AgentReport,
  decision: "approve" | "reject" | "request_changes",
  note: string,
) {
  if (reportBusy.value.has(report.id)) return;
  reportBusy.value.add(report.id);
  const label = report.work_code || report.id;
  try {
    const result = await decideAgentReport(report.id, decision, note);
    const status = decision === "approve" ? "已批准"
      : decision === "request_changes" ? "已退回修改，将重新出方案" : "已拒绝";
    const queue = result.work_status === "queued" ? "，原执行者正在排队" : "";
    message.success(`${label} · ${status}${queue}`);
    await refreshWork(report.work_id);
  } catch (err) {
    const notice = `${label} · ${errorText(err)}`;
    if (phone.value && reportsOpen.value) sheetError.value = notice;
    else message.error(notice);
  } finally {
    reportBusy.value.delete(report.id);
  }
}

watch(() => availableProjects.value.map(p => p.id).join(","), () => {
  if (!createProject.value && availableProjects.value.length === 1) {
    createProject.value = availableProjects.value[0].id;
  }
});

function onWindowFocus() {
  if (selectedRef.value) void loadDetail();
}

onMounted(() => {
  window.addEventListener("focus", onWindowFocus);
  if (availableProjects.value.length === 1) createProject.value = availableProjects.value[0].id;
  void loadSessions();
  void loadWorks("load");
  void loadReports();
  void loadDetail();
  pollTimer = window.setInterval(() => {
    if (busy.value || creating.value || document.hidden) return;
    void loadSessions();
    void loadWorks("refresh");
    void loadReports();
    void loadDetail();
  }, 6000);
});

onBeforeUnmount(() => {
  window.removeEventListener("focus", onWindowFocus);
  alive = false;
  if (pollTimer !== undefined) window.clearInterval(pollTimer);
});
</script>

<template>
  <section class="page works-page" :class="{ inspecting: selectedRef }">
    <header v-if="!phone || !selectedRef" class="page-head">
      <div>
        <h1>任务</h1>
        <p class="page-sub">查看任务进度，审批方案或验收改动。</p>
      </div>
      <div class="page-head__side">
        <button type="button" class="btn" aria-label="刷新" :disabled="refreshing" @click="refreshAll">
          <Icon v-if="phone" name="refresh" />
          <template v-else>{{ refreshing ? "刷新中" : "刷新" }}</template>
        </button>
        <button v-if="canFile" type="button" class="btn btn--primary" @click="createOpen = !createOpen">
          <Icon name="add" :size="16" />{{ createOpen ? "收起" : phone ? "新建" : "新建任务" }}
        </button>
      </div>
    </header>

    <component :is="phone ? MobileSheet : 'div'" v-if="createOpen && canFile"
      :title="phone ? '新建任务' : undefined" @close="createOpen = false">
      <form class="card create" @submit.prevent="submitCreate">
        <header class="create__head">
          <div>
            <h3>新建任务</h3>
            <p>不经过对话，直接交给调度助手安排。</p>
          </div>
        </header>
        <div class="create__grid">
          <label class="field">
            标题
            <input v-model="createTitle" class="input" type="text" placeholder="一句话说清要做什么" maxlength="200" />
          </label>
          <label class="field">
            目标项目 / 仓库
            <select v-model="createProject" class="select" :required="projectRequired">
              <option v-if="availableProjects.length !== 1" value="">请选择目标仓库</option>
              <option v-for="project in availableProjects" :key="project.id" :value="project.id">
                {{ project.title }}
              </option>
            </select>
          </label>
          <label class="field">
            归属任务组（可选）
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
        <p v-if="sheetError" role="alert" class="callout">{{ sheetError }}</p>
        <div class="create__foot">
          <label class="toggle">
            <input v-model="createPlanFirst" type="checkbox" />
            <span class="toggle__track" aria-hidden="true"><span class="toggle__thumb"></span></span>
            <span>先出方案，再决定是否实施（推荐）</span>
          </label>
          <label v-if="createPlanFirst" class="field plan-approval">
            方案批准人
            <select v-model="createPlanApproval" class="select">
              <option value="human">必须由我批准（任务停在待确认）</option>
              <option value="router">由调度助手审核后实施</option>
            </select>
          </label>
          <div class="create__actions">
            <button type="button" class="btn" @click="createOpen = false">取消</button>
            <button type="submit" class="btn btn--primary" :disabled="creating || !createTitle.trim() || projectRequired">
              {{ creating ? "创建中" : "创建并安排" }}
            </button>
          </div>
        </div>
      </form>
    </component>
    <div v-if="phone && !selectedRef" class="quick-actions">
      <label class="search-box">
        <Icon name="search" :size="18" />
        <input v-model="search" type="search" placeholder="搜索任务" />
      </label>
      <button class="btn" @click="filtersOpen = true">
        <Icon name="filter" :weight="statusFilter || sessionFilter ? 'fill' : 'regular'" />
        {{ statusFilter ? workStatusLabel(statusFilter) : sessionFilter ? '已筛选' : '筛选' }}
      </button>
    </div>
    <button v-if="phone && openReports.length && !selectedRef" class="btn inbox" @click="reportsOpen = true">
      <Icon name="inbox" weight="duotone" />{{ openReports.length }} 条待确认 <Icon name="right" />
    </button>
    <component :is="phone ? MobileSheet : 'div'" v-if="openReports.length && !selectedRef && (!phone || reportsOpen)"
      :title="phone ? '待确认' : undefined" @close="reportsOpen = false">
      <section class="pending" aria-label="待确认">
        <h2 class="section-title">
          待确认
          <span class="chip chip--warn">{{ openReports.length }}</span>
        </h2>
        <p v-if="sheetError" role="alert" class="callout">{{ sheetError }}</p>
        <div class="pending__grid">
          <ReportCard
            v-for="report in openReports"
            :key="report.id"
            :report="report"
            :can-review="canReview"
            :busy="reportBusy.has(report.id)"
            @decide="decideReport"
          />
        </div>
      </section>
    </component>

    <component :is="phone ? MobileSheet : 'div'" v-if="!phone || filtersOpen"
      :title="phone ? '筛选任务' : undefined" @close="filtersOpen = false">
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
          <select class="select session-select" aria-label="任务组筛选" :value="sessionFilter" @change="onSessionFilterChange">
            <option value="">全部项目</option>
            <option v-for="session in sessions" :key="session.code" :value="session.code">
              {{ session.code }} · {{ session.title }}{{ session.status === "archived" ? "（已归档）" : "" }}
            </option>
          </select>
          <label v-if="!phone" class="search-box">
            <Icon name="search" :size="17" />
            <input v-model="search" type="search" placeholder="搜索编号、标题…" />
          </label>
        </div>
      </div>

      <div v-if="phone" class="filter-actions">
        <button class="btn" @click="applyFilter(''); applySessionFilter('')">重置</button>
        <button class="btn btn--primary" @click="filtersOpen = false">查看任务</button>
      </div>
    </component>

    <ErrorBar v-if="error" :message="error" @retry="loadWorks('load')" />

    <div class="split" :class="{ selected: selectedRef }">
      <div class="split__list">
        <div v-if="loading" class="callout" aria-busy="true">正在读取任务…</div>
        <div v-else-if="!filteredWorks.length" class="card">
          <EmptyState
            :title="search.trim() ? '没有匹配的任务' : statusFilter || sessionFilter ? '这个筛选下没有任务' : '还没有任务'"
            :description="
              search.trim()
                ? '换个关键词试试。'
                : statusFilter || sessionFilter
                  ? '换一个状态或项目看看。'
                  : '从对话安排任务，也可以直接新建。'
            "
          >
            <button v-if="canFile && !search.trim()" type="button" class="btn btn--primary btn--sm" @click="createOpen = true">
              新建任务
            </button>
            <button v-if="statusFilter || sessionFilter || search.trim()" type="button" class="btn btn--sm" @click="applyFilter(''); applySessionFilter(''); search = ''">
              清除筛选
            </button>
          </EmptyState>
        </div>
        <div v-else class="work-list">
          <button
            v-for="work in filteredWorks"
            :key="work.id"
            type="button"
            class="work-row"
            :title="work.code"
            :class="[{ on: selectedRef.toUpperCase() === work.code.toUpperCase() }, `work-row--${workTone(work.status)}`]"
            :aria-current="selectedRef.toUpperCase() === work.code.toUpperCase() ? 'true' : undefined"
            @click="openWork(work)"
          >
            <span class="work-row__top">
              <StatusTag :status="work.status" :label="workStatusLabel(work.status)" :tone="workTone(work.status)" />
              <span v-if="work.project_title || work.repository" class="chip">{{ work.project_title || work.repository }}</span>
              <span v-if="projectById.get(work.session_id)" class="muted">{{ projectById.get(work.session_id) }}</span>
            </span>
            <span class="work-row__title">{{ work.title }}</span>
            <span class="work-row__meta">
              <span class="mono">{{ work.code }}</span>
              <span>{{ formatShort(work.updated_at) }}</span>
              <span v-if="!phone && work.acceptance.length">{{ work.acceptance.length }} 条验收</span>
            </span>
          </button>
        </div>
      </div>

      <div class="split__detail">
        <button v-if="phone && selectedRef" class="back" @click="closeDetail"><Icon name="back" />任务列表</button>
        <div v-if="!selectedRef" class="card detail-empty">
          <EmptyState title="选一个任务" description="从左边选一个，查看它的方案、提交、会话和决策记录。" />
        </div>
        <div v-else-if="detailError">
          <ErrorBar :message="detailError" @retry="loadDetail" />
          <button class="btn" @click="closeDetail">返回列表</button>
        </div>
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
                <span v-if="detail.work.plan_first" class="chip">
                  先出方案 · {{ detail.work.plan_approval === "router" ? "调度助手审核" : "需本人批准" }}
                </span>
                <button type="button" v-if="!phone" class="btn--link detail__close" @click="closeDetail">返回列表</button>
              </div>
              <h2>{{ detail.work.title }}</h2>
              <p class="muted detail__meta">
                <template v-if="!phone">创建 {{ formatShort(detail.work.created_at) }} · </template>
                更新 {{ formatShort(detail.work.updated_at) }}
                <template v-if="detail.work.project_title || detail.work.repository">
                  · 目标 <strong>{{ detail.work.project_title || detail.work.repository }}</strong>
                </template>
                <template v-if="detail.project_session">
                  · 任务组
                  <router-link :to="`/works?session=${encodeURIComponent(detail.project_session.code)}`" class="detail__meta-link">
                    {{ detail.project_session.title }}
                  </router-link>
                </template>
                <template v-if="detail.thread">
                  · <router-link :to="`/chat/${detail.thread.id}`" class="detail__meta-link">来源对话</router-link>
                </template>
              </p>
            </div>
          </header>

          <p v-if="submission && submission.status === 'pending' && detail.work.status === 'review' && blocker"
            class="gate-banner" role="alert">
            <strong>{{ blocker.title }}</strong>
            <span>{{ blocker.hint }}</span>
            <button type="button" class="btn btn--sm" @click="scrollToReview">查看提交验收</button>
          </p>
          <p v-if="deliveryError" class="gate-banner" role="alert">
            <strong>交付环境不可用</strong>
            <span>{{ deliveryError }}</span>
          </p>
          <div v-if="delivery && submission && ['pending', 'approved'].includes(submission.status)" class="delivery">
            <strong>{{ deliveryHeading }} · {{ delivery.head_sha.slice(0, 8) }}</strong>
            <span v-if="delivery.state === 'ready' && delivery.expires_at" class="muted">
              {{ formatShort(delivery.expires_at) }} 回收
            </span>
            <span v-if="openedCurrentPreview" class="muted">已打开本次预览{{ delivery.preview_opened_by ? ' · ' + delivery.preview_opened_by : '' }}</span>
            <span v-else-if="delivery.reason" class="muted">{{ delivery.reason }}</span>
            <a v-if="previewLink" class="btn btn--primary" :href="previewLink" data-preview-link
               target="_blank" rel="noopener noreferrer" @click="schedulePreviewRefresh">进入验收 · 打开沙箱 ↗</a>
            <a v-if="delivery.pr_url" class="btn" :href="delivery.pr_url"
               target="_blank" rel="noopener noreferrer">查看改动 ↗</a>
            <button v-if="canReview && !deliveryError && ['waiting', 'preparing', 'preview_failed', 'expired', 'expire_failed'].includes(delivery.state)"
                    class="btn" :disabled="!!busy" @click="deliver('preview')">
              {{ busy === "preview" ? "启动中…" : "启动验收环境" }}
            </button>
            <button v-if="canReview && !deliveryError && submission.status === 'approved' &&
                      ['integrated', 'release_failed', 'releasing'].includes(delivery.state)"
                    class="btn" :disabled="!!busy" @click="deliver('release')">发布到生产环境</button>
          </div>
          <p v-if="detail.work.summary && (!phone || detailTab === 'overview')" class="detail__summary">{{ detail.work.summary }}</p>

          <div v-if="coordination && (!phone || detailTab === 'overview')" class="overlap-alert" role="note">
            <Icon name="link" :size="17" />
            <div>
              <strong>{{ coordination.title }}</strong>
              <p>{{ coordination.hint }}</p>
              <div v-for="item in coordination.items" :key="item.id" class="overlap-item">
                <router-link
                  :to="`/works/${encodeURIComponent(item.code)}`"
                  class="overlap-link"
                >
                  {{ item.code }} · {{ item.title }} · {{ workStatusLabel(item.status) }}
                </router-link>
                <strong v-if="item.issue">{{ item.issue }}</strong>
                <span v-if="item.paths">{{ item.paths }}</span>
                <p v-if="item.reason">{{ item.reason }}</p>
              </div>
            </div>
          </div>

          <nav class="detail-tabs" role="tablist" aria-label="任务视图">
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
            </button>
            <button
              type="button"
              role="tab"
              class="detail-tab"
              :class="{ on: detailTab === 'architecture' }"
              :aria-selected="detailTab === 'architecture'"
              @click="setDetailTab('architecture')"
            >
              架构改动
              <span v-if="workArch?.diagrams.length" class="detail-tab__count">{{ workArch.diagrams.length }}</span>
            </button>
            <button
              type="button"
              role="tab"
              class="detail-tab"
              :class="{ on: detailTab === 'ledger' }"
              :aria-selected="detailTab === 'ledger'"
              @click="setDetailTab('ledger')"
            >
              调度记录
              <span v-if="detail.decisions.length" class="detail-tab__count">{{ detail.decisions.length }}</span>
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
            <div v-if="canOperate" class="block">
              <button type="button" class="btn btn--sm correct-trigger" :disabled="!!busy" @click="openCorrect">修正规则并新建</button>
            </div>
          </div>

          <section v-if="correctOpen" class="correct-panel" aria-label="修正规则并新建">
            <header>
              <h4>修正规则并新建</h4>
              <small class="muted">原任务记录保留；确认后原任务若未结束会被取消，新任务使用下方确认后的规则。</small>
            </header>
            <div class="correct-compare">
              <div>
                <h5>原规则</h5>
                <p class="muted">允许范围：{{ (detail.work.scope.allow ?? []).join("、") || "未设置" }}</p>
                <p class="muted">禁止范围：{{ (detail.work.scope.deny ?? []).join("、") || "未设置" }}</p>
                <ul class="acceptance">
                  <li v-for="(item, index) in detail.work.acceptance" :key="index">{{ item }}</li>
                </ul>
              </div>
              <div>
                <h5>拟用规则</h5>
                <label class="field">标题<input v-model="correctTitle" class="input" maxlength="200" /></label>
                <label class="field">说明<textarea v-model="correctSummary" class="textarea" rows="2"></textarea></label>
                <label class="field">验收标准（每行一条）<textarea v-model="correctAcceptance" class="textarea" rows="3"></textarea></label>
                <label class="field">允许范围（逗号或换行分隔）<input v-model="correctAllow" class="input" /></label>
                <label class="field">禁止范围<input v-model="correctDeny" class="input" /></label>
                <label class="toggle">
                  <input v-model="correctPlanFirst" type="checkbox" />
                  <span class="toggle__track" aria-hidden="true"><span class="toggle__thumb"></span></span>
                  <span>先出方案</span>
                </label>
                <label v-if="correctPlanFirst" class="field">方案批准人
                  <select v-model="correctPlanApproval" class="select">
                    <option value="human">必须由我批准</option>
                    <option value="router">调度助手审核</option>
                  </select>
                </label>
                <p class="muted">将带入：原需求文本、目标仓库「{{ detail.work.project_title || detail.work.repository }}」，以及下方拟用规则。</p>
              </div>
            </div>
            <div class="correct-actions">
              <button type="button" class="btn" :disabled="correcting" @click="correctFor = ''">取消</button>
              <button type="button" class="btn btn--primary" :disabled="!!busy || !correctTitle.trim()" @click="submitCorrect">
                {{ correcting ? "创建中…" : "确认修正并新建" }}
              </button>
            </div>
          </section>

          <div v-if="detail.followups?.total" class="block followups" role="status">
            <h4>
              最近补充 ·
              <template v-if="pendingFollowups">{{ pendingFollowups }} 条等待送达</template>
              <template v-else>已送达，请核对实现结果</template>
            </h4>
            <div>{{ detail.followups.latest }}</div>
          </div>

          <div v-if="canOperate" class="detail__actions">
            <button
              v-if="detail.work.status === 'open'"
              type="button"
              class="btn btn--primary"
              :disabled="!!busy"
              @click="dispatchWork(detail.work)"
            >
              <Icon name="play" :size="17" />
              {{ busy === "dispatch" ? "分配中" : "分配执行" }}
            </button>
            <template v-if="canSteer">
              <input
                v-model="steerText"
                class="input steer-input"
                type="text"
                :placeholder="
                  detail.work.status === 'active'
                    ? '补充执行要求…'
                    : '补充说明，下次执行时生效…'
                "
                @keydown.enter.prevent="steerWork(detail.work)"
              />
              <button
                type="button"
                class="btn"
                :disabled="!!busy || !steerText.trim()"
                @click="steerWork(detail.work)"
              >
                发送
              </button>
            </template>
            <button
              v-if="detail.work.status !== 'done' && detail.work.status !== 'cancelled'"
              type="button"
              class="btn btn--danger detail__cancel"
              :disabled="!!busy"
              @click="cancelWork(detail.work)"
            >
              取消任务
            </button>
          </div>

          <section v-if="submission" id="submission-review" class="submission">
            <header class="submission__head">
              <h4>提交验收</h4>
              <StatusTag :status="submission.status" :label="submissionStatusLabel(submission.status)" />
            </header>
            <details class="fold">
              <summary>分支与提交编号</summary>
              <p class="muted sub-meta">
                分支 <span class="mono">{{ submission.branch || "—" }}</span>
                <template v-if="submission.head_sha">
                  · 提交 <span class="mono">{{ submission.head_sha.slice(0, 12) }}</span>
                </template>
                <template v-if="submission.base_sha">
                  · 基准 <span class="mono">{{ submission.base_sha.slice(0, 12) }}</span>
                </template>
              </p>
            </details>
            <ul v-if="submission.changed_files.length" class="files">
              <li v-for="file in submission.changed_files" :key="file" class="mono">{{ file }}</li>
            </ul>
            <details v-for="suite in audit?.independent" :key="suite.name" class="fold audit"
              :open="suite.state !== 'passed'">
              <summary>
                独立测试 · {{ suite.state === "uncertain" ? "待核对" : suite.state === "failed" ? "未通过" : "通过" }}
                <span v-if="suite.cases.length"> {{ suite.cases.filter(c => c.state === "passed").length }}/{{ suite.cases.length }}</span>
                <span class="muted"> · {{ suite.name }}</span>
              </summary>
              <p v-if="suite.source === 'reference'" class="muted">
                预期由独立参考程序计算
                <span v-if="suite.additional"> · 新增 {{ suite.additional }} 条扩展输入</span>
                <span v-if="suite.corrected?.length"> · 已纠正 {{ suite.corrected.length }} 条模型预期</span>
                <span v-if="suite.skipped"> · 跳过 {{ suite.skipped }} 条不适用的输入</span>
              </p>
              <p v-if="suite.reason" class="gate-warning">{{ suite.reason }}</p>
              <p v-if="suite.invalid" class="muted">已排除 {{ suite.invalid }} 条格式错误或重复的输入</p>
              <p v-if="suite.disputed?.length" class="muted">预期有分歧，未计入结果 · {{ suite.disputed.join("、") }}</p>
              <details v-for="(row, i) in suite.cases" :key="i" class="audit__row" :open="row.state === 'failed'">
                <summary>{{ row.state === "passed" ? "通过" : "不符" }} · {{ row.name }}</summary>
                <p>输入 <code>{{ JSON.stringify(row.input) }}</code></p>
                <p>预期 <code>{{ JSON.stringify(row.expected) }}</code></p>
                <p>实际 <code>{{ JSON.stringify(row.actual) }}</code></p>
              </details>
            </details>
            <details v-if="priorFailures.length" class="fold audit">
              <summary>此前退回的独立测试 · {{ priorFailures.length }} 条</summary>
              <details v-for="({ suite, row }, i) in priorFailures" :key="i" class="audit__row">
                <summary>{{ suite }} · {{ row.name }}</summary>
                <p>输入 <code>{{ JSON.stringify(row.input) }}</code></p>
                <p>预期 <code>{{ JSON.stringify(row.expected) }}</code></p>
                <p>当时结果 <code>{{ JSON.stringify(row.actual) }}</code></p>
              </details>
            </details>
            <details v-if="quality" class="fold audit code-review" :open="quality.state === 'failed'">
              <summary>
                代码审查 · {{ quality.state === "failed" ? "需核对" : "通过" }}
                <span v-if="quality.checks.some(c => c.verdict === 'advice')" class="muted"> · 有建议</span>
              </summary>
              <p class="muted">{{ quality.policies.length ? "规范依据 · " + quality.policies.join("、") : "仓库未提供审查规范，已按通用标准检查" }}</p>
              <details v-for="check in quality.checks" :key="check.area" class="audit__row" :open="check.verdict !== 'pass'">
                <summary>
                  <span :class="['chip', check.verdict === 'pass' ? 'chip--ok' : check.verdict === 'advice' ? '' : 'chip--bad']">
                    {{ verdicts[check.verdict] }}
                  </span>
                  {{ reviewAreas[check.area] }}
                </summary>
                <p>{{ check.reason }}</p>
                <p v-if="check.path" class="mono muted">{{ check.path }} · {{ check.removed ? "原文件" : "" }}第 {{ check.line }} 行</p>
                <pre v-if="check.excerpt">{{ check.excerpt }}</pre>
                <p v-if="check.rule" class="muted">依据 · {{ check.rule }}</p>
                <p v-if="check.fix">建议 · {{ check.fix }}</p>
              </details>
              <details v-if="previousIssues.length" class="audit__row history">
                <summary>此前退回的代码问题 · {{ previousIssues.length }} 项</summary>
                <div v-for="(issue, i) in previousIssues" :key="i">
                  <p>{{ issue.reason }}</p>
                  <p class="mono muted">{{ issue.path }} · 第 {{ issue.line }} 行</p>
                  <pre>{{ issue.excerpt }}</pre>
                  <p v-if="issue.rule">{{ issue.rule }}</p>
                </div>
              </details>
            </details>
            <p v-if="audit?.reason && (submission.status !== 'pending' || audit.reason !== blocker?.title)" class="gate-warning">
              {{ audit.reason }}
            </p>
            <details v-if="audit" class="fold audit" :open="!!gaps.length">
              <summary>
                需求复核 · {{ gaps.length ? gaps.length + " 项待核对" : audit.items.length ? "已覆盖" : "待核对" }}
                <span v-if="audit.repairs" class="muted"> · 自动返工 {{ audit.repairs }} 次</span>
              </summary>
              <details v-for="item in audit.items" :key="item.id" class="audit__row" :open="item.state !== 'met'">
                <summary>
                  <span :class="['chip', item.state === 'met' ? 'chip--ok' : 'chip--bad']">
                    {{ item.state === "met" ? "已覆盖" : item.state === "missing" ? "有遗漏" : "待确认" }}
                  </span>
                  {{ item.criterion }}
                </summary>
                <p>{{ item.evidence }}</p>
                <pre v-if="item.excerpt">{{ item.excerpt }}</pre>
              </details>
            </details>
            <div class="check-grid">
              <div class="check-card">
                <div class="check-card__head">
                  <StatusTag :status="testState" :label="verificationLabel(testState)" />
                  <span class="muted check-card__label">测试检查</span>
                  <button
                    v-if="canRerunVerification"
                    type="button"
                    class="btn btn--sm"
                    :disabled="!!busy"
                    @click="rerunVerify(detail.work)"
                  >
                    {{ busy === "verify" ? "验证中" : "重新验证" }}
                  </button>
                </div>
                <template v-if="latestCheck?.checks">
                  <details v-for="check in latestCheck.checks" :key="check.name" class="fold suite">
                    <summary>
                      {{ check.name === "baseline" ? "基础检查" : check.name }}
                      <StatusTag :status="check.state" :label="verificationLabel(check.state)" />
                    </summary>
                    <pre>{{ check.command }}{{ "\n" }}{{ check.log_tail }}</pre>
                  </details>
                  <p v-if="latestCheck.uncovered?.length" class="check-card__violations">
                    未覆盖
                    <span v-for="file in latestCheck.uncovered" :key="file" class="chip chip--bad mono">{{ file }}</span>
                  </p>
                  <p v-else-if="!submission.changed_files?.length" class="check-card__meta">没有可验收的文件改动</p>
                </template>
                <template v-else>
                  <p v-if="latestCheck?.command" class="mono muted check-card__cmd">{{ latestCheck.command }}</p>
                  <p v-else-if="testState === 'skipped'" class="muted check-card__meta">没有配置验证命令</p>
                  <p v-if="latestCheck?.exit_code != null" class="muted check-card__meta">退出码 {{ latestCheck.exit_code }}</p>
                </template>
              </div>
              <div class="check-card">
                <div class="check-card__head">
                  <StatusTag :status="scopeState" :label="verificationLabel(scopeState)" />
                  <span class="muted check-card__label">范围检查</span>
                </div>
                <p v-if="scopeViolations.length" class="check-card__violations">
                  <span v-for="file in scopeViolations" :key="file" class="chip chip--bad mono">{{ file }}</span>
                </p>
                <p class="muted check-card__meta">
                  允许：{{ (detail.work.scope.allow ?? []).join("、") || "未设置" }}
                  <template v-if="detail.work.scope.deny?.length"> · 禁止：{{ detail.work.scope.deny.join("、") }}</template>
                </p>
                <p v-if="scopeViolations.length" class="muted check-card__meta">
                  改动文件不在允许范围内。可以退回修改，或确认新规则后新建任务。
                </p>
                <button v-if="scopeViolations.length && canOperate" type="button" class="btn btn--sm" @click="openCorrect">
                  修正范围并新建
                </button>
              </div>
            </div>
            <p v-if="blocker && submission.status === 'pending'" class="gate-warning" role="status">
              {{ blocker.title }} {{ blocker.hint }}
            </p>
            <details v-if="verificationLog" class="fold">
              <summary>{{ rerunVerification ? "首次验证日志" : "验证日志" }}</summary>
              <pre>{{ verificationLog }}</pre>
            </details>
            <template v-if="rerunVerification">
              <p class="verify verify--rerun">
                <span class="muted">最近一次重新验证</span>
                <StatusTag
                  :status="rerunVerification.state ?? 'missing'"
                  :label="verificationLabel(rerunVerification.state ?? '')"
                />
                <span v-if="rerunVerification.command && !rerunVerification.checks" class="mono muted">{{ rerunVerification.command }}</span>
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
              <summary>实现说明</summary>
              <pre class="pre--text">{{ submission.summary }}</pre>
            </details>

            <div v-if="submission.status === 'pending' && canReview" :key="reviewKey" class="decide">
              <textarea
                v-model="reviewNote"
                class="textarea"
                rows="2"
                :placeholder="
                  gateBlocked && !delivery
                    ? '退回修改或越过门禁时请说明原因'
                    : '退回修改时请写清楚要改什么'
                "
                :disabled="!!busy"
              ></textarea>
              <label v-if="gateBlocked && !delivery" class="decide__override">
                <input v-model="reviewOverride" type="checkbox" :disabled="!!busy" />
                <span>仍然通过验收（需说明理由，将记入调度记录）</span>
              </label>
              <p v-if="deliveryError" class="muted hint-inline">{{ deliveryError }}</p>
              <p v-else-if="delivery" class="muted hint-inline">
                <template v-if="delivery.state === 'ready' && !openedCurrentPreview">请先打开本次预览并核对交互。</template>
                <template v-if="delivery.preview_only">通过后只记录验收结论并回收沙箱，不合入分支。</template>
                <template v-else>通过后将把 {{ delivery.head_sha.slice(0, 8) }} 合入集成分支，发布需单独确认。基线变化时会退回修改并重新验收。</template>
              </p>
              <p v-else class="muted hint-inline">
                通过验收只记录结论。退回修改后，原执行者会按你的意见重新提交。
              </p>
              <div class="decide__actions">
                <button
                  type="button"
                  class="btn btn--primary"
                  :disabled="!!busy || !canIntegrate"
                  :title="approveTitle"
                  @click="reviewWork('approve')"
                >
                  {{ delivery && !delivery.preview_only ? "通过并合入集成分支" : "通过验收" }}
                </button>
                <button
                  type="button"
                  class="btn"
                  :disabled="!!busy || !!deliveryError"
                  @click="reviewWork('request_changes')"
                >
                  退回修改
                </button>
                <button
                  type="button"
                  class="btn btn--danger"
                  :disabled="!!busy || !!deliveryError"
                  @click="reviewWork('reject')"
                >
                  驳回
                </button>
              </div>
            </div>
            <p v-else-if="submission.status !== 'pending'" class="muted resolved-line">
              {{
                submission.status === "approved"
                  ? "已通过验收"
                  : submission.status === "rejected"
                    ? "已驳回"
                    : "已退回修改，正在按意见修改并会重新提交"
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
                :busy="reportBusy.has(report.id)"
                @decide="decideReport"
              />
            </div>
          </section>
          </template>

          <template v-else-if="detailTab === 'trace'">
            <WorkTrace :key="detail.work.id" :detail="detail" />
          </template>

          <template v-else-if="detailTab === 'architecture'">
            <section class="trace-section">
              <div class="trace-section__head">
                <h4>架构改动</h4>
                <span v-if="workArch" class="chip">{{ workArch.modeled ? "建模已就绪" : "基于原代码" }}</span>
              </div>
              <p v-if="archLoading" class="muted trace-empty">读取架构改动…</p>
              <p v-else-if="archError" class="muted trace-empty">
                {{ archError }} <button type="button" class="btn btn--sm" @click="refreshAll">刷新任务</button>
              </p>
              <template v-else-if="workArch">
                <p v-if="workArch.diagrams.length" class="muted arch-note">
                  本次任务的提交改动了 {{ workArch.summary.diagrams }} 张架构图
                  <template v-if="workArch.modeled"> · 改动时架构建模已完成，Agent 以图谱为结构真源</template>
                  <template v-else> · 改动时架构建模未完成，Agent 基于原代码工作</template>
                  · +{{ workArch.summary.added_lines }} −{{ workArch.summary.removed_lines }}
                  批注 +{{ workArch.summary.annotations_added }} / 解决 {{ workArch.summary.annotations_resolved }}
                  <template v-if="workArch.base_revision || workArch.after_revision">
                    · 图谱修订 <code>{{ workArch.base_revision || "—" }}</code> → <code>{{ workArch.after_revision || "—" }}</code>
                  </template>
                </p>
                <ArchitectureDiff
                  :diagrams="workArch.diagrams"
                  :selected="archDiagram"
                  empty-text="该任务的提交没有改动 .arch 下的架构模型。"
                />
                <div v-if="workArch.history.length > 1" class="arch-history">
                  <h5>提交历史</h5>
                  <ul>
                    <li v-for="item in workArch.history" :key="item.submission_id">
                      <span class="mono muted">{{ formatShort(item.created_at) }}</span>
                      <span class="mono">{{ item.head_sha.slice(0, 8) }}</span>
                      <span>{{ item.summary.diagrams }} 图 · +{{ item.summary.added_lines }} −{{ item.summary.removed_lines }}</span>
                      <span class="muted">{{ item.summary.modeled ? "建模已就绪" : "基于原代码" }}</span>
                    </li>
                  </ul>
                </div>
              </template>
              <p v-else class="muted trace-empty">还没有架构改动记录。</p>
            </section>
          </template>

          <template v-else>
            <section class="trace-section">
              <div class="trace-section__head">
                <h4>调度记录</h4>
                <span class="chip">{{ detail.decisions.length }} 条</span>
              </div>
              <ul v-if="detail.decisions.length" class="ledger ledger--full">
                <li v-for="item in detail.decisions" :key="item.id" :class="{ failed: item.result.ok === false }">
                  <span class="mono muted">{{ formatShort(item.created_at) }}</span>
                  <span class="ledger__actor">{{ actorLabel(item.actor) }}</span>
                  <span class="ledger__action">{{ actionLabel(item.action) }}</span>
                  <span class="ledger__result">{{ decisionResultLabel(item) }}</span>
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
.correct-panel{margin:14px 0 18px;padding:14px;border:1px solid var(--line-strong);border-radius:12px;background:var(--bg-sunken);display:grid;gap:12px}
.correct-panel h4,.correct-panel h5{margin:0}
.correct-compare{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.4fr);gap:16px}
.correct-compare .field{display:grid;gap:5px;margin-bottom:8px;font-size:12.5px;color:var(--muted)}
.correct-actions{display:flex;justify-content:flex-end;gap:8px}
.correct-trigger{margin-top:8px}
.plan-approval{max-width:320px}
@media (max-width:720px){.correct-compare{grid-template-columns:1fr}}
.gate-banner{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px;margin:12px 0 0;padding:10px 12px;border:1px solid rgba(240,138,155,.55);border-radius:10px;background:rgba(240,138,155,.08);font-size:13px;line-height:1.55}
.gate-banner strong{color:var(--bad)}
.gate-banner span{color:var(--text-soft);flex:1 1 260px}
.gate-banner, .gate-warning { overflow-wrap: anywhere; }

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
  gap: 0;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  overflow: hidden;
}

.work-row {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 5px;
  width: 100%;
  padding: 11px 13px 10px 15px;
  border: 0;
  border-bottom: 1px solid var(--line);
  background: var(--bg-elevated);
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  overflow-wrap: anywhere;
}

.work-row:hover { background: var(--bg-hover); }
.work-row.on { background: var(--accent-soft); box-shadow: inset 3px 0 var(--accent); }
.work-row__top {
  font-size: 12px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.work-row__title {
  order: -1;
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

.detail__hero-main { flex: 1; min-width: 0; overflow-wrap: anywhere; }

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
  white-space: nowrap;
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

.overlap-alert > div {
  min-width: 0;
}

.overlap-alert strong {
  font-weight: 680;
}

.overlap-alert p {
  margin: 3px 0 0;
  color: var(--text-soft);
}

.overlap-item {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 8px;
  overflow-wrap: anywhere;
  margin-top: 5px;
}

.overlap-item p {
  flex-basis: 100%;
  margin: 0;
}

.overlap-link {
  display: inline-block;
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

.followups {
  white-space: pre-line;
  overflow-wrap: anywhere;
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
  background: var(--bg-elevated);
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

.audit {
  overflow-wrap: anywhere;
}
.audit__row {
  border-top: 1px solid var(--line);
  margin-top: 8px;
  padding-top: 8px;
  line-height: 1.6;
}
.audit__row p {
  overflow-wrap: anywhere;
  margin: 5px 0;
}
.audit__row .chip {
  margin-right: 5px;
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

.suite summary {
  overflow-wrap: anywhere;
  padding: 5px 0;
}
.suite summary > :last-child {
  margin-left: 6px;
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

.delivery {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
  font-size: 13px;
  padding: 10px 0;
  border-bottom: 1px solid var(--line);
}

.delivery strong {
  margin-right: auto;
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

  .inspecting .toolbar, .inspecting .page-head { display: none; }
  .toolbar__right { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); width: 100%; }
  .toolbar__right .select, .toolbar__right .search-box { width: 100%; min-width: 0; }
  .split.selected .split__list, .split:not(.selected) .split__detail { display: none; }
  .work-list { overflow: auto; }

}

@media (max-width: 720px) {
  .inspecting .detail { padding: 14px; }
  .detail-tabs { max-width: 100%; flex-wrap: wrap; }
  .create__grid {
    grid-template-columns: 1fr;
  }


  .ledger li {
    grid-template-columns: 76px 1fr;
  }

  .ledger__action,
  .ledger__result {
    grid-column: 2;
  }
}
@media (max-width: 800px) {
  .quick-actions, .filter-actions { display: flex; gap: 8px; }
  .quick-actions .search-box { flex: 1; min-width: 0; height: 40px; border-color: var(--line); }
  .quick-actions input { font-size: 16px; }
  .quick-actions .btn { flex: none; }
  .inbox { color: var(--warn); justify-content: flex-start; background: var(--warn-soft); border: 0; }
  .inbox svg:last-child { margin-left: auto; }
  .toolbar__seg { display: grid; grid-template-columns: repeat(3, 1fr); width: 100%; }
  .toolbar__right { display: block; }
  .toolbar__right .session-select { max-width: none; font-size: 16px; }
  .filter-actions { margin-top: 18px; }
  .filter-actions button { flex: 1; }
  .create { padding: 0; border: none; }
  .create__head, .pending h2 { display: none; }
  .create__foot { flex-wrap: wrap; }
  .create__actions { width: 100%; }
  .create__actions button { flex: 1; }
  .create__grid .field { min-width: 0; }
  .work-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; padding: 12px; }
  .work-row__title { font-size: 15px; grid-column: 1/-1; }
  .work-row__meta { font-size: 12px; }
  .work-row:last-child { border: 0; }
  .work-row:active { background: var(--bg-hover); }
  .back { position: sticky; top: 0; width: 100%; z-index: 2; display: flex; align-items: center; font-size: 15px; font-weight: 600; color: var(--text); border: 0; gap: 5px; padding: 0; height: 50px; background: var(--bg); }
  .inspecting .detail { gap: 12px; }
  .detail__hero h2 { font-size: 18px; }
  .detail-tabs { width: 100%; }
  .detail-tab { flex: 1; padding: 7px 2px; justify-content: center; }
  .detail-tab__count { display: none; }
  .work-row__top { min-width: 0; }
  .work-row__top .muted { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .detail__actions { flex-wrap: wrap; }
  .check-grid { grid-template-columns: 1fr; }
  .detail__meta-link { white-space: normal; overflow-wrap: anywhere; }
}

.arch-note {
  margin: 0 0 10px;
  line-height: 1.7;
  font-size: 12.5px;
}
.arch-history {
  margin-top: 12px;
}
.arch-history h5 {
  margin: 0 0 6px;
  font-size: 12px;
  color: var(--muted);
}
.arch-history ul {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 4px;
  font-size: 12px;
}
.arch-history li {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: baseline;
}
</style>
