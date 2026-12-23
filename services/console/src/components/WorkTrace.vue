<script setup lang="ts">
import { computed, ref } from "vue";
import type { AgentWorkDetail } from "../coreApi";
import { runIcon, sessionStatusLabel } from "../labels";
import { formatShort } from "../time";
import { buildTrace } from "../trace";
import Icon from "./Icon.vue";

const props = defineProps<{ detail: AgentWorkDetail; initialRun?: string }>();
const chosen = ref(props.initialRun || "");
const trace = computed(() => buildTrace(props.detail));
const current = computed(() => trace.value.runs.find(run => run.id === chosen.value));
const visible = computed(() => trace.value.steps.filter(step => !current.value || current.value.id === step.run));
</script>

<template>
  <section class="trace" aria-label="执行记录">
    <p v-if="detail.reports.length >= 50 || (detail.submissions?.length ?? 0) >= 50 ||
      (detail.events?.length ?? 0) >= 200 || detail.decisions.length >= 100" class="muted">
      已达到单次查询上限，部分记录可能未显示。
    </p>
    <div class="switches">
      <button :aria-pressed="!current" @click="chosen = ''">全部记录</button>
      <button v-for="(run,i) in trace.runs" :key="run.id" :aria-pressed="chosen === run.id" @click="chosen = run.id">
        <Icon :name="runIcon(run.status)" :class="run.status" weight="duotone" :size="17" />执行 {{ i+1 }} · {{ sessionStatusLabel(run.status) }}
      </button>
    </div>
    <template v-if="current">
      <p v-if="current.summary">{{ current.summary }}</p>
      <details :key="current.id">
        <summary>会话信息 · {{ formatShort(current.updated_at) }} 更新</summary>
        <pre>编号 {{ current.id }}
分支 {{ current.branch || "暂无" }}
提交 {{ current.head_sha || "暂无" }}</pre>
      </details>
    </template>
    <ol>
      <li v-for="step in visible" :key="step.key" :class="step.tone">
        <div class="step">
          <strong>{{ step.title }}</strong>
          <small v-if="!current && step.run">执行 {{ trace.runs.findIndex(r => r.id === step.run)+1 }}</small>
          <time>{{ formatShort(step.at, "时间未知", { blankZero: true }) }}</time>
        </div>
        <p v-if="step.body">{{ step.body }}</p>
        <details>
          <summary>技术详情</summary>
          <pre>{{ JSON.stringify(step.raw, null, 2) }}</pre>
        </details>
      </li>
    </ol>
    <p v-if="!visible.length" class="muted">尚无执行记录</p>
  </section>
</template>

<style scoped>
.trace { font-size: 13px; min-width: 0; overflow-wrap: anywhere; }
.switches, .step { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.switches { margin-bottom: 14px; }
button {
  display: inline-flex; align-items: center; gap: 6px; padding: 6px 9px;
  border: 1px solid var(--line); border-radius: 6px; background: transparent;
  color: var(--text-soft); font-size: 12px; cursor: pointer;
}
button[aria-pressed=true], button:hover { color: var(--text); background: var(--bg-sunken); border-color: transparent; }
.failed { color: var(--bad); }
.active { color: var(--progress); }
.waiting { color: var(--warn); }
.released { color: var(--ok); }
ol { margin: 20px 0 0; list-style: none; padding: 0 0 0 6px; }
li { position: relative; padding: 0 0 20px 18px; --dot: var(--muted); }
li:not(:last-child)::before { content: ""; position: absolute; left: 0; top: 12px; bottom: -9px; border-left: 1px solid var(--line-strong); }
li::after {
  content: ""; position: absolute; left: -4px; top: 7px; width: 9px; height: 9px; background: var(--dot);
  border-radius: 50%; outline: 3px solid var(--bg-elevated);
}
.info { --dot: var(--accent); }
.warn { --dot: var(--warn); }
.ok { --dot: var(--ok); }
.bad { --dot: var(--bad); }
.bad strong, .warn strong { color: var(--dot); }
time, small, summary { font-size: 12px; color: var(--muted); }
time { margin-left: auto; font-variant-numeric: tabular-nums; }
p { margin: 5px 0; white-space: pre-wrap; line-height: 1.75; color: var(--text-soft); }
summary { cursor: pointer; margin-top: 4px; }
pre { padding: 10px; background: var(--bg-hover); white-space: pre-wrap; font: 12px/1.6 var(--mono); max-height: 280px; overflow: auto; }
</style>
