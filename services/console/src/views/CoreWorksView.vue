<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { useDialog, useMessage } from "naive-ui";
import { ApiError } from "../api";
import {
  cancelAgentWork,
  decideAgentReport,
  dispatchAgentWork,
  fetchAgentReports,
  fetchAgentWork,
  fetchAgentWorks,
  fileAgentWork,
  reviewAgentWork,
  steerAgentWork,
  type AgentReport,
  type AgentSubmission,
  type AgentWork,
  type AgentWorkDetail,
} from "../coreApi";
import CoreReportCard from "../components/CoreReportCard.vue";
import ErrorBar from "../components/ErrorBar.vue";
import StatusTag from "../components/StatusTag.vue";
import {
  CORE_WORK_STATUS_LABEL,
  coreActionLabel,
  coreWorkStatusLabel,
  coreWorkTone,
  statusTone,
  verificationLabel,
} from "../labels";
import { useConsoleStore } from "../store";
import { formatShort } from "../time";

const FILTERS = [
  { value: "", label: "全部" },
  ...Object.entries(CORE_WORK_STATUS_LABEL).map(([value, label]) => ({ value, label })),
];

const route = useRoute();
const router = useRouter();
const dialog = useDialog();
const message = useMessage();
const store = useConsoleStore();

const canOperate = computed(() => store.can("ticket.operate"));
const canReview = computed(() => store.can("ticket.review"));
const canFile = computed(() => store.can("ticket.file"));

function filterFromQuery(): string {
  const raw = route.query.status;
  return typeof raw === "string" && raw in CORE_WORK_STATUS_LABEL ? raw : "";
}

const works = ref<AgentWork[]>([]);
const statusFilter = ref(filterFromQuery());
const openReports = ref<AgentReport[]>([]);
const loading = ref(true);
const refreshing = ref(false);
const error = ref<string | null>(null);
const unavailable = ref(false);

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

function errorText(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  return "请求失败";
}

function isGone(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404;
}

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
    unavailable.value = false;
  } catch (err) {
    if (!alive || seq !== worksSeq) return;
    if (isGone(err)) {
      unavailable.value = true;
      works.value = [];
      return;
    }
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
    // the open-report strip is auxiliary; the list and detail carry their own errors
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
    if (isGone(err)) detailError.value = `没有找到工作项 ${ref}`;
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
  void router.push({ path: `/core/works/${encodeURIComponent(work.code)}`, query: route.query });
}

function closeDetail() {
  void router.push({ path: "/core/works", query: route.query });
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

function countLabel(): string {
  if (loading.value) return "读取中";
  return `${works.value.length} 个`;
}

const workCode = computed(() => detail.value?.work.code ?? "");
const submission = computed<AgentSubmission | null>(() => detail.value?.latest_submission ?? null);
const verificationState = computed(() => submission.value?.verification?.state ?? "missing");
const verificationCommand = computed(() => submission.value?.verification?.command ?? "");
const verificationExit = computed(() => submission.value?.verification?.exit_code ?? null);
const verificationLog = computed(() => submission.value?.verification?.log_tail ?? "");

function submissionLabel(status: string): string {
  switch (status) {
    case "pending":
      return "待验收";
    case "revising":
      return "待修订";
    case "approved":
      return "已通过";
    case "rejected":
      return "已驳回";
    default:
      return status;
  }
}

function decisionSummary(decision: { result: Record<string, unknown> }): string {
  const result = decision.result ?? {};
  if (result.ok === false) return String(result.error ?? "失败");
  const parts: string[] = [];
  for (const key of ["work_code", "status", "work_status", "session_status"]) {
    if (typeof result[key] === "string" && result[key]) parts.push(String(result[key]));
  }
  if (result.resumed === true) parts.push("重新启动员工");
  if (result.memory_id) parts.push("记忆");
  return parts.join(" · ") || "成功";
}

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
      path: `/core/works/${encodeURIComponent(created.code)}`,
      query: route.query,
    });
  } catch (err) {
    if (isGone(err)) unavailable.value = true;
    else message.error(errorText(err));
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
    if (busy.value || reportBusy.value || creating.value) return;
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
  <section v-if="unavailable" class="core-works">
    <div class="notice">
      <h3>超级代理核心未启用</h3>
      <p>
        当前控制面没有挂载 <span class="mono">/internal/agent</span>。部署方设置
        <span class="mono">SKEIN_AGENT=1</span> 后，这里会出现工作项、方案审批与提交验收。
      </p>
    </div>
  </section>

  <section v-else class="core-works">
    <header class="head">
      <div>
        <h2>工作项</h2>
        <p class="muted">
          超级代理把每件事登记成一个工作项：先出方案等你批准，实施后提交等你验收；验收只记录结论，合并不在这里。
        </p>
      </div>
      <div class="head__side">
        <span class="count mono">{{ countLabel() }}</span>
        <button type="button" class="ghost" :disabled="refreshing" @click="refreshAll">
          {{ refreshing ? "刷新中" : "刷新" }}
        </button>
        <button
          v-if="canFile"
          type="button"
          class="primary"
          @click="createOpen = !createOpen"
        >
          {{ createOpen ? "收起" : "新建工作项" }}
        </button>
      </div>
    </header>

    <form v-if="createOpen && canFile" class="create" @submit.prevent="submitCreate">
      <h3>新建工作项（不经过对话，直接交给 Router 安排）</h3>
      <label class="field">
        标题
        <input v-model="createTitle" type="text" placeholder="一句话说清要做什么" maxlength="200" />
      </label>
      <label class="field">
        说明
        <textarea
          v-model="createSummary"
          rows="3"
          placeholder="背景、现状、期望；越具体，方案越准"
        ></textarea>
      </label>
      <label class="field">
        验收标准（每行一条）
        <textarea v-model="createAcceptance" rows="3" placeholder="可检查的一条规定一行"></textarea>
      </label>
      <div class="create__row">
        <label class="field">
          范围允许（逗号或换行分隔，可空）
          <input v-model="createAllow" type="text" placeholder="例如 backend/**, docs/**" />
        </label>
        <label class="field">
          范围禁止（可空）
          <input v-model="createDeny" type="text" placeholder="例如 frontend/**" />
        </label>
      </div>
      <label class="check">
        <input v-model="createPlanFirst" type="checkbox" />
        先出方案，经你批准后再实施（推荐）
      </label>
      <div class="create__actions">
        <button type="button" class="ghost" @click="createOpen = false">取消</button>
        <button type="submit" class="primary" :disabled="creating || !createTitle.trim()">
          {{ creating ? "创建中" : "创建并通知 Router" }}
        </button>
      </div>
    </form>

    <div class="filters" role="group" aria-label="状态筛选">
      <button
        v-for="item in FILTERS"
        :key="item.value || 'all'"
        type="button"
        class="filter"
        :class="{ on: statusFilter === item.value }"
        :aria-pressed="statusFilter === item.value"
        @click="applyFilter(item.value)"
      >
        {{ item.label }}
      </button>
    </div>

    <error-bar v-if="error" :message="error" @retry="loadWorks('load')" />

    <section v-if="openReports.length" class="pending" aria-label="待决定的上报">
      <h3 class="pending__title">
        待决定的上报
        <span class="count mono">{{ openReports.length }}</span>
      </h3>
      <core-report-card
        v-for="report in openReports"
        :key="report.id"
        :report="report"
        :can-review="canReview"
        :busy="reportBusy === report.id"
        @decide="decideReport"
      />
    </section>

    <div class="split">
      <div class="split__list">
        <div v-if="loading" class="hint" aria-busy="true">正在读取工作项…</div>
        <div v-else-if="!works.length" class="hint">
          {{ statusFilter ? "这个状态下没有工作项。" : "还没有工作项。和超级代理说一句，或在右上角新建一个。" }}
        </div>
        <div v-else class="list" role="list">
          <button
            v-for="work in works"
            :key="work.id"
            type="button"
            class="row"
            :class="{ on: selectedRef === work.code }"
            role="listitem"
            :aria-current="selectedRef === work.code ? 'true' : undefined"
            @click="openWork(work)"
          >
            <span class="row__top">
              <span class="row__code mono">{{ work.code }}</span>
              <status-tag
                :status="work.status"
                :label="coreWorkStatusLabel(work.status)"
                :tone="coreWorkTone(work.status)"
              />
              <span v-if="work.plan_first" class="chip">先出方案</span>
            </span>
            <span class="row__title">{{ work.title }}</span>
            <span class="row__meta">更新于 {{ formatShort(work.updated_at) }}</span>
          </button>
        </div>
      </div>

      <div class="split__detail">
        <div v-if="!selectedRef" class="hint detail-hint">
          从左边选一个工作项，查看它的方案、提交、会话和决策记录。
        </div>
        <error-bar v-else-if="detailError" :message="detailError" @retry="loadDetail" />
        <div v-else-if="detailLoading && !detail" class="hint" aria-busy="true">
          正在读取 {{ selectedRef }}…
        </div>

        <article v-else-if="detail" class="detail">
          <header class="detail__head">
            <div class="detail__title">
              <span class="code mono">{{ detail.work.code }}</span>
              <status-tag
                :status="detail.work.status"
                :label="coreWorkStatusLabel(detail.work.status)"
                :tone="coreWorkTone(detail.work.status)"
              />
              <span v-if="detail.work.plan_first" class="chip">先出方案</span>
              <button type="button" class="link detail__close" @click="closeDetail">收起</button>
            </div>
            <h3>{{ detail.work.title }}</h3>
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
              class="primary"
              :disabled="busy === `dispatch:${workCode}`"
              @click="dispatchWork(detail.work)"
            >
              {{ busy === `dispatch:${workCode}` ? "派工中" : "派工" }}
            </button>
            <template v-if="detail.work.status === 'active'">
              <input
                v-model="steerText"
                type="text"
                class="steer-input"
                placeholder="给正在工作的员工补充指示…"
                @keydown.enter.prevent="steerWork(detail.work)"
              />
              <button
                type="button"
                class="ghost"
                :disabled="busy === `steer:${workCode}` || !steerText.trim()"
                @click="steerWork(detail.work)"
              >
                指示
              </button>
            </template>
            <button
              v-if="detail.work.status !== 'done' && detail.work.status !== 'cancelled'"
              type="button"
              class="ghost danger"
              :disabled="busy === `cancel:${workCode}`"
              @click="cancelWork(detail.work)"
            >
              取消工作项
            </button>
          </div>

          <section v-if="submission" class="block submission">
            <h4>
              提交验收
              <status-tag :status="submission.status" :label="submissionLabel(submission.status)" />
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
              <status-tag
                :status="verificationState"
                :label="verificationLabel(verificationState)"
                :tone="statusTone(verificationState)"
              />
              <span v-if="verificationCommand" class="mono muted">{{ verificationCommand }}</span>
              <span v-if="verificationExit !== null" class="mono muted">exit {{ verificationExit }}</span>
            </p>
            <details v-if="verificationLog" class="fold">
              <summary>验证日志</summary>
              <pre>{{ verificationLog }}</pre>
            </details>
            <details v-if="submission.summary" class="fold">
              <summary>员工的实现说明</summary>
              <pre class="pre--text">{{ submission.summary }}</pre>
            </details>

            <div v-if="submission.status === 'pending' && canReview" class="decide">
              <textarea
                v-model="reviewNote"
                rows="2"
                placeholder="验收意见（退回修改必填：写清楚要改什么；驳回时说明原因）"
                :disabled="busy === `review:${workCode}`"
              ></textarea>
              <div class="decide__actions">
                <button
                  type="button"
                  class="primary"
                  :disabled="busy === `review:${workCode}`"
                  @click="reviewWork('approve')"
                >
                  通过验收
                </button>
                <button
                  type="button"
                  class="ghost"
                  :disabled="busy === `review:${workCode}`"
                  @click="reviewWork('request_changes')"
                >
                  退回修改
                </button>
                <button
                  type="button"
                  class="ghost danger"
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
              <core-report-card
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
                <status-tag :status="session.status" />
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
                <span class="ledger__action">{{ coreActionLabel(item.action) }}</span>
                <span class="ledger__result mono">{{ decisionSummary(item) }}</span>
              </li>
            </ul>
          </details>
        </article>
      </div>
    </div>
  </section>
</template>

<style scoped>
.core-works {
  width: 100%;
  max-width: 1200px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
}

.head h2 {
  margin: 0;
  color: var(--text);
  font-family: var(--serif);
  font-size: 24px;
  font-weight: 600;
  line-height: 1.35;
}

.head p {
  margin: 6px 0 0;
  font-size: 13px;
  line-height: 1.6;
}

.head__side {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 10px;
}

.count {
  color: var(--muted);
  font-size: 12px;
}

.ghost,
.primary {
  padding: 6px 12px;
  border-radius: 8px;
  font: 500 13px/1.4 var(--sans);
  cursor: pointer;
  transition: background 0.15s ease, border-color 0.15s ease;
}

.ghost {
  border: 1px solid var(--line-strong);
  background: var(--bg-elevated);
  color: var(--text);
}

.ghost:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.ghost.danger:hover:not(:disabled) {
  border-color: var(--bad);
  color: var(--bad);
}

.primary {
  padding: 7px 16px;
  border: 1px solid var(--accent);
  background: var(--accent);
  color: #fff;
  font-weight: 600;
}

.primary:hover:not(:disabled) {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
}

.ghost:disabled,
.primary:disabled {
  opacity: 0.45;
  cursor: default;
}

.link {
  border: none;
  background: none;
  color: var(--accent);
  font: 12.5px/1.4 var(--sans);
  cursor: pointer;
}

.link:hover {
  text-decoration: underline;
}

.filters {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.filter {
  padding: 4px 12px;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  font: 500 12.5px/1.4 var(--sans);
  cursor: pointer;
}

.filter:hover:not(.on) {
  border-color: var(--accent);
  color: var(--accent);
}

.filter.on {
  border-color: transparent;
  background: var(--accent-soft);
  color: var(--accent);
}

.hint {
  padding: 16px 18px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.notice {
  max-width: 600px;
  margin: 10vh auto 0;
  padding: 22px 24px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  text-align: center;
}

.notice h3 {
  margin: 0 0 8px;
  color: var(--text);
  font-size: 17px;
  font-weight: 600;
}

.notice p {
  margin: 0;
  color: var(--text);
  font-size: 13px;
  line-height: 1.7;
}

.create {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.create h3 {
  margin: 0;
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  color: var(--muted);
  font-size: 12px;
}

.field input,
.field textarea {
  width: 100%;
  padding: 7px 9px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 13px/1.55 var(--sans);
}

.field textarea {
  resize: vertical;
}

.field input:focus,
.field textarea:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.create__row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.check {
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

.pending__title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
}

.split {
  display: grid;
  grid-template-columns: minmax(280px, 360px) minmax(0, 1fr);
  gap: 14px;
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
  padding: 10px 14px;
  border: 0;
  border-bottom: 1px solid var(--line);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.row:last-child {
  border-bottom: 0;
}

.row:hover {
  background: var(--bg-sunken);
}

.row.on {
  background: var(--accent-soft);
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
}

.row__meta {
  color: var(--muted);
  font-size: 11.5px;
}

.chip {
  display: inline-flex;
  align-items: center;
  padding: 1px 7px;
  border-radius: 4px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.5;
  white-space: nowrap;
}

.split__detail {
  min-width: 0;
}

.detail-hint {
  text-align: center;
}

.detail {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 18px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.detail__head h3 {
  margin: 8px 0 0;
  color: var(--text);
  font-size: 17px;
  font-weight: 600;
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

.block h4 {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 8px;
  color: var(--text);
  font-size: 13px;
  font-weight: 600;
}

.acceptance {
  margin: 0;
  padding-left: 20px;
  color: var(--text);
  font-size: 13px;
  line-height: 1.7;
}

.detail__actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.steer-input {
  flex: 1 1 220px;
  min-width: 0;
  padding: 6px 9px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 13px/1.5 var(--sans);
}

.steer-input:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.submission {
  padding: 12px 14px;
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

.decide textarea {
  width: 100%;
  resize: vertical;
  padding: 7px 9px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 13px/1.55 var(--sans);
}

.decide textarea:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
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

.ledger li.failed .ledger__action {
  color: var(--bad);
}

.ledger__result {
  color: var(--muted);
  font-size: 11.5px;
  word-break: break-word;
}

.ledger li.failed .ledger__result {
  color: var(--bad);
}

@media (max-width: 980px) {
  .split {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 720px) {
  .head {
    flex-direction: column;
  }

  .head__side {
    align-self: stretch;
    justify-content: flex-end;
  }

  .create__row {
    grid-template-columns: 1fr;
  }
}
</style>
