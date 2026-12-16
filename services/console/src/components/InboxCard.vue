<script setup lang="ts">
import { computed } from "vue";
import { NTooltip } from "naive-ui";
import StatusTag from "./StatusTag.vue";
import { sourceLabel, verificationLabel } from "../labels";
import { formatFull } from "../time";

const props = defineProps<{
  group: string;
  card: Record<string, unknown>;
}>();

const ACTION_LABEL: Record<string, string> = {
  ask_human: "请人决定",
  reply: "回复",
  dispatch: "派工",
  create_ticket: "建单",
  cancel: "取消执行",
  inspect: "查看工单",
};

const SCOPE_LABEL: Record<string, string> = {
  tick: "巡检",
  chat: "对话",
  command: "命令",
};

const REASON_LABEL: Record<string, string> = {
  no_repo_target: "没有在线仓库可以派工",
  multiple_repo_targets: "有多个仓库，需要人来选",
  model_unavailable: "模型不可用",
  repeated_dispatch_failures: "连续派工失败，已暂停自动派工",
  ticket_not_named: "提到了未点名的工单，等待确认",
  below_min_confidence: "模型把握不足，等待确认",
};

const BLOCKED_KIND: Record<string, string> = {
  router_blocked: "路由受阻",
  resume_unavailable: "无法续办",
};

const DISCLOSURE_KIND: Record<string, string> = {
  "ticket.status": "状态回调",
  "ticket.candidate": "候选通知",
  "thread.reply": "原渠道回复",
};

interface ReviewModel {
  kind: "review";
  code: string;
  title: string;
  to: string;
  sha: string;
  shaFull: string;
  verification: string;
  control: string;
  prUrl: string;
  prLabel: string;
  stamp: string;
}

interface ChangesModel {
  kind: "changes";
  code: string;
  title: string;
  to: string;
  sha: string;
  shaFull: string;
  active: boolean;
  requestedBy: string;
  reason: string;
  stamp: string;
}

interface DecisionModel {
  kind: "decision";
  action: string;
  scope: string;
  reason: string;
  code: string;
  detail: string;
  to: string;
  stamp: string;
}

interface BlockedModel {
  kind: "blocked";
  label: string;
  reason: string;
  source: string;
  to: string;
  stamp: string;
}

interface DisclosureModel {
  kind: "disclosure";
  label: string;
  error: string;
  preview: string;
  truncated: boolean;
  attempts: number;
  stamp: string;
}

interface UnknownModel {
  kind: "unknown";
  text: string;
  stamp: string;
}

type CardModel =
  | ReviewModel
  | ChangesModel
  | DecisionModel
  | BlockedModel
  | DisclosureModel
  | UnknownModel;

function text(card: Record<string, unknown>, key: string): string {
  const value = card[key];
  return typeof value === "string" ? value : "";
}

function num(card: Record<string, unknown>, key: string): number {
  const value = card[key];
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function named(map: Record<string, string>, value: string): string {
  const key = value.trim();
  if (!key) return "—";
  return map[key] ?? key;
}

function ticketTo(id: string): string {
  const trimmed = id.trim();
  return trimmed ? `/tickets/${encodeURIComponent(trimmed)}` : "";
}

// Same absolute stamp as EventsView. Relative ages would move on every clock tick.
function stampFrom(card: Record<string, unknown>, keys: string[]): string {
  for (const key of keys) {
    const value = card[key];
    if (typeof value === "number") return formatFull(value);
  }
  return "—";
}

function collapsed(value: string): string {
  return value.replace(/\s+/g, " ").trim();
}

function preview(value: string): string {
  const textValue = collapsed(value);
  if (!textValue) return "—";
  const chars = Array.from(textValue);
  return chars.length <= 120 ? textValue : `${chars.slice(0, 119).join("")}…`;
}

function isTruncated(value: string): boolean {
  return Array.from(collapsed(value)).length > 120;
}

const cardView = computed<CardModel>(() => {
  const card = props.card;
  if (props.group === "review") {
    const code = text(card, "code").trim() || "—";
    const full = text(card, "head_sha").trim();
    return {
      kind: "review",
      code,
      title: text(card, "title").trim() || "—",
      to: ticketTo(text(card, "ticket_id")),
      sha: full ? full.slice(0, 10) : "—",
      shaFull: full,
      verification: text(card, "verification_state"),
      control: text(card, "control_verification_state"),
      prUrl: text(card, "pr_url").trim(),
      prLabel: code === "—" ? "打开拉取请求" : `打开 ${code} 的拉取请求`,
      stamp: stampFrom(card, ["updated_at"]),
    };
  }
  if (props.group === "changes") {
    const code = text(card, "code").trim() || "—";
    const full = text(card, "head_sha").trim();
    return {
      kind: "changes",
      code,
      title: text(card, "title").trim() || "—",
      to: ticketTo(text(card, "ticket_id")),
      sha: full ? full.slice(0, 10) : "—",
      shaFull: full,
      active: card.active === true,
      requestedBy: text(card, "requested_by").trim(),
      reason: preview(text(card, "reason")),
      stamp: stampFrom(card, ["updated_at"]),
    };
  }
  if (props.group === "decision") {
    const scope = text(card, "scope").trim();
    const args =
      card.args && typeof card.args === "object" && !Array.isArray(card.args)
        ? (card.args as Record<string, unknown>)
        : {};
    const failures = num(args, "failures");
    const lastError = text(args, "last_error").trim();
    const detail = [
      failures ? `已失败 ${failures} 次` : "",
      lastError ? `上次错误：${preview(lastError)}` : "",
    ]
      .filter(Boolean)
      .join(" · ");
    return {
      kind: "decision",
      action: named(ACTION_LABEL, text(card, "action")),
      scope: scope ? (SCOPE_LABEL[scope] ?? scope) : "",
      reason: named(REASON_LABEL, text(card, "reason")),
      code: text(card, "ticket_code").trim(),
      detail,
      to: ticketTo(text(card, "ticket_id")) || "/agent",
      stamp: stampFrom(card, ["created_at"]),
    };
  }
  if (props.group === "blocked") {
    const source = text(card, "source").trim();
    return {
      kind: "blocked",
      label: named(BLOCKED_KIND, text(card, "kind")),
      reason: named(REASON_LABEL, text(card, "reason")),
      source: source ? sourceLabel(source) : "",
      to: ticketTo(text(card, "ticket_id")),
      stamp: stampFrom(card, ["at"]),
    };
  }
  if (props.group === "disclosure") {
    const error = text(card, "last_error");
    return {
      kind: "disclosure",
      label: named(DISCLOSURE_KIND, text(card, "kind")),
      error,
      preview: preview(error),
      truncated: isTruncated(error),
      attempts: num(card, "attempts"),
      stamp: stampFrom(card, ["updated_at", "created_at"]),
    };
  }
  return {
    kind: "unknown",
    text: text(card, "reason").trim() || text(card, "title").trim() || "—",
    stamp: stampFrom(card, ["updated_at", "created_at", "at"]),
  };
});
</script>

<template>
  <article class="inbox-card" :class="`inbox-card--${cardView.kind}`">
    <div class="inbox-card__main">
      <template v-if="cardView.kind === 'review'">
        <router-link v-if="cardView.to" :to="cardView.to" class="inbox-card__link mono">
          {{ cardView.code }}
        </router-link>
        <span v-else class="mono">{{ cardView.code }}</span>
        <span class="inbox-card__title">{{ cardView.title }}</span>
        <span class="inbox-card__sha mono" :title="cardView.shaFull || undefined">{{ cardView.sha }}</span>
        <status-tag
          :status="cardView.verification"
          :label="`验证 ${verificationLabel(cardView.verification)}`"
        />
        <status-tag
          :status="cardView.control"
          :label="`复核 ${verificationLabel(cardView.control)}`"
        />
        <a
          v-if="cardView.prUrl"
          class="inbox-card__pr"
          :href="cardView.prUrl"
          target="_blank"
          rel="noreferrer"
          :aria-label="cardView.prLabel"
        >
          <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
            <path
              fill="none"
              stroke="currentColor"
              stroke-width="1.4"
              d="M6 3H3.5A1.5 1.5 0 0 0 2 4.5v8A1.5 1.5 0 0 0 3.5 14h8a1.5 1.5 0 0 0 1.5-1.5V10"
            />
            <path fill="none" stroke="currentColor" stroke-width="1.4" d="M9 2h5v5" />
            <path fill="none" stroke="currentColor" stroke-width="1.4" d="M14 2 7.5 8.5" />
          </svg>
        </a>
      </template>

      <template v-else-if="cardView.kind === 'changes'">
        <router-link v-if="cardView.to" :to="cardView.to" class="inbox-card__link mono">
          {{ cardView.code }}
        </router-link>
        <span v-else class="mono">{{ cardView.code }}</span>
        <span class="inbox-card__title">{{ cardView.title }}</span>
        <span class="inbox-card__sha mono" :title="cardView.shaFull || undefined">{{ cardView.sha }}</span>
        <span class="muted">{{ cardView.active ? "修改中" : "等待修改" }}</span>
        <span class="inbox-card__reason">
          <template v-if="cardView.requestedBy">{{ cardView.requestedBy }}：</template>{{ cardView.reason }}
        </span>
      </template>

      <router-link
        v-else-if="cardView.kind === 'decision'"
        :to="cardView.to"
        class="inbox-card__block"
      >
        <span class="inbox-card__action">{{ cardView.action }}</span>
        <span v-if="cardView.code" class="mono">{{ cardView.code }}</span>
        <span v-if="cardView.scope" class="muted">{{ cardView.scope }}</span>
        <span class="inbox-card__reason">{{ cardView.reason }}</span>
        <span v-if="cardView.detail" class="inbox-card__reason">{{ cardView.detail }}</span>
      </router-link>

      <template v-else-if="cardView.kind === 'blocked'">
        <router-link v-if="cardView.to" :to="cardView.to" class="inbox-card__block">
          <span class="inbox-card__kicker">{{ cardView.label }}</span>
          <span v-if="cardView.source" class="muted">{{ cardView.source }}</span>
          <span class="inbox-card__reason">{{ cardView.reason }}</span>
        </router-link>
        <template v-else>
          <span class="inbox-card__kicker">{{ cardView.label }}</span>
          <span v-if="cardView.source" class="muted">{{ cardView.source }}</span>
          <span class="inbox-card__reason">{{ cardView.reason }}</span>
        </template>
      </template>

      <template v-else-if="cardView.kind === 'disclosure'">
        <span class="inbox-card__kicker">{{ cardView.label }}</span>
        <span class="inbox-card__attempts">尝试 {{ cardView.attempts }} 次</span>
        <div class="inbox-card__error">
          <n-tooltip v-if="cardView.truncated" placement="top">
            <template #trigger>
              <span>{{ cardView.preview }}</span>
            </template>
            <span class="inbox-card__full">{{ cardView.error }}</span>
          </n-tooltip>
          <span v-else>{{ cardView.preview }}</span>
        </div>
      </template>

      <span v-else class="inbox-card__reason">{{ cardView.text }}</span>
    </div>
    <time class="inbox-card__time mono">{{ cardView.stamp }}</time>
  </article>
</template>

<style scoped>
.inbox-card {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  min-width: 0;
  padding: 10px 14px;
  background: var(--bg-elevated);
}

.inbox-card:hover {
  background: var(--bg-sunken);
}

.inbox-card__main {
  display: flex;
  flex: 1 1 auto;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
  min-width: 0;
}

.inbox-card__title {
  flex: 1 1 160px;
  min-width: 0;
  color: var(--text);
  font-size: 13px;
  overflow-wrap: anywhere;
}

.inbox-card__sha {
  color: var(--muted);
  font-size: 12px;
}

.inbox-card__link {
  color: var(--accent);
  font-size: 12px;
  text-decoration: none;
}

.inbox-card__link:hover,
.inbox-card__link:focus-visible {
  color: var(--accent-hover);
  text-decoration: underline;
}

.inbox-card__block {
  display: flex;
  flex: 1 1 auto;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px 10px;
  min-width: 0;
  color: inherit;
  text-decoration: none;
}

.inbox-card__action,
.inbox-card__kicker {
  color: var(--accent);
  font-size: 12px;
  font-weight: 600;
}

.inbox-card--blocked .inbox-card__kicker {
  color: var(--bad);
}

.inbox-card--disclosure .inbox-card__kicker {
  color: var(--violet);
}

.inbox-card__block:hover .inbox-card__action,
.inbox-card__block:focus-visible .inbox-card__action,
.inbox-card__block:hover .inbox-card__kicker,
.inbox-card__block:focus-visible .inbox-card__kicker {
  text-decoration: underline;
}

.inbox-card__link:focus-visible,
.inbox-card__block:focus-visible,
.inbox-card__pr:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.inbox-card__reason,
.inbox-card__error {
  flex: 1 1 100%;
  min-width: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.inbox-card__attempts {
  color: var(--muted);
  font-size: 12px;
}

.inbox-card__pr {
  display: inline-flex;
  align-items: center;
  color: var(--accent);
}

.inbox-card__pr:hover,
.inbox-card__pr:focus-visible {
  color: var(--accent-hover);
}

.inbox-card__time {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}

.inbox-card__full {
  display: block;
  max-width: 420px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
