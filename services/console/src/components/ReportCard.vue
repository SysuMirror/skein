<script setup lang="ts">
import { computed, ref } from "vue";
import type { AgentReport } from "../coreApi";
import { actorLabel, reportKindLabel, reportStatusLabel, statusTone, type StatusTone } from "../labels";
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
const open = computed(() => props.report.status === "open");
const scopeWarning = computed(() =>
  open.value && props.report.kind === "plan" ? props.report.scope_warning?.trim() : "",
);
const informational = computed(() => props.report.kind === "progress");
const needsDecision = computed(() => open.value && !informational.value);
const kindTone = computed<StatusTone>(() => {
  if (props.report.kind === "blocker") return "bad";
  if (props.report.kind === "plan") return "info";
  if (props.report.kind === "progress") return "neutral";
  return "warn";
});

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
    if (value == null || value === "") continue;
    if (Array.isArray(value) && value.length === 0) continue;
    const lines = Array.isArray(value) ? value.map((item) => String(item)) : [String(value)];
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

const listLabels = new Set(["步骤", "涉及文件", "风险"]);

function decide(decision: "approve" | "reject" | "request_changes") {
  if (props.busy || (decision === "approve" && scopeWarning.value)) return;
  // The note stays until the report resolves, so a failed decision does not lose it.
  emit("decide", props.report, decision, note.value.trim());
}
</script>

<template>
  <article class="report" :class="{ 'report--open': open }" :aria-label="`${reportKindLabel(report.kind)}上报`">
    <header class="report__head">
      <StatusTag :status="report.kind" :label="reportKindLabel(report.kind)" :tone="kindTone" />
      <router-link
        v-if="report.work_code"
        :to="`/works/${encodeURIComponent(report.work_code)}`"
        class="report__work mono"
      >
        {{ report.work_code }}
      </router-link>
      <StatusTag :status="report.status" :label="reportStatusLabel(report.status)" :tone="statusTone(report.status)" />
      <span v-if="needsDecision" class="report__flag">需要你决定</span>
      <span class="report__time mono">{{ formatShort(report.created_at) }}</span>
    </header>

    <p class="report__summary">{{ report.summary }}</p>
    <div v-if="scopeWarning" class="callout callout--warn" role="alert">{{ scopeWarning }}</div>

    <details v-if="proposalSections.length" class="report__proposal">
      <summary>查看{{ report.kind === "plan" ? "方案" : "详情" }}</summary>
      <dl>
        <template v-for="section in proposalSections" :key="section.label">
          <dt>{{ section.label }}</dt>
          <dd>
            <ul v-if="section.lines.length > 1 || listLabels.has(section.label)">
              <li v-for="(line, index) in section.lines" :key="index">{{ line }}</li>
            </ul>
            <p v-else>{{ section.lines[0] }}</p>
          </dd>
        </template>
      </dl>
    </details>

    <div v-if="open && canReview && !informational" class="report__decide">
      <textarea
        v-model="note"
        class="textarea"
        rows="2"
        :placeholder="
          report.kind === 'plan'
            ? '退回修改时请写清楚要改什么'
            : report.kind === 'blocker'
              ? '决定说明（如何解决阻塞）'
              : '决定说明（将用于后续执行，可留空）'
        "
        :disabled="busy"
      ></textarea>
      <div class="report__actions">
        <button type="button" class="btn btn--primary btn--sm" :disabled="busy || !!scopeWarning" @click="decide('approve')">
          {{ report.kind === "plan" ? "批准方案" : report.kind === "blocker" ? "解除阻塞" : "批准" }}
        </button>
        <button
          v-if="report.kind === 'plan'"
          type="button"
          class="btn btn--sm"
          :disabled="busy"
          @click="decide('request_changes')"
        >
          退回修改
        </button>
        <button type="button" class="btn btn--sm btn--danger" :disabled="busy" @click="decide('reject')">
          {{ report.kind === "plan" ? "驳回" : "拒绝" }}
        </button>
      </div>
    </div>
    <p v-else-if="informational && open" class="report__hint muted">进展报告，仅记录，无需决定。</p>
    <p v-else-if="open" class="report__hint muted">
      只有管理员或负责人可以决定；你可以先查看{{ report.kind === "plan" ? "方案" : "内容" }}。
    </p>
    <p v-else class="report__resolved muted">
      {{ reportStatusLabel(report.status) }}
      <template v-if="report.decided_by"> · {{ actorLabel(report.decided_by) }}</template>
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
  padding: 13px 15px;
  border: 1px solid var(--line);
  border-radius: 13px;
  background: var(--bg-hover);
}

.report--open {
  border-color: color-mix(in srgb, var(--accent) 26%, var(--line));
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.callout {
  overflow-wrap: anywhere;
}

.report__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
}

.report__work {
  color: var(--accent);
  font-size: 11.5px;
  font-weight: 650;
}

.report__flag {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--accent-2-soft);
  color: var(--accent-2);
  font-size: 11px;
  font-weight: 650;
}

.report__time {
  margin-left: auto;
  color: var(--faint);
  font-size: 11px;
}

.report__summary {
  margin: 0;
  color: var(--text);
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.report__proposal summary {
  color: var(--accent);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.report__proposal dl {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 7px 14px;
  margin: 8px 0 0;
  padding: 11px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--bg-sunken);
  font-size: 12px;
  line-height: 1.65;
}

.report__proposal dt {
  color: var(--muted);
  white-space: nowrap;
  font-weight: 600;
}

.report__proposal dd {
  margin: 0;
  color: var(--text-soft);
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
  padding-top: 4px;
}

.report__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
}

.report__hint,
.report__resolved {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.55;
}
</style>
