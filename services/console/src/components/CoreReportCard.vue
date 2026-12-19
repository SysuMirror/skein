<script setup lang="ts">
import { computed, ref } from "vue";
import type { AgentReport } from "../coreApi";
import {
  coreReportKindLabel,
  coreReportStatusLabel,
  statusTone,
  type StatusTone,
} from "../labels";
import { formatShort } from "../time";
import StatusTag from "./StatusTag.vue";

const props = defineProps<{
  report: AgentReport;
  canReview: boolean;
  busy?: boolean;
}>();
const emit = defineEmits<{
  (
    event: "decide",
    report: AgentReport,
    decision: "approve" | "reject" | "request_changes",
    note: string,
  ): void;
}>();

const note = ref("");

const kindTone = computed<StatusTone>(() => {
  if (props.report.kind === "blocker") return "bad";
  if (props.report.kind === "plan") return "info";
  return "warn";
});

const open = computed(() => props.report.status === "open");

const proposalSections = computed(() => {
  const proposal = props.report.proposal ?? {};
  const labels: Record<string, string> = {
    analysis: "分析",
    steps: "步骤",
    files: "涉及文件",
    risks: "风险",
    verification: "验证",
  };
  const known = new Set(["summary", ...Object.keys(labels)]);
  const sections: { label: string; lines: string[] }[] = [];
  for (const key of Object.keys(labels)) {
    const value = proposal[key];
    if (value == null || value === "" || value === "") continue;
    if (Array.isArray(value) && value.length === 0) continue;
    const lines = Array.isArray(value)
      ? value.map((item) => String(item))
      : [String(value)];
    if (lines.every((line) => !line.trim())) continue;
    sections.push({ label: labels[key], lines });
  }
  const rest = Object.keys(proposal).filter(
    (key) => !known.has(key) && proposal[key] != null && proposal[key] !== "",
  );
  if (rest.length) {
    sections.push({
      label: "其他",
      lines: rest.map((key) => {
        const value = proposal[key];
        return `${key}: ${typeof value === "string" ? value : JSON.stringify(value)}`;
      }),
    });
  }
  return sections;
});

function decide(decision: "approve" | "reject" | "request_changes") {
  if (props.busy) return;
  // The note stays until the report resolves, so a failed decision does not lose it.
  emit("decide", props.report, decision, note.value.trim());
}
</script>

<template>
  <article
    class="report"
    :class="{ 'report--open': open, 'report--resolved': !open }"
    :aria-label="`${coreReportKindLabel(report.kind)}上报`"
  >
    <header class="report__head">
      <status-tag :status="report.kind" :label="coreReportKindLabel(report.kind)" :tone="kindTone" />
      <router-link
        v-if="report.work_code"
        :to="`/core/works/${encodeURIComponent(report.work_code)}`"
        class="report__work mono"
      >
        {{ report.work_code }}
      </router-link>
      <status-tag
        :status="report.status"
        :label="coreReportStatusLabel(report.status)"
        :tone="statusTone(report.status)"
      />
      <span v-if="report.needs_decision && open" class="report__flag">需要你决定</span>
      <span class="report__time mono">{{ formatShort(report.created_at) }}</span>
    </header>

    <p class="report__summary">{{ report.summary }}</p>

    <details v-if="proposalSections.length" class="report__proposal">
      <summary>查看{{ report.kind === "plan" ? "方案" : "详情" }}</summary>
      <dl>
        <template v-for="section in proposalSections" :key="section.label">
          <dt>{{ section.label }}</dt>
          <dd>
            <ul v-if="section.lines.length > 1 || section.label === '步骤' || section.label === '涉及文件' || section.label === '风险'">
              <li v-for="(line, index) in section.lines" :key="index">{{ line }}</li>
            </ul>
            <p v-else>{{ section.lines[0] }}</p>
          </dd>
        </template>
      </dl>
    </details>

    <div v-if="open && canReview" class="report__decide">
      <textarea
        v-model="note"
        rows="2"
        :placeholder="
          report.kind === 'plan'
            ? '决定说明（退回修改时写清楚要改什么；批准时可留空）'
            : '决定说明（交给员工时作为指示；可留空）'
        "
        :disabled="busy"
      ></textarea>
      <div class="report__actions">
        <button type="button" class="btn btn--primary" :disabled="busy" @click="decide('approve')">
          {{ report.kind === "plan" ? "批准方案" : "批准" }}
        </button>
        <button
          v-if="report.kind === 'plan'"
          type="button"
          class="btn"
          :disabled="busy"
          @click="decide('request_changes')"
        >
          退回修改
        </button>
        <button
          type="button"
          class="btn btn--danger"
          :disabled="busy"
          @click="decide('reject')"
        >
          拒绝
        </button>
      </div>
    </div>
    <p v-else-if="open" class="report__hint muted">
      只有管理员或负责人可以决定；你可以先查看{{ report.kind === "plan" ? "方案" : "内容" }}。
    </p>
    <p v-else class="report__resolved muted">
      {{ report.decision || report.status }}
      <template v-if="report.decided_by"> · {{ report.decided_by }}</template>
      <template v-if="report.decided_at"> · {{ formatShort(report.decided_at) }}</template>
      <template v-if="report.decision_note"> · {{ report.decision_note }}</template>
    </p>
  </article>
</template>

<style scoped>
.report {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.report--open {
  border-color: color-mix(in srgb, var(--warn) 35%, var(--line));
}

.report__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.report__work {
  color: var(--accent);
  font-size: 12px;
  text-decoration: none;
}

.report__work:hover {
  text-decoration: underline;
}

.report__flag {
  padding: 1px 7px;
  border-radius: 4px;
  background: var(--warn-soft);
  color: var(--warn);
  font-size: 11.5px;
  font-weight: 600;
}

.report__time {
  margin-left: auto;
  color: var(--muted);
  font-size: 11.5px;
}

.report__summary {
  margin: 0;
  color: var(--text);
  font-size: 13.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.report__proposal summary {
  color: var(--accent);
  font-size: 12.5px;
  cursor: pointer;
}

.report__proposal dl {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 6px 12px;
  margin: 8px 0 0;
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--bg-sunken);
  font-size: 12.5px;
  line-height: 1.6;
}

.report__proposal dt {
  color: var(--muted);
  white-space: nowrap;
}

.report__proposal dd {
  margin: 0;
  color: var(--text);
  word-break: break-word;
}

.report__proposal ul {
  margin: 0;
  padding-left: 18px;
}

.report__proposal p {
  margin: 0;
}

.report__decide {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.report__decide textarea {
  width: 100%;
  resize: vertical;
  padding: 7px 9px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 13px/1.55 var(--sans);
}

.report__decide textarea:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.report__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.btn {
  padding: 5px 12px;
  border: 1px solid var(--line-strong);
  border-radius: 6px;
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 12.5px/1.4 var(--sans);
  cursor: pointer;
}

.btn:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.btn:disabled {
  opacity: 0.45;
  cursor: default;
}

.btn--primary {
  border-color: var(--accent);
  background: var(--accent);
  color: #fff;
}

.btn--primary:hover:not(:disabled) {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
  color: #fff;
}

.btn--danger:hover:not(:disabled) {
  border-color: var(--bad);
  color: var(--bad);
}

.report__hint,
.report__resolved {
  margin: 0;
  font-size: 12px;
  line-height: 1.55;
}
</style>
