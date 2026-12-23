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
  fetchAgentWork,
  fetchAgentWorks,
  fileAgentWork,
  rerunAgentVerification,
  reviewAgentWork,
  steerAgentWork,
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

const works = ref<AgentWork[]>([]);
const statusFilter = ref(filterFromQuery());
const openReports = ref<AgentReport[]>([]);
const loading = ref(true);
const refreshing = ref(false);
const error = ref<string | null>(null);

const detail = ref<AgentWorkDetail | null>(null);
const detailError = ref<string | null>(null);
const detailLoading = ref(false);

const busy = ref("");
const steerText = ref("");
const reviewNote = ref("");
const reportBusy = ref("");

const createOpen = ref(false);
const createTitle = ref("");
const createSummary = ref("");
const createAcceptance = ref("");
const createAllow = ref("");
const createDeny = ref("");
const createPlanFirst = ref(true);
const creating = ref(false);

const selectedRef = computed(() => (typeof route.params.ref === "string" ? route.params.ref : ""));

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
  void router.replace({ query: { ...route.query, status: value || undefined } });
  void loadWorks("load");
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

watch(selectedRef, () => {
  steerText.value = "";
  reviewNote.value = "";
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
const canRerunVerification = computed(
  () =>
    canOperate.value &&
    detail.value?.work.status === "review" &&
    submission.value?.status === "pending",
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
    });
    message.success(`已建 ${created.code}，交给 Router 安排`);
    createOpen.value = false;
    resetCreate();
    await loadWorks("refresh");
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
    await dispatchAgentWork(work.code);
    message.success(`${work.code} 已派工`);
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
    await steerAgentWork(work.code, text);
    steerText.value = "";
    message.success("已把指示交给员工");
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
    message.success(
      result.verification.state === "passed"
        ? "重新验证通过"
        : result.verification.state === "failed"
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
  busy.value = `review:${work.code}`;
  try {
    await reviewAgentWork(work.code, decision, note);
    message.success(
      decision === "approve"
        ? "已通过验收（分支仍由你合并）"
        : decision === "request_changes"
          ? "已退回修改，员工会按意见重新提交"
          : "已驳回提交",
    );
    reviewNote.value = "";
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
  void loadWorks("load");
  void loadReports();
  void loadDetail();
  pollTimer = window.setInterval(() => {
    if (busy.value || reportBusy.value || creating.value || document.hidden) return;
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
  <section class="page">
    <header class="page-head">
      <div>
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
          {{ createOpen ? "收起" : "新建工作项" }}
        </button>
      </div>
    </header>

    <form v-if="createOpen && canFile" class="card create" @submit.prevent="submitCreate">
      <h3>新建工作项（不经过对话，直接交给 Router 安排）</h3>
      <label class="field">
        标题
        <input v-model="createTitle" class="input" type="text" placeholder="一句话说清要做什么" maxlength="200" />
      </label>
      <label class="field">
        说明
        <textarea v-model="createSummary" class="textarea" rows="3" placeholder="背景、现状、期望；越具体，方案越准"></textarea>
      </label>
      <label class="field">
        验收标准（每行一条）
        <textarea v-model="createAcceptance" class="textarea" rows="3" placeholder="可检查的一条规定一行"></textarea>
      </label>
      <div class="create__row">
        <label class="field">
          范围允许（逗号或换行分隔，可空）
          <input v-model="createAllow" class="input" type="text" placeholder="例如 backend/**, docs/**" />
        </label>
        <label class="field">
          范围禁止（可空）
          <input v-model="createDeny" class="input" type="text" placeholder="例如 frontend/**" />
        </label>
      </div>
      <label class="create__check">
        <input v-model="createPlanFirst" type="checkbox" />
        先出方案，经你批准后再实施（推荐）
      </label>
      <div class="create__actions">
        <button type="button" class="btn" @click="createOpen = false">取消</button>
        <button type="submit" class="btn btn--primary" :disabled="creating || !createTitle.trim()">
          {{ creating ? "创建中" : "创建并通知 Router" }}
        </button>
      </div>
    </form>

    <section v-if="openReports.length" class="pending" aria-label="待决定的上报">
      <h2 class="section-title">
        待决定的上报
        <span class="chip chip--accent">{{ openReports.length }}</span>
      </h2>
      <ReportCard
        v-for="report in openReports"
        :key="report.id"
        :report="report"
        :can-review="canReview"
        :busy="reportBusy === report.id"
        @decide="decideReport"
      />
    </section>

    <div class="seg" role="group" aria-label="状态筛选">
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

    <ErrorBar v-if="error" :message="error" @retry="loadWorks('load')" />

    <div class="split">
      <div class="split__list">
        <div v-if="loading" class="callout" aria-busy="true">正在读取工作项…</div>
        <div v-else-if="!works.length" class="card">
          <EmptyState
            :title="statusFilter ? '这个状态下没有工作项' : '还没有工作项'"
            :description="
              statusFilter
                ? '换一个状态看看。'
                : '和超级代理说一句，或在右上角新建一个，它会先出方案再动手。'
            "
          >
            <button v-if="canFile" type="button" class="btn btn--primary btn--sm" @click="createOpen = true">
              新建工作项
            </button>
            <button v-if="statusFilter" type="button" class="btn btn--sm" @click="applyFilter('')">看全部</button>
          </EmptyState>
        </div>
        <div v-else class="list" role="list">
          <button
            v-for="work in works"
            :key="work.id"
            type="button"
            class="row"
            :class="{ on: selectedRef.toUpperCase() === work.code.toUpperCase() }"
            role="listitem"
            :aria-current="selectedRef.toUpperCase() === work.code.toUpperCase() ? 'true' : undefined"
            @click="openWork(work)"
          >
            <span class="row__top">
              <span class="row__code mono">{{ work.code }}</span>
              <StatusTag :status="work.status" :label="workStatusLabel(work.status)" :tone="workTone(work.status)" />
              <span v-if="work.plan_first" class="chip">先出方案</span>
            </span>
            <span class="row__title">{{ work.title }}</span>
            <span class="row__meta">{{ formatShort(work.updated_at) }} 更新</span>
          </button>
        </div>
      </div>

      <div class="split__detail">
        <div v-if="!selectedRef" class="card">
          <EmptyState title="选一个工作项" description="从左边选一个，查看它的方案、提交、会话和决策记录。" />
        </div>
        <ErrorBar v-else-if="detailError" :message="detailError" @retry="loadDetail" />
        <div v-else-if="detailLoading && !detail" class="callout" aria-busy="true">正在读取 {{ selectedRef }}…</div>

        <article v-else-if="detail" class="card detail">
          <header class="detail__head">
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
            </p>
          </header>

          <p v-if="detail.work.summary" class="detail__summary">{{ detail.work.summary }}</p>

          <div v-if="detail.work.acceptance.length" class="block">
            <h4>验收标准</h4>
            <ul class="acceptance">
              <li v-for="(item, index) in detail.work.acceptance" :key="index">{{ item }}</li>
            </ul>
          </div>

          <p v-if="scopeText(detail.work)" class="detail__scope">
            范围：<span class="mono">{{ scopeText(detail.work) }}</span>
          </p>

          <div v-if="canOperate" class="detail__actions">
            <button
              v-if="detail.work.status === 'open'"
              type="button"
              class="btn btn--primary"
              :disabled="busy === `dispatch:${workCode}`"
              @click="dispatchWork(detail.work)"
            >
              {{ busy === `dispatch:${workCode}` ? "派工中" : "派工" }}
            </button>
            <template v-if="detail.work.status === 'active'">
              <input
                v-model="steerText"
                class="input steer-input"
                type="text"
                placeholder="给正在工作的员工补充指示…"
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
              class="btn btn--danger"
              :disabled="busy === `cancel:${workCode}`"
              @click="cancelWork(detail.work)"
            >
              取消工作项
            </button>
          </div>

          <section v-if="submission" class="submission">
            <h4>
              提交验收
              <StatusTag :status="submission.status" :label="submissionStatusLabel(submission.status)" />
            </h4>
            <p class="muted sub-meta">
              分支 <span class="mono">{{ submission.branch || "—" }}</span>
              <template v-if="submission.head_sha">
                · 提交 <span class="mono">{{ submission.head_sha.slice(0, 12) }}</span>
              </template>
            </p>
            <ul v-if="submission.changed_files.length" class="files">
              <li v-for="file in submission.changed_files" :key="file" class="mono">{{ file }}</li>
            </ul>
            <p class="verify">
              <StatusTag :status="verificationState" :label="verificationLabel(verificationState)" />
              <span v-if="verificationCommand" class="mono muted">{{ verificationCommand }}</span>
              <span v-if="verificationExit !== null" class="chip mono">exit {{ verificationExit }}</span>
              <button
                v-if="canRerunVerification"
                type="button"
                class="btn btn--sm verify__rerun"
                :disabled="busy === `verify:${workCode}`"
                @click="rerunVerify(detail.work)"
              >
                {{ busy === `verify:${workCode}` ? "验证中" : "重新验证" }}
              </button>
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
                <span v-if="rerunVerification.by" class="muted">{{ rerunVerification.by }}</span>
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
                placeholder="验收意见（退回修改必填：写清楚要改什么；驳回时说明原因）"
                :disabled="busy === `review:${workCode}`"
              ></textarea>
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
              <template v-if="submission.reviewed_by"> · {{ submission.reviewed_by }}</template>
              <template v-if="submission.reviewed_at"> · {{ formatShort(submission.reviewed_at) }}</template>
              <template v-if="submission.review_note"> · {{ submission.review_note }}</template>
            </p>
            <p v-else class="muted hint-inline">只有管理员或负责人可以验收。</p>
          </section>

          <section v-if="detail.reports.length" class="block">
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

          <details v-if="detail.sessions.length" class="block fold">
            <summary>员工会话（{{ detail.sessions.length }}）</summary>
            <ul class="sessions">
              <li v-for="session in detail.sessions" :key="session.id">
                <span class="mono">{{ session.id.slice(0, 14) }}</span>
                <StatusTag :status="session.status" :label="sessionStatusLabel(session.status)" />
                <span class="mono muted">{{ session.branch || "—" }}</span>
                <span class="muted">{{ formatShort(session.updated_at) }}</span>
              </li>
            </ul>
          </details>

          <details class="block fold">
            <summary>决策记录（{{ detail.decisions.length }}）</summary>
            <ul class="ledger">
              <li v-for="item in detail.decisions" :key="item.id" :class="{ failed: item.result.ok === false }">
                <span class="mono muted">{{ formatShort(item.created_at) }}</span>
                <span class="ledger__actor">{{ item.actor || "系统" }}</span>
                <span class="ledger__action">{{ actionLabel(item.action) }}</span>
                <span class="ledger__result mono">{{ decisionResultLabel(item) }}</span>
              </li>
            </ul>
          </details>
        </article>
      </div>
    </div>
  </section>
</template>

<style scoped>
.create {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 16px 18px;
}

.create h3 {
  margin: 0;
  color: var(--text);
  font-size: 14px;
  font-weight: 650;
}

.create__row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.create__check {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--text);
  font-size: 13px;
  cursor: pointer;
}

.create__actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.pending {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.section-title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  color: var(--text);
  font-size: 15px;
  font-weight: 650;
}

.split {
  display: grid;
  grid-template-columns: minmax(280px, 340px) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

.split__list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
}

.list {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.row {
  display: flex;
  flex-direction: column;
  gap: 5px;
  width: 100%;
  padding: 11px 14px;
  border: 0;
  border-bottom: 1px solid var(--line);
  border-left: 3px solid transparent;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background 0.12s ease;
}

.row:last-child {
  border-bottom: 0;
}

.row:hover {
  background: var(--bg-sunken);
}

.row.on {
  background: var(--accent-soft);
  border-left-color: var(--accent);
}

.row__top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.row__code {
  color: var(--muted);
  font-size: 12px;
}

.row__title {
  color: var(--text);
  font-size: 13.5px;
  line-height: 1.5;
  font-weight: 500;
}

.row__meta {
  color: var(--faint);
  font-size: 11.5px;
}

.split__detail {
  min-width: 0;
}

.detail {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 18px 20px;
}

.detail__head h2 {
  margin: 8px 0 0;
  color: var(--text);
  font-size: 18px;
  font-weight: 650;
  line-height: 1.45;
}

.detail__title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.code {
  color: var(--text);
  font-size: 13px;
  font-weight: 600;
}

.detail__close {
  margin-left: auto;
}

.detail__meta {
  margin: 4px 0 0;
  font-size: 12px;
}

.detail__summary {
  margin: 0;
  color: var(--text);
  font-size: 13.5px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

.detail__scope {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.block h4,
.submission h4 {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 8px;
  color: var(--text);
  font-size: 13px;
  font-weight: 650;
}

.acceptance {
  margin: 0;
  padding-left: 20px;
  color: var(--text);
  font-size: 13px;
  line-height: 1.75;
}

.detail__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.steer-input {
  flex: 1 1 220px;
  width: auto;
  min-width: 0;
}

.submission {
  padding: 14px 15px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-sunken);
}

.sub-meta {
  margin: 0 0 8px;
  font-size: 12px;
  line-height: 1.6;
  word-break: break-word;
}

.files {
  margin: 0 0 8px;
  padding-left: 18px;
  color: var(--text);
  font-size: 12px;
  line-height: 1.7;
}

.verify {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin: 0 0 8px;
  font-size: 12px;
  word-break: break-word;
}

.verify__rerun {
  margin-left: auto;
}

.verify--rerun {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--line);
}

.fold {
  margin-top: 6px;
}

.fold summary {
  color: var(--accent);
  font-size: 12.5px;
  cursor: pointer;
}

.fold pre {
  margin: 8px 0 0;
  max-height: 220px;
  overflow: auto;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 11.5px/1.55 var(--mono);
  white-space: pre-wrap;
  word-break: break-word;
}

.fold pre.pre--text {
  font-family: var(--sans);
  font-size: 12.5px;
  line-height: 1.65;
}

.decide {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 8px;
}

.decide__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.hint-inline {
  margin: 0;
  font-size: 12px;
}

.resolved-line {
  margin: 8px 0 0;
  font-size: 12px;
  line-height: 1.6;
}

.report-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.sessions,
.ledger {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin: 8px 0 0;
  padding: 0;
  list-style: none;
}

.sessions li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}

.ledger li {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
  padding: 5px 8px;
  border-radius: var(--radius-sm);
  background: var(--bg-sunken);
  color: var(--text);
  font-size: 12px;
  line-height: 1.5;
}

.ledger li.failed {
  background: var(--bad-soft);
  color: var(--bad);
}

.ledger__actor {
  font-weight: 600;
}

.ledger__action {
  color: var(--accent);
}

.ledger li.failed .ledger__action,
.ledger li.failed .ledger__result {
  color: var(--bad);
}

.ledger__result {
  color: var(--muted);
  font-size: 11.5px;
  word-break: break-word;
}

@media (max-width: 980px) {
  .split {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 720px) {
  .page-head {
    flex-direction: column;
  }

  .create__row {
    grid-template-columns: 1fr;
  }
}
</style>
