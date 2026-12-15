<script setup lang="ts">
import { onMounted, onUnmounted, ref } from "vue";
import { NTag, useDialog } from "naive-ui";
import { ApiError, request } from "../api";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import { formatUnixFull } from "../time";

interface ExternalPrCheck {
  name: string;
  state: string;
  conclusion?: string;
  url: string;
}

interface ExternalPrReview {
  verdict: string;
  created_at: number;
  stale?: boolean;
  head_sha?: string;
  note?: string;
  actor?: string;
}

interface ExternalPr {
  id: string;
  repo_slug: string;
  number: number;
  head_sha: string;
  state: string;
  title: string;
  stale: boolean;
  review: ExternalPrReview | null;
  checks?: ExternalPrCheck[];
  diff?: { file_count: number; changed_lines: number };
  read_error?: string;
}

interface ExternalPrList {
  prs: ExternalPr[];
}

type ReviewDecision = "approve" | "reject";
type CheckTag = "default" | "info" | "success" | "warning" | "error";

interface CheckView {
  name: string;
  state: string;
  href: string;
  type: CheckTag;
}

const DECISION_LABELS: Record<string, string> = {
  approve: "通过",
  reject: "拒绝",
  comment: "评论",
};

const dialog = useDialog();
const prs = ref<ExternalPr[]>([]);
const loading = ref(false);
const error = ref<string | null>(null);
const busy = ref<Record<string, "approve" | "reject" | "">>({});
const cardError = ref<Record<string, string>>({});

let alive = true;

function fetchExternalPrs(): Promise<ExternalPrList> {
  return request<ExternalPrList>("/internal/external-prs");
}

function reviewExternalPr(
  id: string,
  body: { verdict: ReviewDecision; head_sha?: string; note?: string },
): Promise<{ ok: true }> {
  return request<{ ok: true }>(`/internal/external-prs/${encodeURIComponent(id)}/reviews`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

function httpUrl(value: string): string {
  const text = (value || "").trim();
  if (!text) return "";
  try {
    const url = new URL(text);
    if (url.protocol !== "http:" && url.protocol !== "https:") return "";
    return url.href;
  } catch {
    return "";
  }
}

function shortSha(sha: string): string {
  const value = (sha || "").trim();
  if (!value) return "—";
  return value.length > 7 ? value.slice(0, 7) : value;
}

function decisionLabel(decision: string): string {
  return DECISION_LABELS[decision] ?? decision;
}

function recordedReview(pr: ExternalPr): ExternalPrReview | null {
  const review = pr.review;
  if (!review || review.stale) return null;
  if (review.head_sha && review.head_sha !== pr.head_sha) return null;
  if (typeof review.verdict !== "string" || !review.verdict.trim()) return null;
  const created_at =
    typeof review.created_at === "number" && Number.isFinite(review.created_at) ? review.created_at : 0;
  return { verdict: review.verdict, created_at };
}

function reviewText(pr: ExternalPr): string {
  const review = recordedReview(pr);
  if (!review) return "";
  return `已记录：${decisionLabel(review.verdict)} · ${formatUnixFull(review.created_at, "—", { precision: "minutes", unit: "auto" })}`;
}

function checkTagType(state: string): CheckTag {
  const value = state.trim().toLowerCase();
  if (["success", "successful", "passed", "pass", "ok"].includes(value)) return "success";
  if (
    ["failure", "failed", "fail", "error", "timed_out", "startup_failure", "action_required"].includes(
      value,
    )
  ) {
    return "error";
  }
  if (["pending", "queued", "in_progress", "expected", "waiting", "running"].includes(value)) {
    return "warning";
  }
  if (value === "completed") return "info";
  return "default";
}

function checkViews(checks: ExternalPr["checks"] | undefined): CheckView[] {
  if (!Array.isArray(checks)) return [];
  return checks
    .filter((item) => item && typeof item === "object")
    .map((item) => {
      const state = typeof item.state === "string" ? item.state : "";
      const name = (typeof item.name === "string" && item.name.trim()) || state || "检查";
      return {
        name,
        state,
        href: httpUrl(typeof item.url === "string" ? item.url : ""),
        type: checkTagType(state),
      };
    });
}

function listErrorText(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 404) {
      return "外部 PR 接口不可用。确认控制面已设置 SKEIN_PR_REVIEW=read 后再试。";
    }
    if (err.status === 403) return "没有读取权限";
    if (err.status >= 500) return "控制面读取外部 PR 失败，请稍后重试。";
    return err.message || `请求失败（HTTP ${err.status}）`;
  }
  return err instanceof Error && err.message ? err.message : "网络错误";
}

async function load() {
  loading.value = true;
  error.value = null;
  try {
    const body = await fetchExternalPrs();
    if (!alive) return;
    const rows = body && Array.isArray(body.prs) ? body.prs : [];
    const detailed = await Promise.all(
      rows.map(async (pr) => {
        try {
          const detail = await request<ExternalPr>(
            `/internal/external-prs/${encodeURIComponent(pr.id)}`,
          );
          return { ...pr, ...detail };
        } catch {
          return pr;
        }
      }),
    );
    if (!alive) return;
    prs.value = detailed;
    const nextErrors: Record<string, string> = {};
    for (const pr of detailed) {
      if (pr.read_error) nextErrors[pr.id] = "diff 与 CI 暂时读不到";
    }
    cardError.value = nextErrors;
  } catch (err) {
    if (!alive) return;
    prs.value = [];
    error.value = listErrorText(err);
  } finally {
    if (alive) loading.value = false;
  }
}

async function submitReview(id: string, decision: "approve" | "reject") {
  const current = prs.value.find((item) => item.id === id);
  if (!current || recordedReview(current)) return;
  busy.value = { ...busy.value, [id]: decision };
  const nextErrors = { ...cardError.value };
  delete nextErrors[id];
  cardError.value = nextErrors;
  try {
    await reviewExternalPr(id, { verdict: decision, head_sha: current.head_sha });
    if (!alive) return;
    const created_at = Math.floor(Date.now() / 1000);
    prs.value = prs.value.map((item) =>
      item.id === id
        ? {
            ...item,
            stale: false,
            review: { verdict: decision, created_at, stale: false, head_sha: item.head_sha },
          }
        : item,
    );
  } catch (err) {
    if (!alive) return;
    const message =
      err instanceof ApiError && err.status === 403
        ? "需要 pr.review 权限"
        : err instanceof ApiError && err.status === 409 && err.message === "stale_head"
          ? "head 已变化，请刷新后再审阅"
          : err instanceof ApiError && err.status === 409
            ? "这个 head 已经记录过审阅"
            : err instanceof Error && err.message
              ? err.message
              : "审阅失败";
    cardError.value = { ...cardError.value, [id]: message };
  } finally {
    if (alive) busy.value = { ...busy.value, [id]: "" };
  }
}

function confirmReview(pr: ExternalPr, decision: "approve" | "reject") {
  if (recordedReview(pr) || busy.value[pr.id]) return;
  const label = `${pr.repo_slug}#${pr.number}`;
  dialog.warning({
    title: decision === "approve" ? `通过 ${label}？` : `拒绝 ${label}？`,
    content: decision === "approve" ? "确认后会把这次审阅记录为通过。" : "确认后会把这次审阅记录为拒绝。",
    positiveText: decision === "approve" ? "通过" : "拒绝",
    negativeText: "取消",
    showIcon: false,
    positiveButtonProps: decision === "reject" ? { type: "error" } : { type: "primary" },
    onPositiveClick: () => submitReview(pr.id, decision),
  });
}

onMounted(() => {
  void load();
});

onUnmounted(() => {
  alive = false;
});
</script>

<template>
  <section class="external-prs">
    <header class="external-prs__head">
      <div>
        <h2>外部 PR 审阅</h2>
        <p class="muted">审阅外部仓库的拉取请求。此功能需要控制面设置 <code>SKEIN_PR_REVIEW=read</code>。</p>
      </div>
      <button type="button" class="ghost" :disabled="loading" @click="load">
        {{ loading ? "刷新中" : "刷新" }}
      </button>
    </header>

    <error-bar v-if="error" :message="error" @retry="load" />
    <p v-else-if="loading && !prs.length" class="muted">正在读取外部 PR…</p>
    <empty-state
      v-else-if="!prs.length"
      title="没有外部 PR"
      description="当前没有待审阅的外部拉取请求。"
    />
    <div v-else class="cards">
      <article v-for="pr in prs" :key="pr.id" class="card">
        <div class="card__top">
          <span class="card__repo">{{ pr.repo_slug }}#{{ pr.number }}</span>
          <span class="muted">{{ pr.state || "—" }}</span>
          <n-tag v-if="pr.stale" type="warning" size="small">head 已更新，请重新核对</n-tag>
        </div>
        <h3 class="card__title">{{ pr.title || "无标题" }}</h3>
        <p class="card__meta">
          <span class="mono" :title="pr.head_sha">head {{ shortSha(pr.head_sha) }}</span>
        </p>
        <div class="card__checks" aria-label="CI 检查">
          <template v-if="checkViews(pr.checks).length">
            <template v-for="(check, index) in checkViews(pr.checks)" :key="`${pr.id}-${index}`">
              <a
                v-if="check.href"
                class="check"
                :href="check.href"
                target="_blank"
                rel="noopener noreferrer"
                :title="check.state || check.name"
              >
                <span class="chip" :class="`chip--${check.type}`">{{ check.name }}</span>
              </a>
              <span
                v-else
                class="chip"
                :class="`chip--${check.type}`"
                :title="check.state || check.name"
              >
                {{ check.name }}
              </span>
            </template>
          </template>
          <span v-else class="muted">无 CI 检查</span>
        </div>
        <p v-if="cardError[pr.id]" class="card__error" role="alert">{{ cardError[pr.id] }}</p>
        <p v-if="reviewText(pr)" class="card__recorded">{{ reviewText(pr) }}</p>
        <div v-else class="card__actions">
          <button
            type="button"
            class="primary"
            :disabled="Boolean(busy[pr.id])"
            @click="confirmReview(pr, 'approve')"
          >
            {{ busy[pr.id] === "approve" ? "提交中" : "通过" }}
          </button>
          <button
            type="button"
            class="danger"
            :disabled="Boolean(busy[pr.id])"
            @click="confirmReview(pr, 'reject')"
          >
            {{ busy[pr.id] === "reject" ? "提交中" : "拒绝" }}
          </button>
        </div>
      </article>
    </div>
  </section>
</template>

<style scoped>
.external-prs__head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}

.external-prs__head h2 {
  margin: 0;
  color: var(--text);
  font-family: var(--serif);
  font-size: 24px;
  font-weight: 600;
  letter-spacing: 0;
  line-height: 1.35;
}

.external-prs__head p {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.external-prs__head code {
  font-family: var(--mono);
  font-size: 12px;
  color: var(--accent);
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

.cards {
  display: grid;
  gap: 12px;
}

.card {
  padding: 18px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.card__top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  font-size: 13px;
}

.card__repo {
  color: var(--muted);
  font-family: var(--mono);
  font-size: 12px;
  text-decoration: none;
}

a.card__repo:hover,
a.card__repo:focus-visible {
  color: var(--accent);
  text-decoration: underline;
}

.card__title {
  margin: 8px 0 0;
  color: var(--text);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.45;
}

.card__meta {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 12px;
}

.card__meta .mono {
  font-family: var(--mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.card__checks {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-top: 12px;
  font-size: 12px;
}

.check {
  color: inherit;
  text-decoration: none;
  border-radius: 999px;
}

.chip {
  display: inline-flex;
  align-items: center;
  padding: 2px 9px;
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
  white-space: nowrap;
}

.chip--success {
  background: var(--ok-soft);
  color: var(--ok);
}

.chip--warning {
  background: var(--warn-soft);
  color: var(--warn);
}

.chip--error {
  background: var(--bad-soft);
  color: var(--bad);
}

.chip--default {
  background: var(--bg-sunken);
  color: var(--muted);
}

.chip--info {
  background: var(--info-soft);
  color: var(--info);
}

.card__error {
  margin: 12px 0 0;
  padding: 8px 12px;
  border: 1px solid color-mix(in srgb, var(--bad) 30%, transparent);
  border-radius: 8px;
  background: var(--bad-soft);
  color: var(--bad);
  font-size: 13px;
}

.card__recorded {
  margin: 12px 0 0;
  color: var(--text);
  font-size: 13px;
}

.card__actions {
  display: flex;
  gap: 8px;
  margin-top: 14px;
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

.primary:disabled,
.danger:disabled {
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
</style>
