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
import { formatShort } from "../time";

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
const acting = ref<"approve" | "reject" | "dispatch" | "cancel" | null>(null);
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
const canApprove = computed(
  () =>
    mode.value === "review" &&
    review.value != null &&
    !followupPending.value &&
    !verificationMissing.value &&
    !controlVerificationMissing.value,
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
  return canReview.value
    ? "通过只代表你接受这次交付，不会合入代码；PR 仍是草稿。"
    : "验收由管理员完成；通过不会合入代码，PR 仍是草稿。";
});
const prUrl = computed(() => delivery.value?.pr_url ?? "");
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
const progressInfo = computed<{ message: string; pct: number | null }>(() => {
  const raw = latestDispatch.value?.progress;
  if (!raw || typeof raw !== "object") return { message: "", pct: null };
  const record = raw as Record<string, unknown>;
  const parts: string[] = [];
  if (typeof record.step === "string" && record.step) parts.push(record.step);
  if (typeof record.message === "string" && record.message) parts.push(record.message);
  const pct =
    typeof record.pct === "number" && Number.isFinite(record.pct)
      ? Math.max(0, Math.min(100, Math.round(record.pct)))
      : null;
  return { message: parts.join(" · "), pct };
});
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
  const target = reviewTarget();
  dialog.warning({
    title: "驳回这张工单？",
    content: "状态会变为已驳回，分支留在机器上，不会自动删除。",
    positiveText: "驳回这张",
    negativeText: "取消",
    showIcon: false,
    positiveButtonProps: { type: "error" },
    onPositiveClick: () => runReview("reject", target),
  });
}

async function runReview(decision: "approve" | "reject", target: ReviewTarget) {
  if (!target.ticketId || acting.value) return;
  acting.value = decision;
  actionError.value = null;
  try {
    await reviewTicket(target.ticketId, decision, {
      candidateId: target.candidateId,
      dispatchId: target.dispatchId,
      headSha: target.headSha,
    });
    message.success(decision === "approve" ? "已验收，未合入" : "已驳回");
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
    <button type="button" class="back" @click="back">
      {{ hasBackHistory ? "← 返回" : "← 工单" }}
    </button>

    <div v-if="loading && !detail" class="state" aria-busy="true">
      <n-skeleton text :repeat="8" :animated="false" />
    </div>
    <error-bar v-if="error" :message="error" @retry="load" />

    <template v-if="detail && ticket">
      <header class="head">
        <div class="head__code mono">{{ ticket.code }}</div>
        <div class="head__title">
          <span class="head__state">
            <status-tag :status="ticket.status" :label="ticketStatusLabel(ticket.status)" />
          </span>
          <h2>{{ ticket.title }}</h2>
          <p class="head__meta">
            来自 {{ sourceLabel(ticket.source) }}
            <span v-if="ticket.requester"> · 提出人 {{ ticket.requester }}</span>
            <span> · 更新 {{ formatShort(ticket.updated_at, "无") }}</span>
          </p>
        </div>
      </header>

      <section class="decision" :class="`decision--${mode}`">
        <div class="decision__copy">
          <p class="decision__eyebrow">{{ decisionEyebrow }}</p>
          <template v-if="mode === 'review'">
            <h3>{{ reviewHeadline }}</h3>
            <p>{{ reviewCopy }}</p>
            <p v-if="candidateLabel" class="decision__candidate mono">
              候选 {{ candidateLabel }}
            </p>
          </template>
          <template v-else-if="mode === 'revising'">
            <h3>正在按新要求修改</h3>
            <p>新候选出来后会回到待验收；现在不能验收，可以驳回这次交付。</p>
            <p v-if="candidateLabel" class="decision__candidate mono">
              当前候选 {{ candidateLabel }}
            </p>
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
            <button
              type="button"
              class="seal"
              :disabled="!canApprove || acting != null"
              @click="approve"
            >
              {{ acting === "approve" ? "处理中" : "标为已验收" }}
            </button>
            <button type="button" class="danger" :disabled="acting != null" @click="reject">
              驳回这张
            </button>
          </template>
          <template v-else-if="mode === 'revising' && canReview">
            <button type="button" class="danger" :disabled="acting != null" @click="reject">
              驳回这张
            </button>
          </template>
          <template v-else-if="mode === 'dispatch' && canOperate">
            <button
              v-if="repoTargets.length"
              type="button"
              class="primary"
              :disabled="acting != null"
              @click="dispatch"
            >
              {{
                acting === "dispatch"
                  ? "派工中"
                  : repoTargets.length === 1
                    ? `派给 ${repoTargets[0]}`
                    : "选择仓库并派工"
              }}
            </button>
            <button v-else type="button" class="primary" @click="router.push('/nodes')">先接入一台机器</button>
          </template>
          <template v-else-if="mode === 'cancel' && canOperate">
            <button type="button" class="danger" :disabled="acting != null" @click="cancel">
              {{ acting === "cancel" ? "取消中" : "取消这次执行" }}
            </button>
          </template>
        </div>
      </section>

      <section v-if="latestDispatch" class="block" aria-labelledby="exec-heading">
        <div class="block__head">
          <h3 id="exec-heading">执行</h3>
          <router-link
            v-if="activeWorker"
            :to="`/workers/${encodeURIComponent(activeWorker.id)}`"
            class="link"
          >
            打开执行会话 →
          </router-link>
        </div>
        <dl class="kv exec__kv">
          <dt>状态</dt>
          <dd><status-tag :status="latestDispatch.state" :label="dispatchStatusLabel(latestDispatch.state)" /></dd>
          <dt>执行会话</dt>
          <dd class="mono">
            {{ (activeWorker?.id ?? latestDispatch.worker_id).slice(0, 12) }}
          </dd>
          <dt>节点 / 仓库</dt>
          <dd class="mono">{{ latestDispatch.node_id }} · {{ latestDispatch.repo_target }}</dd>
          <dt>更新</dt>
          <dd class="mono">{{ formatShort(latestDispatch.updated_at, "无") }}</dd>
          <template v-if="progressInfo.message">
            <dt>进度</dt>
            <dd>{{ progressInfo.message }}</dd>
          </template>
        </dl>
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
        <div v-if="execTurns.length" class="exec__turns">
          <p class="exec__turns-label">最近转录</p>
          <article v-for="turn in execTurns" :key="turn.turn_index" class="exec__turn">
            <span class="exec__turn-meta mono">
              第 {{ turn.turn_index + 1 }} 轮 · {{ turn.head_sha ? turn.head_sha.slice(0, 12) : "—" }}
            </span>
            <pre class="diff">{{ (turn.text || "（转录未上传）").slice(0, 1600) }}</pre>
          </article>
        </div>
        <p v-else-if="mode === 'cancel'" class="muted exec__pending">
          执行转录还没上传；打开执行会话可以查看最新状态。
        </p>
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

      <section v-if="threadLinks.length" class="block">
        <div class="block__head">
          <h3>外部关联</h3>
          <span class="muted">{{ threadLinks.length }} 条</span>
        </div>
        <table class="dense">
          <thead>
            <tr><th>来源</th><th>仓库</th><th>类型</th><th>编号</th><th>链接</th><th>时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="link in threadLinks" :key="link.id">
              <td>{{ sourceLabel(link.source) }}</td>
              <td class="mono">{{ link.repo }}</td>
              <td class="mono">{{ link.kind }}</td>
              <td class="mono">#{{ link.number }}</td>
              <td>
                <a
                  v-if="link.url"
                  :href="link.url"
                  target="_blank"
                  rel="noreferrer"
                  class="link"
                >打开 ↗</a>
                <span v-else class="muted">—</span>
              </td>
              <td class="mono">{{ formatShort(link.created_at, "无") }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="block">
        <div class="block__head">
          <h3>交付证据</h3>
          <span v-if="delivery && mode !== 'cancel'" class="muted">
            {{ delivery.control_reported_by ? "已记录控制面独立复核" : "控制面没有重跑检查" }}
          </span>
        </div>
        <p v-if="mode === 'cancel'" class="muted">机器正在做，交付之后证据会出现在这里。</p>
        <p v-else-if="!delivery" class="muted">
          {{
            mode === "dispatch"
              ? "还没有交付证据。先把这张工单派出去。"
              : "这次没有留下交付证据。"
          }}
        </p>
        <template v-else>
          <div class="evidence">
            <div class="evidence__state">
              <status-tag
                :status="deliveryStatus"
                :label="deliveryLabel"
              />
              <span class="muted">{{ deliveryNote }}</span>
              <span v-if="delivery.recovered" class="muted">节点重启后从已提交工作恢复，未重跑 Agent</span>
            </div>
            <dl class="kv">
              <dt>检查命令</dt>
              <dd class="mono">{{ delivery.command || "未配置" }}</dd>
              <dt>退出码</dt>
              <dd class="mono">{{ delivery.exit_code ?? "—" }}</dd>
              <dt>提交 Head</dt>
              <dd class="mono">{{ delivery.head_sha || "—" }}</dd>
              <dt>基线提交</dt>
              <dd class="mono">{{ delivery.base_commit || "—" }}</dd>
              <dt>提交记录</dt>
              <dd>
                <pre v-if="delivery.commits" class="diff">{{ delivery.commits }}</pre>
                <span v-else class="muted">—</span>
              </dd>
              <dt>变更</dt>
              <dd><pre class="diff">{{ delivery.diffstat || "无" }}</pre></dd>
              <dt>分支</dt>
              <dd class="mono">{{ delivery.branch || "—" }}</dd>
              <dt>目标分支</dt>
              <dd class="mono">{{ prBase || "—" }}</dd>
              <dt>推送</dt>
              <dd>{{ delivery.pushed ? "已推送" : "未推送" }}</dd>
            </dl>
            <div v-if="delivery.log_tail" class="logs">
              <details>
                <summary>日志尾</summary>
                <pre class="diff">{{ delivery.log_tail }}</pre>
              </details>
            </div>
            <p v-if="delivery.push_error" class="bad">{{ delivery.push_error }}</p>
            <template v-if="prError">
              <p class="bad">草稿 PR 创建失败：{{ prError }}</p>
              <p v-if="prRetryNote" class="muted">{{ prRetryNote }}</p>
            </template>
            <p v-if="prUrl" class="pr-line">
              <a :href="prUrl" target="_blank" rel="noreferrer">打开 PR ↗</a>
            </p>
            <p v-else-if="!delivery.pushed" class="muted">分支未推送，所以没有 PR。</p>
            <p v-else-if="!prError" class="muted">分支已推送，PR 正在创建。</p>
          </div>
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
              <time class="mono">{{ formatShort(item.created_at, "无") }}</time>
            </div>
            <p>{{ item.text || "无正文" }}</p>
          </li>
        </ol>
      </section>

      <section v-if="decisions.length" class="block">
        <div class="block__head">
          <h3>验收与授权记录</h3>
          <span class="muted">{{ decisions.length }} 条</span>
        </div>
        <table class="dense">
          <thead>
            <tr><th>时间</th><th>决定</th><th>谁</th><th>Head</th><th>版本</th><th>说明</th></tr>
          </thead>
          <tbody>
            <tr v-for="item in decisions" :key="item.id">
              <td class="mono">{{ formatShort(item.created_at, "无") }}</td>
              <td>{{ decisionLabel(item.decision) }}<span v-if="item.kind" class="muted"> · {{ item.kind }}</span></td>
              <td>{{ item.actor }}</td>
              <td class="mono">{{ item.head_sha ? item.head_sha.slice(0, 12) : "—" }}</td>
              <td class="mono">v{{ item.version }}</td>
              <td>{{ item.reason || "—" }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section v-if="threadTickets.length" class="block">
        <div class="block__head">
          <h3>同一线索的其它工单</h3>
          <span class="muted">最近 {{ threadContext?.triggers.length ?? 0 }} 条线索消息</span>
        </div>
        <table class="dense">
          <thead>
            <tr><th>工单</th><th>标题</th><th>状态</th><th>更新</th></tr>
          </thead>
          <tbody>
            <tr v-for="sibling in threadTickets" :key="sibling.id">
              <td class="mono">
                <router-link
                  :to="`/tickets/${encodeURIComponent(sibling.id)}`"
                  class="link"
                >
                  {{ sibling.code }}
                </router-link>
              </td>
              <td>{{ sibling.title }}</td>
              <td>
                <status-tag
                  :status="sibling.status"
                  :label="ticketStatusLabel(sibling.status)"
                />
              </td>
              <td class="mono">{{ formatShort(sibling.updated_at, "无") }}</td>
            </tr>
          </tbody>
        </table>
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
                  <router-link
                    v-if="worker.node_id"
                    :to="`/nodes/${encodeURIComponent(worker.node_id)}`"
                    class="link"
                  >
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
                  <router-link
                    v-if="dispatch.node_id"
                    :to="`/nodes/${encodeURIComponent(dispatch.node_id)}`"
                    class="link"
                  >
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
  max-width: 1080px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 16px;
  font-size: 14px;
}

.back {
  align-self: flex-start;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--muted);
  font: 500 12px/1.4 var(--sans);
  cursor: pointer;
}

.back:hover {
  color: var(--accent);
}

.state {
  padding: 18px 20px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.head {
  display: flex;
  gap: 18px;
  align-items: flex-start;
  padding-bottom: 16px;
  border-bottom: 1px solid var(--line);
}

.head__code {
  color: var(--muted);
  font-size: 12px;
  padding-top: 4px;
}

.head__title {
  min-width: 0;
}

.head__state {
  display: inline-flex;
  margin-bottom: 5px;
}

.head h2 {
  margin: 0;
  color: var(--text);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.35;
}

.head__meta {
  margin: 7px 0 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.decision {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-left: 3px solid var(--muted);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.decision--review {
  border-left-color: var(--seal);
}

.decision--revising,
.decision--dispatch {
  border-left-color: var(--accent);
}

.decision--cancel {
  border-left-color: var(--bad);
}

.decision--none {
  border-left-color: var(--muted);
}

.decision__copy {
  min-width: 0;
}

.decision .decision__eyebrow {
  margin: 0 0 6px;
  color: var(--muted);
  font: 500 12px/1.4 var(--sans);
  letter-spacing: 0;
}

.decision--review .decision__eyebrow {
  color: var(--seal);
}

.decision--revising .decision__eyebrow,
.decision--dispatch .decision__eyebrow {
  color: var(--accent);
}

.decision--cancel .decision__eyebrow {
  color: var(--bad);
}

.decision h3 {
  margin: 0;
  color: var(--text);
  font-family: var(--sans);
  font-size: 17px;
  font-weight: 600;
  line-height: 1.4;
}

.decision p {
  max-width: 42em;
  margin: 7px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.65;
}

.decision__note {
  color: var(--warn) !important;
}

.decision .decision__candidate {
  color: var(--muted);
  font: 12px/1.5 var(--mono);
  opacity: 1;
}

.decision__error {
  color: var(--bad) !important;
}

.decision__actions {
  display: flex;
  flex: 0 0 auto;
  gap: 8px;
}

.seal {
  padding: 8px 16px;
  border: 1px solid var(--seal);
  border-radius: 8px;
  background: var(--seal);
  color: #fff;
  font: 600 13px/1.4 var(--sans);
  cursor: pointer;
  transition: background 0.15s ease;
}

.seal:hover:not(:disabled) {
  background: var(--seal-hover);
  border-color: var(--seal-hover);
}

.seal:disabled {
  opacity: 0.45;
  cursor: default;
}

.primary {
  padding: 8px 16px;
  border: 1px solid var(--accent);
  border-radius: 8px;
  background: var(--accent);
  color: #fff;
  font: 600 13px/1.4 var(--sans);
  cursor: pointer;
  transition: background 0.15s ease;
}

.primary:hover:not(:disabled) {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
}

.primary:disabled {
  opacity: 0.45;
  cursor: default;
}

.danger {
  padding: 8px 14px;
  border: 1px solid color-mix(in srgb, var(--bad) 35%, var(--line));
  border-radius: 8px;
  background: var(--bg-elevated);
  color: var(--bad);
  font: 600 13px/1.4 var(--sans);
  cursor: pointer;
}

.danger:hover:not(:disabled) {
  background: var(--bad-soft);
  border-color: var(--bad);
}

.danger:disabled {
  opacity: 0.45;
  cursor: default;
}

.block {
  padding: 16px 0 6px;
  border: none;
  border-top: 1px solid var(--line);
  border-radius: 0;
  background: transparent;
  box-shadow: none;
}

.block__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.block h3,
.technical summary {
  margin: 0;
  color: var(--text);
  font-family: var(--sans);
  font-size: 15px;
  font-weight: 600;
}

.block__head .muted {
  font-size: 12px;
}

.evidence__state {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}

.kv {
  display: grid;
  grid-template-columns: 90px minmax(0, 1fr);
  gap: 8px 14px;
  margin: 0;
}

.kv dt {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.kv dd {
  margin: 0;
  min-width: 0;
  color: var(--text);
  font-size: 13px;
  line-height: 1.5;
  word-break: break-word;
}

.kv dd.mono {
  font-size: 12px;
}

.diff {
  margin: 0;
  padding: 8px 10px;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--bg-sunken);
  color: var(--text);
  font: 12px/1.6 var(--mono);
  white-space: pre-wrap;
  word-break: break-word;
}

.technical .diff {
  white-space: pre;
  word-break: normal;
}

.logs {
  margin-top: 10px;
}

.logs summary,
.raw summary {
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
}

.logs .diff {
  margin-top: 8px;
}

.bad {
  color: var(--bad);
}

.pr-line {
  margin: 10px 0 0;
}

.pr-line a,
.link {
  color: var(--accent);
  text-decoration: none;
}

.pr-line a:hover,
.pr-line a:focus-visible,
.link:hover,
.link:focus-visible {
  text-decoration: underline;
}

.timeline {
  display: flex;
  flex-direction: column;
  margin: 0;
  padding: 0;
  list-style: none;
}

.timeline li {
  position: relative;
  padding: 0 0 16px 16px;
}

.timeline li:last-child {
  padding-bottom: 0;
}

.timeline li::before {
  content: "";
  position: absolute;
  left: 2px;
  top: 8px;
  bottom: -8px;
  width: 1px;
  background: var(--line);
}

.timeline li:last-child::before {
  display: none;
}

.timeline li::after {
  content: "";
  position: absolute;
  left: 0;
  top: 6px;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--accent);
}

.timeline__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 9px;
  color: var(--muted);
  font-size: 11.5px;
}

.timeline__meta .mono {
  font-size: 11.5px;
}

.timeline p {
  margin: 6px 0 0;
  color: var(--text);
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
}

.technical {
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.technical summary {
  padding: 16px 20px;
  cursor: pointer;
}

.technical__body {
  padding: 0 20px 20px;
}

.technical h4 {
  margin: 16px 0 8px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
}

table.dense {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

table.dense th {
  padding: 8px 10px;
  border-bottom: 1px solid var(--line);
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  text-align: left;
  white-space: nowrap;
}

table.dense td {
  padding: 9px 10px;
  border-bottom: 1px solid var(--line);
  text-align: left;
  vertical-align: top;
}

table.dense tbody tr:hover td {
  background: var(--bg-sunken);
}

table.dense .mono {
  font-size: 12px;
}

.raw {
  margin-top: 14px;
}

.raw .diff {
  margin-top: 8px;
}

@media (max-width: 760px) {
  .head {
    flex-direction: column;
    gap: 5px;
  }

  .head h2 {
    font-size: 20px;
  }

  .decision {
    flex-direction: column;
    align-items: stretch;
  }

  .decision__actions {
    justify-content: flex-start;
  }

  .kv {
    grid-template-columns: 1fr;
    gap: 2px;
  }

  .kv dd {
    margin-bottom: 8px;
  }

  .block {
    padding: 14px;
  }

  table.dense {
    display: block;
    overflow-x: auto;
  }
}

.exec__kv {
  margin-bottom: 10px;
}

.exec__bar {
  height: 6px;
  margin: 2px 0 12px;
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

.exec__turns {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 4px;
}

.exec__turns-label {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}

.exec__turn {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.exec__turn-meta {
  color: var(--muted);
  font-size: 11.5px;
}

.exec__pending {
  margin: 6px 0 0;
  font-size: 12.5px;
}
</style>
