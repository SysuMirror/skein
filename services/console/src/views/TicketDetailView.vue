<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { NSkeleton, useDialog, useMessage } from "naive-ui";
import {
  ApiError,
  cancelTicket,
  fetchNodes,
  fetchTicket,
  fetchWorker,
  followupVerdict,
  probeRepoBaseline,
  request,
  reviewTicket,
  type Dispatch,
  type NodeRecord,
  type Receipt,
  type TicketDetailResponse,
  type WorkerRecord,
  type WorkerTurn,
} from "../api";
import {
  dispatchStatusLabel,
  sourceLabel,
  ticketStatusLabel,
  triggerStatusLabel,
  verificationLabel,
  workerStatusLabel,
} from "../labels";
import ErrorBar from "../components/ErrorBar.vue";
import FollowupComposer from "../components/FollowupComposer.vue";
import RepoTargetPicker from "../components/RepoTargetPicker.vue";
import StatusTag from "../components/StatusTag.vue";
import { useLiveStore } from "../live";
import { useConsoleStore } from "../store";
import { formatElapsed, formatShort } from "../time";

interface DispatchResult {
  ok: boolean;
  reason?: string;
  repo_targets?: string[];
}

const DISPATCH_ERRORS: Record<string, string> = {
  no_node: "没有在线机器能接这个仓库",
  repo_target_required: "请选择仓库",
  node_not_connected: "机器刚才掉线了，稍后再试",
  already_dispatched: "这张单已经在做了",
  ticket_not_found: "工单不存在",
};

const REVIEW_CONFLICTS: Record<string, string> = {
  review_changed: "你打开确认框之后，这张单出现了新的执行结果。已刷新，请确认最新候选后再操作。",
  ticket_not_in_review: "这张单已经不在待验收状态，已刷新。",
  verification_required: "这次交付没有可用的通过检查，不能验收；可以驳回。",
  control_verification_required: "控制面的独立复核还没有通过，不能验收；可以驳回或等复核完成。",
  delivery_required: "这次交付还没有成功推送到远端，不能验收；可以驳回或等恢复。",
  pr_required: "草稿 PR 还没有记录到，不能验收；稍后刷新再试。",
  followup_pending: "这张单还有后续正在交给执行，等它完成后再验收；现在可以驳回。",
  scope_violation: "这次交付改动了工单范围之外的文件，不能验收；可以先要求修改，或更新工单范围后再验收。",
  scope_unverified: "这张工单设有范围规则，但节点没有报告改动文件列表，无法校验范围，不能验收。",
};

const route = useRoute();
const router = useRouter();
const dialog = useDialog();
const message = useMessage();
const store = useConsoleStore();
const live = useLiveStore();

const detail = ref<TicketDetailResponse | null>(null);
const repoTargets = ref<string[]>([]);
const loading = ref(true);
const error = ref<string | null>(null);
const actionError = ref<string | null>(null);
const acting = ref<"approve" | "reject" | "request_changes" | "dispatch" | "cancel" | null>(null);
const baselineBusy = ref<string | null>(null);
const requestingChanges = ref(false);
const changeComment = ref("");
const picker = ref<{ targets: string[] } | null>(null);
let alive = true;
let loadSeq = 0;
let poll: number | undefined;

const ticket = computed(() => detail.value?.ticket ?? null);
const delivery = computed<Receipt | null>(() => detail.value?.receipt ?? null);
const deliveryStatus = computed(() => {
  const item = delivery.value;
  if (!item) return "missing";
  if (item.reported_by === "node" && item.state === "passed") {
    if (item.control_state === "failed") return "failed";
    if (item.control_state !== "passed") return "warn";
  }
  return item.state;
});
const deliveryLabel = computed(() => {
  const item = delivery.value;
  if (!item) return "";
  if (item.reported_by === "node" && item.state === "passed") {
    if (item.control_state === "passed") return "节点与控制面均通过";
    if (item.control_state === "failed") return "控制面复核未通过";
    if (item.control_state === "pending") return "控制面复核中";
    return "节点声称通过";
  }
  return verificationLabel(item.state);
});
const deliveryNote = computed(() => {
  const item = delivery.value;
  if (!item) return "";
  if (item.reported_by !== "node") {
    return item.control_state === "passed" ? "控制面独立复核" : "";
  }
  if (item.control_state === "passed") return "节点上报，控制面已独立复核";
  if (item.control_state === "failed") return "节点声称通过，但控制面复核失败";
  if (item.control_state === "pending") return "节点上报，控制面正在复核";
  if (item.control_state === "error") return "节点上报，控制面复核出错";
  return "节点上报，控制面未复核";
});
const review = computed(() => detail.value?.review ?? null);
const candidate = computed(() => review.value?.candidate ?? null);
const status = computed(() => ticket.value?.status ?? "");
const mode = computed<"review" | "revising" | "dispatch" | "cancel" | "none">(() => {
  if (status.value === "review") return "review";
  if (status.value === "revising") return "revising";
  if (status.value === "staged") return "dispatch";
  if (status.value === "assigned" || status.value === "running") return "cancel";
  return "none";
});
const canOperate = computed(() => store.can("ticket.operate"));
const canReview = computed(() => store.can("ticket.review"));
const followupPending = computed(() => review.value?.pending_followup === true);
const verificationMissing = computed(() => {
  const policy = review.value;
  return !!policy && policy.require_verification && policy.verification_state !== "passed";
});
const controlVerificationMissing = computed(() => {
  const policy = review.value;
  return (
    !!policy &&
    policy.require_control_verification &&
    policy.control_verification_state !== "passed"
  );
});
const scopeBlocked = computed(() => {
  const scope = delivery.value?.scope;
  return !!scope && scope.restricted && !scope.ok;
});
const canApprove = computed(
  () =>
    mode.value === "review" &&
    review.value != null &&
    !followupPending.value &&
    !verificationMissing.value &&
    !controlVerificationMissing.value &&
    !scopeBlocked.value,
);
const decisionEyebrow = computed(() => {
  if (mode.value === "review") return canReview.value ? "这一步由你决定" : "等管理员验收";
  if (mode.value === "revising") return "正在修改";
  if (mode.value === "dispatch") return "还没派出去";
  if (mode.value === "cancel") return "正在做";
  return "已经结束";
});
const reviewHeadline = computed(() => {
  if (followupPending.value) return "有后续正在交给执行";
  if (verificationMissing.value) return "还不能验收：没有一次通过的检查";
  if (controlVerificationMissing.value) return "还不能验收：控制面的独立复核没有通过";
  if (scopeBlocked.value) {
    return delivery.value?.scope?.unverified
      ? "还不能验收：范围无法校验"
      : "还不能验收：改动超出了工单范围";
  }
  return canReview.value ? "验收这次交付" : "这次交付可以验收";
});
const reviewCopy = computed(() => {
  if (followupPending.value) {
    return "这张单还有后续正在交给执行，等它完成后再验收；也可以先驳回。";
  }
  if (verificationMissing.value) {
    return "等机器完成一次通过检查后，再回来验收。";
  }
  if (controlVerificationMissing.value) {
    return review.value?.control_verification_state === "pending"
      ? "控制面正在独立复核这次提交，等复核完成后再回来验收。"
      : "节点报告与控制面的独立复核不一致或缺失，不能验收；可以驳回。";
  }
  if (scopeBlocked.value) {
    return delivery.value?.scope?.unverified
      ? "这张工单设有范围规则，但节点没有报告改动文件列表，无法校验是否越界；可以驳回。"
      : "这次交付改动了工单范围之外的文件（见交付证据）；可以先「请求修改」让它撤回，或驳回。";
  }
  return canReview.value
    ? "通过只代表你接受这次交付，不会合入代码；PR 仍是草稿。"
    : "验收由管理员完成；通过不会合入代码，PR 仍是草稿。";
});
const prUrl = computed(() => delivery.value?.pr_url ?? "");
const scopeRules = computed(() => {
  const rules = ticket.value?.scope;
  if (!rules) return "";
  const allow = (rules.allow ?? []).filter(Boolean);
  const deny = (rules.deny ?? []).filter(Boolean);
  const parts: string[] = [];
  if (allow.length) parts.push(`只允许：${allow.join("、")}`);
  if (deny.length) parts.push(`不得改动：${deny.join("、")}`);
  return parts.join("；");
});
const prBase = computed(() => delivery.value?.pr_base ?? "");
const prError = computed(() => delivery.value?.pr_error ?? "");
const prRetryNote = computed(() => {
  const deliveryValue = delivery.value;
  if (!deliveryValue || !deliveryValue.pushed || prUrl.value) return "";
  const count = deliveryValue.pr_retry_count ?? 0;
  if (count > 0) {
    const next = deliveryValue.pr_next_attempt_at ?? 0;
    return next > 0
      ? `草稿 PR 创建失败已重试 ${count} 次，下次自动重试 ${formatShort(next, "无")}。`
      : `草稿 PR 创建失败已重试 ${count} 次，等待下一次自动重试。`;
  }
  return "";
});
const candidateLabel = computed(() => {
  const value = candidate.value;
  if (!value) return "";
  const head = value.head_sha ? value.head_sha.slice(0, 12) : "无 head";
  return `${value.dispatch_id.slice(0, 8)} · ${head}`;
});
const triggerTimeline = computed(() => detail.value?.triggers ?? []);

/* 执行：当前或最近一次派工、对应执行会话与最近转录 */
const latestDispatch = computed<Dispatch | null>(() => detail.value?.dispatches[0] ?? null);
const activeWorker = computed<WorkerRecord | null>(() => {
  const dispatchValue = latestDispatch.value;
  const workers = detail.value?.workers ?? [];
  if (dispatchValue) {
    const match = workers.find((worker) => worker.id === dispatchValue.worker_id);
    if (match) return match;
  }
  return workers[0] ?? null;
});
const progressInfo = computed<{ message: string; pct: number | null; at: number | null }>(() => {
  const raw = latestDispatch.value?.progress;
  if (!raw || typeof raw !== "object") return { message: "", pct: null, at: null };
  const record = raw as Record<string, unknown>;
  const parts: string[] = [];
  if (typeof record.step === "string" && record.step) parts.push(record.step);
  if (typeof record.message === "string" && record.message) parts.push(record.message);
  const pct =
    typeof record.pct === "number" && Number.isFinite(record.pct)
      ? Math.max(0, Math.min(100, Math.round(record.pct)))
      : null;
  const at = typeof record.at === "number" && Number.isFinite(record.at) ? record.at : null;
  return { message: parts.join(" · "), pct, at };
});
// A running dispatch whose last progress report is this old is worth a second look.
const STALL_AFTER_S = 300;
const now = ref(Date.now() / 1000);
const stalledFor = computed(() => {
  const current = latestDispatch.value;
  if (!current || !["pending", "created", "dispatched"].includes(current.state)) return 0;
  const last = progressInfo.value.at ?? current.updated_at;
  return Math.max(0, now.value - last);
});
const progressStalled = computed(() => stalledFor.value >= STALL_AFTER_S);
const execTurns = ref<WorkerTurn[]>([]);
let turnsWorker = "";

async function loadExecutionTurns(workerId: string) {
  if (!workerId || turnsWorker === workerId) return;
  turnsWorker = workerId;
  try {
    const body = await fetchWorker(workerId);
    if (!alive) return;
    execTurns.value = body.turns.slice(-2);
  } catch {
    // 转录只是执行区的增强信息，读取失败不打扰主流程
  }
}

const DECISION_LABELS: Record<string, string> = {
  approve: "验收通过",
  reject: "驳回",
  request_changes: "请求修改",
  accepted: "接受跟进",
  rejected: "不接受跟进",
};

const BINDING_MODE_LABELS: Record<string, string> = {
  write: "写模式（可派工）",
  read: "只读",
};

function decisionLabel(value: string): string {
  return DECISION_LABELS[value] ?? value;
}

function bindingModeLabel(value: string): string {
  return BINDING_MODE_LABELS[value] ?? value;
}

const threadLinks = computed(() => detail.value?.links ?? []);
const decisions = computed(() => detail.value?.decisions ?? []);
const verdictBusy = ref<string | null>(null);
// Latest accept/reject verdict per follow-up trigger, from the decision ledger.
const followupVerdicts = computed(() => {
  const map = new Map<string, string>();
  for (const item of decisions.value) {
    if (item.kind !== "followup" || !item.source_trigger_id) continue;
    if (!map.has(item.source_trigger_id)) map.set(item.source_trigger_id, item.decision);
  }
  return map;
});
function baselineStateLabel(state: string): string {
  const labels: Record<string, string> = {
    passed: "通过",
    failed: "失败",
    timeout: "超时",
    error: "出错",
    skipped: "未配置",
  };
  return labels[state] ?? state ?? "—";
}

function formatMs(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return "";
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms)}ms`;
}

async function reprobe(target: string) {
  if (baselineBusy.value) return;
  baselineBusy.value = target;
  actionError.value = null;
  try {
    const result = await probeRepoBaseline(target);
    if (result.ok) message.success("已请节点重新体检，稍后刷新查看结果");
    else message.warning("当前没有能体检这个仓库的在线节点");
  } catch (err) {
    actionError.value = err instanceof Error && err.message ? err.message : "请求体检失败";
  } finally {
    baselineBusy.value = null;
  }
}

async function setFollowupVerdict(triggerId: string, decision: "accepted" | "rejected") {
  if (!ticket.value || verdictBusy.value) return;
  verdictBusy.value = triggerId;
  actionError.value = null;
  try {
    await followupVerdict(ticket.value.id, triggerId, decision);
    message.success(decision === "accepted" ? "已接受这条跟进" : "已标记为不接受");
    await load();
  } catch (err) {
    actionError.value =
      err instanceof Error && err.message ? err.message : "记录跟进结论失败";
  } finally {
    verdictBusy.value = null;
  }
}
const threadContext = computed(() => detail.value?.thread_context ?? null);
const threadTickets = computed(() => threadContext.value?.tickets ?? []);
const canFollowup = computed(
  () =>
    canOperate.value &&
    (mode.value === "review" || mode.value === "revising" || mode.value === "cancel"),
);

function jsonText(value: unknown): string {
  if (value == null) return "无";
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (!trimmed) return "无";
    try {
      return JSON.stringify(JSON.parse(trimmed) as unknown, null, 2);
    } catch {
      return value;
    }
  }
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function extractTargets(nodes: readonly NodeRecord[]): string[] {
  const targets = new Set<string>();
  for (const node of nodes) {
    if (node.status !== "online") continue;
    for (const target of node.repo_targets ?? []) targets.add(target);
  }
  return [...targets].sort();
}

async function load() {
  const id = typeof route.params.id === "string" ? route.params.id : "";
  if (!id) return;
  const seq = ++loadSeq;
  loading.value = true;
  error.value = null;
  try {
    const body = await fetchTicket(id);
    if (!alive || seq !== loadSeq) return;
    detail.value = body;
    const worker = activeWorker.value;
    if (worker) void loadExecutionTurns(worker.id);
    repoTargets.value = [];
    if (body.ticket.status !== "staged" || !canOperate.value) return;
    const snapNodes = live.snapshot?.topology.nodes;
    if (Array.isArray(snapNodes)) {
      repoTargets.value = extractTargets(snapNodes);
    } else {
      const nodeList = await fetchNodes();
      if (!alive || seq !== loadSeq) return;
      repoTargets.value = extractTargets(nodeList.nodes);
    }
  } catch (err) {
    if (!alive || seq !== loadSeq) return;
    error.value = err instanceof Error && err.message ? err.message : "读取工单失败";
  } finally {
    if (alive && seq === loadSeq) loading.value = false;
  }
}

async function sendDispatch(target: string) {
  if (!ticket.value || acting.value) return;
  acting.value = "dispatch";
  actionError.value = null;
  try {
    const result = await request<DispatchResult>(
      `/internal/tickets/${encodeURIComponent(ticket.value.id)}/dispatch?repo_target=${encodeURIComponent(target)}`,
      { method: "POST" },
    );
    if (!result.ok) {
      if (result.reason === "repo_target_required" && result.repo_targets?.length) {
        picker.value = { targets: result.repo_targets };
        return;
      }
      throw new Error(DISPATCH_ERRORS[result.reason ?? ""] ?? result.reason ?? "派工失败");
    }
    message.success(`已派给 ${target}，正在做`);
    await load();
  } catch (err) {
    actionError.value = err instanceof Error && err.message ? err.message : "派工失败";
  } finally {
    acting.value = null;
  }
}

function dispatch() {
  if (acting.value) return;
  if (!repoTargets.value.length) {
    actionError.value = "还没有在线机器，先接入一台机器再派工。";
    return;
  }
  if (repoTargets.value.length === 1) {
    void sendDispatch(repoTargets.value[0]);
    return;
  }
  picker.value = { targets: repoTargets.value };
}

function pickTarget(target: string | null) {
  picker.value = null;
  if (target) void sendDispatch(target);
}

interface ReviewTarget {
  ticketId: string;
  candidateId: string;
  dispatchId: string;
  headSha: string;
}

/** Freeze what the reviewer is confirming now; an SSE or poll refresh cannot swap it. */
function reviewTarget(): ReviewTarget {
  return {
    ticketId: ticket.value?.id ?? "",
    candidateId: candidate.value?.candidate_id ?? "",
    dispatchId: candidate.value?.dispatch_id ?? "",
    headSha: candidate.value?.head_sha ?? "",
  };
}

function approve() {
  if (!ticket.value || !canApprove.value || acting.value) return;
  const target = reviewTarget();
  dialog.warning({
    title: "标为已验收？",
    content: "这只会把工单标成已验收，不会合入代码；PR 仍然是草稿。",
    positiveText: "标为已验收",
    negativeText: "取消",
    showIcon: false,
    onPositiveClick: () => runReview("approve", target),
  });
}

function reject() {
  if (!ticket.value || acting.value) return;
  const staged = ticket.value.status === "staged";
  const target = reviewTarget();
  dialog.warning({
    title: staged ? "关闭这张工单？" : "驳回这张工单？",
    content: staged
      ? "状态会变为已驳回，不会派给机器；适合重复、过期或不再需要的工单。"
      : "状态会变为已驳回，分支留在机器上，不会自动删除。",
    positiveText: staged ? "关闭这张" : "驳回这张",
    negativeText: "取消",
    showIcon: false,
    positiveButtonProps: { type: "error" },
    onPositiveClick: () => runReview("reject", target),
  });
}

function openRequestChanges() {
  if (acting.value) return;
  requestingChanges.value = true;
  actionError.value = null;
}

function cancelRequestChanges() {
  requestingChanges.value = false;
  changeComment.value = "";
}

function submitRequestChanges() {
  if (!ticket.value || acting.value) return;
  const comment = changeComment.value.trim();
  if (!comment) {
    actionError.value = "先写清楚要怎么修改。";
    return;
  }
  void runReview("request_changes", reviewTarget(), comment);
}

async function runReview(
  decision: "approve" | "reject" | "request_changes",
  target: ReviewTarget,
  comment = "",
) {
  if (!target.ticketId || acting.value) return;
  acting.value = decision;
  actionError.value = null;
  try {
    const result = await reviewTicket(
      target.ticketId,
      decision,
      {
        candidateId: target.candidateId,
        dispatchId: target.dispatchId,
        headSha: target.headSha,
      },
      comment,
    );
    if (decision === "approve") {
      message.success("已验收，未合入");
    } else if (decision === "reject") {
      message.success("已驳回");
    } else {
      const followup = result.followup;
      if (followup?.state === "not_delivered" || followup?.retryable) {
        message.warning("已记录修改要求，但暂时没能交给执行；可稍后再补充要求。");
      } else {
        message.success("已请求修改，已交给执行");
      }
      requestingChanges.value = false;
      changeComment.value = "";
    }
    await load();
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      const hint = REVIEW_CONFLICTS[err.message];
      if (hint) {
        actionError.value = hint;
        await load();
        return;
      }
    }
    if (err instanceof ApiError && err.status === 422 && err.message === "comment_required") {
      actionError.value = "先写清楚要怎么修改。";
      return;
    }
    actionError.value = err instanceof Error && err.message ? err.message : "操作失败";
  } finally {
    acting.value = null;
  }
}

function cancel() {
  if (!ticket.value || acting.value) return;
  dialog.warning({
    title: "取消这次执行？",
    content: "工单会回到待派；已经写出的分支还在机器上。",
    positiveText: "取消这次执行",
    negativeText: "返回",
    showIcon: false,
    positiveButtonProps: { type: "error" },
    onPositiveClick: async () => {
      if (!ticket.value || acting.value) return;
      acting.value = "cancel";
      actionError.value = null;
      try {
        await cancelTicket(ticket.value.id);
        message.success("已取消，工单回到待派");
        await load();
      } catch (err) {
        actionError.value = err instanceof Error && err.message ? err.message : "取消失败";
      } finally {
        acting.value = null;
      }
    },
  });
}

watch(
  () => route.params.id,
  () => void load(),
  { immediate: true },
);

watch(
  () => live.snapshot,
  (snapshot) => {
    if (!snapshot) return;
    if (Array.isArray(snapshot.topology?.nodes)) {
      repoTargets.value = extractTargets(snapshot.topology.nodes);
    }
    const current = ticket.value;
    if (!current) return;
    const fresh = snapshot.tickets.find((item) => item.id === current.id);
    if (!fresh) return;
    if (fresh.status !== current.status || fresh.updated_at !== current.updated_at) {
      void load();
    }
  },
);

onMounted(() => {
  poll = window.setInterval(() => {
    now.value = Date.now() / 1000;
    // A retained or replacement worker can replace the candidate while the ticket stays
    // in review/revising; without SSE, also track an in-flight dispatch.
    if (
      !loading.value &&
      (mode.value === "review" ||
        mode.value === "revising" ||
        (live.state !== "open" && mode.value === "cancel"))
    ) {
      void load();
    }
  }, 10000);
});

onUnmounted(() => {
  alive = false;
  if (poll !== undefined) window.clearInterval(poll);
});

const hasBackHistory = computed(
  () =>
    typeof window !== "undefined" &&
    typeof window.history.state?.back === "string" &&
    window.history.state.back.length > 0,
);

function back() {
  if (hasBackHistory.value) {
    router.back();
    return;
  }
  void router.push("/tickets");
}
</script>

<template>
  <section class="ticket-page">
    <header class="ticket-head">
      <button type="button" class="back" @click="back">
        {{ hasBackHistory ? "← 返回" : "← 工单" }}
      </button>
      <template v-if="ticket">
        <div class="ticket-head__row">
          <span class="ticket-code mono">{{ ticket.code }}</span>
          <status-tag :status="ticket.status" :label="ticketStatusLabel(ticket.status)" />
          <span class="ticket-meta">
            来自 {{ sourceLabel(ticket.source) }}
            <template v-if="ticket.requester"> · 提出人 {{ ticket.requester }}</template>
            · 更新 {{ formatShort(ticket.updated_at, "无") }}
          </span>
        </div>
        <h2 class="ticket-title">{{ ticket.title }}</h2>
      </template>
    </header>

    <div v-if="loading && !detail" class="state" aria-busy="true">
      <n-skeleton text :repeat="8" :animated="false" />
    </div>
    <error-bar v-if="error" :message="error" @retry="load" />

    <template v-if="detail && ticket">
      <section class="decision" :class="`decision--${mode}`">
        <div class="decision__copy">
          <p class="decision__eyebrow">{{ decisionEyebrow }}</p>
          <template v-if="mode === 'review'">
            <h3>{{ reviewHeadline }}<span v-if="candidateLabel" class="decision__candidate mono">候选 {{ candidateLabel }}</span></h3>
            <p>{{ reviewCopy }}</p>
          </template>
          <template v-else-if="mode === 'revising'">
            <h3>正在按新要求修改<span v-if="candidateLabel" class="decision__candidate mono">当前候选 {{ candidateLabel }}</span></h3>
            <p>新候选出来后回到待验收；现在不能验收，可以驳回这次交付。</p>
          </template>
          <template v-else-if="mode === 'dispatch'">
            <h3>把这张工单派给一个仓库</h3>
            <p>
              {{ repoTargets.length === 1 ? `现在只有 ${repoTargets[0]} 在线。` : repoTargets.length ? "选择一个在线的仓库目标。" : "还没有在线机器能接这个仓库。" }}
            </p>
          </template>
          <template v-else-if="mode === 'cancel'">
            <h3>机器正在做这张工单</h3>
            <p>可以取消这次执行；工单回到待派，已经写出的分支会留在机器上。</p>
          </template>
          <template v-else>
            <h3>{{ ticket.status === "done" ? "已验收，未合入" : "已驳回" }}</h3>
            <p>这是最终状态。代码不会由雁阵合入；PR 仍由人在代码托管平台上处理。</p>
          </template>
          <p v-if="!canReview && mode === 'review'" class="decision__note">你的角色不能验收，请联系管理员。</p>
          <p v-if="!canOperate && (mode === 'dispatch' || mode === 'cancel')" class="decision__note">
            你的角色不能派工或取消。
          </p>
          <p v-if="actionError" class="decision__error" role="alert">{{ actionError }}</p>
        </div>

        <div class="decision__actions">
          <template v-if="mode === 'review' && canReview">
            <button type="button" class="primary" :disabled="!canApprove || acting != null" @click="approve">
              {{ acting === "approve" ? "处理中" : "标为已验收" }}
            </button>
            <button type="button" class="ghost" :disabled="acting != null" @click="openRequestChanges">
              请求修改
            </button>
            <button type="button" class="danger" :disabled="acting != null" @click="reject">驳回这张</button>
          </template>
          <template v-else-if="mode === 'revising' && canReview">
            <button type="button" class="danger" :disabled="acting != null" @click="reject">驳回这张</button>
          </template>
          <template v-else-if="mode === 'dispatch' && canOperate">
            <button v-if="repoTargets.length" type="button" class="primary" :disabled="acting != null" @click="dispatch">
              {{
                acting === "dispatch"
                  ? "派工中"
                  : repoTargets.length === 1
                    ? `派给 ${repoTargets[0]}`
                    : "选择仓库并派工"
              }}
            </button>
            <button v-else type="button" class="primary" @click="router.push('/nodes')">先接入一台机器</button>
            <button v-if="canReview" type="button" class="danger" :disabled="acting != null" @click="reject">
              {{ acting === "reject" ? "处理中" : "关闭这张" }}
            </button>
          </template>
          <template v-else-if="mode === 'cancel' && canOperate">
            <button type="button" class="danger" :disabled="acting != null" @click="cancel">
              {{ acting === "cancel" ? "取消中" : "取消这次执行" }}
            </button>
          </template>
        </div>
      </section>

      <section v-if="requestingChanges && mode === 'review'" class="request-changes">
        <label class="request-changes__label" for="request-changes-comment">要改什么</label>
        <textarea
          id="request-changes-comment"
          v-model="changeComment"
          class="request-changes__input"
          rows="3"
          placeholder="例如：把按钮抽成共用组件，补齐对应测试"
          :disabled="acting != null"
        ></textarea>
        <div class="request-changes__actions">
          <button
            type="button"
            class="primary"
            :disabled="acting != null || !changeComment.trim()"
            @click="submitRequestChanges"
          >
            {{ acting === "request_changes" ? "发送中" : "发送修改要求" }}
          </button>
          <button type="button" class="ghost" :disabled="acting != null" @click="cancelRequestChanges">
            取消
          </button>
        </div>
      </section>

      <div class="ticket-grid">
        <main class="ticket-main">
          <section class="block">
            <div class="block__head">
              <h3>交付证据</h3>
              <span v-if="delivery && mode !== 'cancel'" class="muted">
                {{ delivery.control_reported_by ? "含控制面独立复核" : "无控制面复核" }}
              </span>
            </div>
            <p v-if="mode === 'cancel'" class="muted">机器正在做，交付之后证据会出现在这里。</p>
            <p v-else-if="!delivery" class="muted">
              {{ mode === "dispatch" ? "还没有交付证据。先把这张工单派出去。" : "这次没有留下交付证据。" }}
            </p>
            <template v-else>
              <div class="evidence-line">
                <status-tag :status="deliveryStatus" :label="deliveryLabel" />
                <span class="muted">{{ deliveryNote }}</span>
                <span v-if="delivery.recovered" class="muted">· 节点重启后从已提交工作恢复</span>
              </div>
              <div v-if="delivery.scope && delivery.scope.restricted" class="evidence-line">
                <status-tag
                  :status="delivery.scope.ok ? 'passed' : 'failed'"
                  :label="
                    delivery.scope.unverified
                      ? '范围无法校验'
                      : delivery.scope.ok
                        ? '改动在范围内'
                        : '范围越界'
                  "
                />
                <span v-if="delivery.scope.violations?.length" class="bad">
                  越界文件：{{ delivery.scope.violations.join("、") }}
                </span>
                <span v-else-if="delivery.scope.unverified" class="bad">
                  节点没有报告改动文件列表
                </span>
                <span v-else class="muted">共 {{ delivery.scope.files }} 个改动文件</span>
              </div>
              <dl class="evidence-grid">
                <div>
                  <dt>检查命令</dt>
                  <dd class="mono">{{ delivery.command || "未配置" }}</dd>
                </div>
                <div>
                  <dt>退出码</dt>
                  <dd class="mono">{{ delivery.exit_code ?? "—" }}</dd>
                </div>
                <div>
                  <dt>提交 Head</dt>
                  <dd class="mono">{{ delivery.head_sha || "—" }}</dd>
                </div>
                <div>
                  <dt>基线</dt>
                  <dd class="mono">{{ delivery.base_commit || "—" }}</dd>
                </div>
                <div>
                  <dt>分支</dt>
                  <dd class="mono">{{ delivery.branch || "—" }}<template v-if="prBase"> → {{ prBase }}</template></dd>
                </div>
                <div>
                  <dt>推送</dt>
                  <dd>{{ delivery.pushed ? "已推送" : "未推送" }}</dd>
                </div>
                <div>
                  <dt>PR</dt>
                  <dd>
                    <a v-if="prUrl" :href="prUrl" target="_blank" rel="noreferrer" class="link">打开 PR ↗</a>
                    <span v-else class="muted">—</span>
                  </dd>
                </div>
                <div>
                  <dt>证据来源</dt>
                  <dd>{{ delivery.reported_by === "node" ? "节点上报" : delivery.control_reported_by ? "控制面复核" : "—" }}</dd>
                </div>
                <div v-if="delivery.tokens_used">
                  <dt>模型 tokens</dt>
                  <dd class="mono">{{ delivery.tokens_used }}</dd>
                </div>
                <div v-if="scopeRules">
                  <dt>范围规则</dt>
                  <dd class="mono">{{ scopeRules }}</dd>
                </div>
              </dl>
              <details v-if="delivery.commits || delivery.diffstat" class="evidence-more">
                <summary>提交与变更</summary>
                <pre v-if="delivery.commits" class="diff">{{ delivery.commits }}</pre>
                <pre class="diff">{{ delivery.diffstat || "无" }}</pre>
              </details>
              <details v-if="delivery.log_tail" class="evidence-more">
                <summary>日志尾</summary>
                <pre class="diff">{{ delivery.log_tail }}</pre>
              </details>
              <p v-if="delivery.push_error" class="bad">{{ delivery.push_error }}</p>
              <template v-if="prError">
                <p class="bad">草稿 PR 创建失败：{{ prError }}</p>
                <p v-if="prRetryNote" class="muted">{{ prRetryNote }}</p>
              </template>
              <p v-else-if="delivery.pushed && !prUrl" class="muted">分支已推送，PR 正在创建。</p>
              <p v-else-if="!delivery.pushed" class="muted">分支未推送，所以没有 PR。</p>
            </template>
          </section>

          <section class="block">
            <div class="block__head">
              <h3>这条线索上的话</h3>
              <span class="muted">{{ triggerTimeline.length }} 条</span>
            </div>
            <p v-if="!triggerTimeline.length" class="muted">这条线索还没有消息。</p>
            <ol v-else class="timeline">
              <li v-for="item in triggerTimeline" :key="item.id">
                <div class="timeline__meta">
                  <span>{{ sourceLabel(item.source) }}</span>
                  <status-tag :status="item.state" :label="triggerStatusLabel(item.state)" />
                  <status-tag
                    v-if="item.outcome"
                    :status="item.outcome === 'changed' ? 'ok' : 'warn'"
                    :label="item.outcome === 'changed' ? '有新改动' : '未产生新提交'"
                  />
                  <status-tag
                    v-if="item.state === 'done' && followupVerdicts.get(item.id)"
                    :status="followupVerdicts.get(item.id) === 'accepted' ? 'ok' : 'rejected'"
                    :label="followupVerdicts.get(item.id) === 'accepted' ? '已接受' : '不接受'"
                  />
                  <time class="mono">{{ formatShort(item.created_at, "无") }}</time>
                </div>
                <p>{{ item.text || "无正文" }}</p>
                <p v-if="item.outcome_note" class="muted timeline__note">
                  执行说明：{{ item.outcome_note }}
                </p>
                <div v-if="item.state === 'done' && canReview" class="timeline__actions">
                  <button
                    type="button"
                    class="ghost ghost--sm"
                    :disabled="verdictBusy === item.id"
                    @click="setFollowupVerdict(item.id, 'accepted')"
                  >
                    接受
                  </button>
                  <button
                    type="button"
                    class="ghost ghost--sm"
                    :disabled="verdictBusy === item.id"
                    @click="setFollowupVerdict(item.id, 'rejected')"
                  >
                    不接受
                  </button>
                </div>
              </li>
            </ol>
          </section>

          <section v-if="canFollowup" class="block">
            <div class="block__head">
              <h3>补充要求</h3>
            </div>
            <followup-composer
              :ticket-id="ticket.id"
              :ticket-code="ticket.code"
              :disabled="acting != null"
              @sent="() => load()"
            />
          </section>

          <details class="technical">
            <summary>执行、派工与原始记录</summary>
            <div class="technical__body">
              <h4>执行</h4>
              <p v-if="!detail.workers.length" class="muted">还没有执行记录。</p>
              <table v-else class="dense">
                <thead>
                  <tr><th>执行</th><th>机器</th><th>仓库</th><th>状态</th><th>分支</th><th>更新</th></tr>
                </thead>
                <tbody>
                  <tr v-for="worker in detail.workers" :key="worker.id">
                    <td class="mono">
                      <router-link :to="`/workers/${encodeURIComponent(worker.id)}`" class="link">
                        {{ worker.id.slice(0, 8) }}
                      </router-link>
                    </td>
                    <td class="mono">
                      <router-link v-if="worker.node_id" :to="`/nodes/${encodeURIComponent(worker.node_id)}`" class="link">
                        {{ worker.node_id }}
                      </router-link>
                      <span v-else>—</span>
                    </td>
                    <td class="mono">{{ worker.repo_target }}</td>
                    <td>{{ workerStatusLabel(worker.state) }}</td>
                    <td class="mono">{{ worker.branch || "—" }}</td>
                    <td class="mono">{{ formatShort(worker.updated_at, "无") }}</td>
                  </tr>
                </tbody>
              </table>

              <h4>派工</h4>
              <p v-if="!detail.dispatches.length" class="muted">还没有派工记录。</p>
              <table v-else class="dense">
                <thead>
                  <tr><th>派工</th><th>机器</th><th>仓库</th><th>状态</th><th>说明</th><th>更新</th></tr>
                </thead>
                <tbody>
                  <tr v-for="dispatch in detail.dispatches" :key="dispatch.id">
                    <td class="mono">{{ dispatch.id.slice(0, 8) }}</td>
                    <td class="mono">
                      <router-link v-if="dispatch.node_id" :to="`/nodes/${encodeURIComponent(dispatch.node_id)}`" class="link">
                        {{ dispatch.node_id }}
                      </router-link>
                      <span v-else>—</span>
                    </td>
                    <td class="mono">{{ dispatch.repo_target }}</td>
                    <td>{{ dispatchStatusLabel(dispatch.state) }}</td>
                    <td>{{ dispatch.detail || "—" }}</td>
                    <td class="mono">{{ formatShort(dispatch.updated_at, "无") }}</td>
                  </tr>
                </tbody>
              </table>

              <h4>线索绑定</h4>
              <p v-if="!detail.bindings?.length" class="muted">还没有绑定记录。</p>
              <table v-else class="dense">
                <thead>
                  <tr><th>模式</th><th>状态</th><th>对象</th><th>建立</th><th>释放</th></tr>
                </thead>
                <tbody>
                  <tr
                    v-for="binding in detail.bindings"
                    :key="`${binding.work_kind}:${binding.work_id}:${binding.created_at}`"
                  >
                    <td>{{ bindingModeLabel(binding.mode) }}</td>
                    <td>{{ binding.state }}</td>
                    <td class="mono">{{ binding.work_kind }}/{{ binding.work_id.slice(0, 8) }}</td>
                    <td class="mono">{{ formatShort(binding.created_at, "无") }}</td>
                    <td class="mono">{{ binding.released_at ? formatShort(binding.released_at, "无") : "—" }}</td>
                  </tr>
                </tbody>
              </table>

              <h4>验证</h4>
              <p v-if="!detail.verifications.length" class="muted">还没有节点验证记录。</p>
              <table v-else class="dense">
                <thead>
                  <tr><th>状态</th><th>命令</th><th>退出码</th><th>Head</th><th>时间</th></tr>
                </thead>
                <tbody>
                  <tr v-for="item in detail.verifications" :key="item.id">
                    <td>{{ verificationLabel(item.state) }}</td>
                    <td class="mono">{{ item.command || "—" }}</td>
                    <td class="mono">{{ item.exit_code ?? "—" }}</td>
                    <td class="mono">{{ item.head_sha || "—" }}</td>
                    <td class="mono">{{ formatShort(item.created_at, "无") }}</td>
                  </tr>
                </tbody>
              </table>

              <h4>控制面独立复核</h4>
              <p v-if="!detail.control_verifications?.length" class="muted">还没有控制面复核记录。</p>
              <table v-else class="dense">
                <thead>
                  <tr>
                    <th>状态</th><th>节点报告</th><th>命令</th><th>退出码</th><th>Head</th><th>时间</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="item in detail.control_verifications" :key="item.id">
                    <td>
                      {{ verificationLabel(item.state) }}
                      <span v-if="item.mismatch" class="bad"> · 与节点不一致</span>
                      <span v-else-if="item.reason" class="muted"> · {{ item.reason }}</span>
                    </td>
                    <td>{{ verificationLabel(item.node_state || "missing") }}</td>
                    <td class="mono">{{ item.command || "—" }}</td>
                    <td class="mono">{{ item.exit_code ?? "—" }}</td>
                    <td class="mono">{{ item.head_sha || "—" }}</td>
                    <td class="mono">{{ formatShort(item.created_at, "无") }}</td>
                  </tr>
                </tbody>
              </table>

              <details class="raw">
                <summary>原始结果</summary>
                <pre class="diff">{{ jsonText(detail.dispatches[0]?.result) }}</pre>
              </details>
            </div>
          </details>
        </main>

        <aside class="ticket-rail">
          <section v-if="latestDispatch" class="rail-card">
            <header class="rail-card__head">
              <h4>执行</h4>
              <router-link v-if="activeWorker" :to="`/workers/${encodeURIComponent(activeWorker.id)}`" class="link">
                会话 →
              </router-link>
            </header>
            <div class="rail-row">
              <span>状态</span>
              <status-tag :status="latestDispatch.state" :label="dispatchStatusLabel(latestDispatch.state)" />
            </div>
            <div class="rail-row">
              <span>会话</span>
              <span class="mono">{{ (activeWorker?.id ?? latestDispatch.worker_id).slice(0, 12) }}</span>
            </div>
            <div class="rail-row">
              <span>节点</span>
              <span class="mono">{{ latestDispatch.node_id }}</span>
            </div>
            <div class="rail-row">
              <span>仓库</span>
              <span class="mono">{{ latestDispatch.repo_target }}</span>
            </div>
            <div class="rail-row">
              <span>更新</span>
              <span class="mono">{{ formatShort(latestDispatch.updated_at, "无") }}</span>
            </div>
            <div v-if="progressInfo.message" class="rail-row">
              <span>进度</span>
              <span class="rail-row__value">{{ progressInfo.message }}</span>
            </div>
            <div v-if="progressStalled" class="rail-row">
              <span>提示</span>
              <span class="rail-row__value rail-stalled">已 {{ formatElapsed(stalledFor) }} 无新进展，可能卡住了</span>
            </div>
            <div
              v-if="progressInfo.pct != null"
              class="exec__bar"
              role="progressbar"
              :aria-valuenow="progressInfo.pct"
              aria-valuemin="0"
              aria-valuemax="100"
            >
              <i :style="{ width: `${progressInfo.pct}%` }" />
            </div>
            <details v-if="execTurns.length" class="rail-more">
              <summary>最近转录 · {{ execTurns.length }} 轮</summary>
              <article v-for="turn in execTurns" :key="turn.turn_index" class="rail-turn">
                <span class="rail-turn__meta mono">
                  第 {{ turn.turn_index + 1 }} 轮 · {{ turn.head_sha ? turn.head_sha.slice(0, 12) : "—" }}
                </span>
                <pre class="diff">{{ (turn.text || "（转录未上传）").slice(0, 800) }}</pre>
              </article>
            </details>
            <p v-else-if="mode === 'cancel'" class="rail-note">转录未上传，打开会话查看最新状态。</p>
          </section>

          <section v-if="decisions.length" class="rail-card">
            <header class="rail-card__head">
              <h4>验收与授权</h4>
              <span class="muted">{{ decisions.length }}</span>
            </header>
            <ul class="rail-list">
              <li v-for="item in decisions" :key="item.id">
                <span class="rail-list__main">
                  {{ decisionLabel(item.decision) }}<span class="muted"> · {{ item.actor }}</span>
                </span>
                <span class="rail-list__meta mono">{{ formatShort(item.created_at, "无") }} · v{{ item.version }}</span>
                <span v-if="item.reason" class="rail-list__note">{{ item.reason }}</span>
              </li>
            </ul>
          </section>

          <section v-if="threadLinks.length" class="rail-card">
            <header class="rail-card__head">
              <h4>外部关联</h4>
              <span class="muted">{{ threadLinks.length }}</span>
            </header>
            <ul class="rail-list">
              <li v-for="link in threadLinks" :key="link.id">
                <a
                  v-if="link.url"
                  :href="link.url"
                  target="_blank"
                  rel="noreferrer"
                  class="link rail-list__main"
                >{{ sourceLabel(link.source) }} · {{ link.repo }} #{{ link.number }} ↗</a>
                <span v-else class="rail-list__main">{{ sourceLabel(link.source) }} · {{ link.repo }} #{{ link.number }}</span>
              </li>
            </ul>
          </section>

          <section v-if="detail.repo_baselines?.length" class="rail-card">
            <header class="rail-card__head">
              <h4>仓库基线</h4>
              <span class="muted">{{ detail.repo_baselines.length }}</span>
            </header>
            <ul class="rail-list">
              <li v-for="item in detail.repo_baselines" :key="item.repo_target">
                <span class="rail-list__main mono">
                  {{ item.repo_target }} · {{ (item.base_commit || "—").slice(0, 10) }}
                </span>
                <span class="rail-list__meta">
                  验证 {{ baselineStateLabel(item.verify_state) }} · 全量
                  {{ baselineStateLabel(item.full_state) }} {{ formatMs(item.full_duration_ms) }}
                </span>
                <span class="rail-list__note">
                  体检于 {{ formatShort(item.probed_at, "无") }}
                  <template v-if="item.full_command"> · {{ item.full_command }}</template>
                </span>
                <button
                  v-if="canOperate"
                  type="button"
                  class="ghost ghost--sm"
                  :disabled="baselineBusy === item.repo_target"
                  @click="reprobe(item.repo_target)"
                >
                  {{ baselineBusy === item.repo_target ? "请求中" : "重新体检" }}
                </button>
              </li>
            </ul>
          </section>

          <section
            v-if="detail.split && (detail.split.parent || detail.split.children.length)"
            class="rail-card"
          >
            <header class="rail-card__head">
              <h4>拆分关系</h4>
              <span class="muted">{{ (detail.split.parent ? 1 : 0) + detail.split.children.length }}</span>
            </header>
            <ul class="rail-list">
              <li v-if="detail.split.parent">
                <router-link
                  :to="`/tickets/${encodeURIComponent(detail.split.parent.id)}`"
                  class="link rail-list__main mono"
                >
                  {{ detail.split.parent.code }}
                </router-link>
                <span class="rail-list__note">拆分自：{{ detail.split.parent.title }}</span>
                <span class="rail-list__meta">{{ ticketStatusLabel(detail.split.parent.status) }}</span>
              </li>
              <li v-for="child in detail.split.children" :key="child.id">
                <router-link
                  :to="`/tickets/${encodeURIComponent(child.id)}`"
                  class="link rail-list__main mono"
                >
                  {{ child.code }}
                </router-link>
                <span class="rail-list__note">{{ child.title }}</span>
                <span class="rail-list__meta">
                  {{ ticketStatusLabel(child.status) }} · {{ formatShort(child.updated_at, "无") }}
                </span>
              </li>
            </ul>
          </section>

          <section v-if="threadTickets.length" class="rail-card">
            <header class="rail-card__head">
              <h4>同线索工单</h4>
              <span class="muted">{{ threadTickets.length }}</span>
            </header>
            <ul class="rail-list">
              <li v-for="sibling in threadTickets" :key="sibling.id">
                <router-link :to="`/tickets/${encodeURIComponent(sibling.id)}`" class="link rail-list__main mono">
                  {{ sibling.code }}
                </router-link>
                <span class="rail-list__note">{{ sibling.title }}</span>
                <span class="rail-list__meta">{{ ticketStatusLabel(sibling.status) }} · {{ formatShort(sibling.updated_at, "无") }}</span>
              </li>
            </ul>
          </section>
        </aside>
      </div>
    </template>

    <repo-target-picker
      :show="picker != null"
      :ticket-code="ticket?.code"
      :targets="picker?.targets ?? []"
      @select="pickTarget"
      @close="pickTarget(null)"
    />
  </section>
</template>

<style scoped>
.ticket-page {
  width: 100%;
  max-width: 1240px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 10px;
  font-size: 14px;
}

.back {
  align-self: flex-start;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.back:hover { color: var(--accent); }

/* 头部：一行代码/状态/元信息 + 标题 */
.ticket-head {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line);
}

.ticket-head__row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.ticket-code {
  color: var(--muted);
  font-size: 12px;
}

.ticket-meta {
  color: var(--muted);
  font-size: 12px;
  min-width: 0;
}

.ticket-title {
  margin: 0;
  color: var(--text);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.35;
}

/* 决策条：吸顶，一眼先看到要做的决定 */
.decision {
  position: sticky;
  top: 0;
  z-index: 5;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 10px 14px;
  border: 1px solid var(--line);
  border-left: 3px solid var(--muted);
  border-radius: var(--radius);
  background: var(--bg-elevated);
}

.decision--review { border-left-color: var(--seal); }
.decision--revising,
.decision--dispatch { border-left-color: var(--accent); }
.decision--cancel { border-left-color: var(--bad); }
.decision--none { border-left-color: var(--muted); }

.decision__copy { min-width: 0; }

.decision__eyebrow {
  margin: 0 0 2px;
  color: var(--muted);
  font: 500 11.5px/1.4 var(--sans);
}

.decision--review .decision__eyebrow { color: var(--seal); }

.decision h3 {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 10px;
  margin: 0;
  color: var(--text);
  font-size: 15px;
  font-weight: 600;
}

.decision p {
  margin: 3px 0 0;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.decision__candidate {
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 400;
}

.decision__note { color: var(--warn) !important; }
.decision__error { color: var(--bad) !important; }

.decision__actions {
  display: flex;
  flex: 0 0 auto;
  gap: 8px;
}

.primary,
.danger {
  padding: 6px 14px;
  border-radius: var(--radius-sm);
  font: 500 13px/1.4 var(--sans);
  cursor: pointer;
}

.primary {
  border: 1px solid var(--accent);
  background: var(--accent);
  color: #fff;
}

.primary:hover:not(:disabled) { background: var(--accent-hover); border-color: var(--accent-hover); }

.danger {
  border: 1px solid color-mix(in srgb, var(--bad) 40%, var(--line));
  background: transparent;
  color: var(--bad);
}

.danger:hover:not(:disabled) { background: var(--bad-soft); border-color: var(--bad); }

.primary:disabled,
.danger:disabled,
.ghost:disabled { opacity: 0.45; cursor: default; }

.ghost {
  padding: 6px 14px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text);
  font: 500 13px/1.4 var(--sans);
  cursor: pointer;
}

.ghost:hover:not(:disabled) { border-color: var(--accent); color: var(--accent); }

.ghost--sm { padding: 2px 10px; font-size: 12px; }

.timeline__note { margin: 4px 0 0; font-size: 12.5px; }

.timeline__actions { display: flex; gap: 6px; margin-top: 6px; }

.request-changes {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
}

.request-changes__label {
  color: var(--muted);
  font-size: 12.5px;
}

.request-changes__input {
  padding: 8px 10px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg);
  color: var(--text);
  font: 13px/1.6 var(--sans);
  resize: vertical;
}

.request-changes__input:focus,
.request-changes__input:focus-visible {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.request-changes__actions {
  display: flex;
  gap: 8px;
}

/* 双栏：主评审区 + 上下文栏 */
.ticket-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 320px;
  gap: 24px;
  align-items: start;
}

@media (max-width: 960px) {
  .ticket-grid { grid-template-columns: minmax(0, 1fr); }
  .ticket-rail { order: 2; }
}

.ticket-main {
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.block {
  padding: 14px 0;
  border-top: 1px solid var(--line);
}

.ticket-main > .block:first-child {
  border-top: none;
  padding-top: 4px;
}

.block__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.block__head h3 {
  margin: 0;
  color: var(--text);
  font-size: 13.5px;
  font-weight: 600;
}

.block__head .muted { font-size: 11.5px; }

.evidence-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 10px;
  font-size: 12.5px;
}

.evidence-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 10px 24px;
  margin: 0;
}

.evidence-grid div { min-width: 0; }

.evidence-grid dt {
  color: var(--muted);
  font-size: 11.5px;
  margin-bottom: 1px;
}

.evidence-grid dd {
  margin: 0;
  color: var(--text);
  font-size: 12.5px;
  word-break: break-word;
}

.evidence-grid .mono { font-size: 12px; }

.evidence-more {
  margin-top: 10px;
}

.evidence-more summary {
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
}

.evidence-more .diff { margin-top: 6px; }

.diff {
  margin: 0;
  padding: 8px 10px;
  overflow: auto;
  max-height: 240px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--bg-sunken);
  color: var(--text);
  font: 11.5px/1.6 var(--mono);
  white-space: pre-wrap;
  word-break: break-word;
}

.bad { color: var(--bad); }

.link { color: var(--accent); text-decoration: none; }
.link:hover, .link:focus-visible { text-decoration: underline; }

/* 时间线：紧凑行 */
.timeline {
  list-style: none;
  margin: 0;
  padding: 0;
}

.timeline li {
  padding: 8px 0;
  border-top: 1px solid var(--line);
}

.timeline li:first-child { border-top: none; padding-top: 2px; }

.timeline__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  color: var(--muted);
  font-size: 11.5px;
}

.timeline p {
  margin: 4px 0 0;
  color: var(--text);
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
}

/* 上下文栏 */
.ticket-rail {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.rail-card {
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
}

.rail-card__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 6px;
}

.rail-card__head h4 {
  margin: 0;
  color: var(--text);
  font-size: 12.5px;
  font-weight: 600;
}

.rail-card__head .muted { font-size: 11.5px; }
.rail-card__head .link { font-size: 12px; }

.rail-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding: 3px 0;
  color: var(--muted);
  font-size: 12.5px;
}

.rail-row > span:last-child {
  color: var(--text);
  text-align: right;
  min-width: 0;
  overflow-wrap: anywhere;
}

.rail-row__value { white-space: normal; }

.rail-stalled { color: var(--warn); }

.exec__bar {
  height: 5px;
  margin: 6px 0 2px;
  border-radius: 999px;
  background: var(--bg-sunken);
  overflow: hidden;
}

.exec__bar i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--accent);
  transition: width 0.4s ease;
}

.rail-more { margin-top: 8px; }

.rail-more summary {
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
}

.rail-turn { margin-top: 8px; }

.rail-turn__meta {
  display: block;
  margin-bottom: 4px;
  color: var(--muted);
  font-size: 11px;
}

.rail-turn .diff { max-height: 160px; }

.rail-note {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 12px;
}

.rail-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
}

.rail-list li {
  display: flex;
  flex-direction: column;
  gap: 1px;
  padding: 7px 0;
  border-top: 1px solid var(--line);
}

.rail-list li:first-child { border-top: none; padding-top: 2px; }

.rail-list__main {
  color: var(--text);
  font-size: 12.5px;
  overflow-wrap: anywhere;
}

.rail-list__meta {
  color: var(--muted);
  font-size: 11.5px;
}

.rail-list__note {
  color: var(--muted);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 技术细节 */
.technical {
  margin-top: 12px;
  border-top: 1px solid var(--line);
}

.technical summary {
  padding: 12px 0;
  color: var(--muted);
  font-size: 12.5px;
  cursor: pointer;
}

.technical summary:hover { color: var(--text); }

.technical__body { padding: 0 0 12px; }

.technical h4 {
  margin: 14px 0 6px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
}

table.dense {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

table.dense th,
table.dense td {
  padding: 6px 8px;
  border-bottom: 1px solid var(--line);
  text-align: left;
  vertical-align: top;
}

table.dense th {
  color: var(--muted);
  font-weight: 500;
  white-space: nowrap;
}

.raw { margin-top: 12px; }

.raw summary {
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
}

.raw .diff { margin-top: 6px; }

.state { padding: 8px 0; }

@media (max-width: 640px) {
  .decision { flex-direction: column; align-items: stretch; }
  .decision__actions { justify-content: flex-start; }
  .ticket-title { font-size: 18px; }
  .diff { max-height: 200px; }
}
</style>
