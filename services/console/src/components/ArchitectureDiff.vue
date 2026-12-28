<script setup lang="ts">
import { computed, ref, watch } from "vue";
import type { ArchitectureAnnotationChange, ArchitectureDiagramDiff } from "../coreApi";
import MermaidDiagram from "./MermaidDiagram.vue";

const props = defineProps<{
  diagrams: ArchitectureDiagramDiff[];
  emptyText?: string;
  selected?: string;
}>();

const kindLabel: Record<string, string> = {
  OVERVIEW: "全景边界",
  DOMAIN: "领域概念",
  FLOW: "业务流",
  SEQUENCE: "协议时序",
  STATE: "状态机",
  CLASS: "组件契约",
  DATA: "数据契约",
  OTHER: "其他",
};
const layerLabel: Record<string, string> = { architecture: "架构层", impl: "实现层" };
const statusLabel: Record<string, string> = { added: "新增", modified: "修改", deleted: "删除", unchanged: "未变" };
const annotationLabel: Record<string, string> = {
  proposal: "设计说明",
  impl: "待落码",
  question: "待拍板",
  design: "设计缺陷",
  commonality: "共性未抽象",
  accidental: "偶发/搬家",
  drift: "偏差/卡点",
};

const selectedPath = ref("");
const view = ref<"diff" | "graph">("diff");
watch(
  () => props.diagrams.map((item) => item.path),
  (paths) => {
    if (!paths.includes(selectedPath.value)) selectedPath.value = paths[0] ?? "";
  },
  { immediate: true },
);
watch(
  () => props.selected,
  (value) => {
    if (value && props.diagrams.some((item) => item.path === value)) selectedPath.value = value;
  },
  { immediate: true },
);
const current = computed(() => props.diagrams.find((item) => item.path === selectedPath.value));

function annotationGroups(item: ArchitectureDiagramDiff) {
  const changes = item.annotation_changes;
  const groups: { key: string; label: string; tone: string; items: ArchitectureAnnotationChange[] }[] = [
    { key: "added", label: "新开批注", tone: "add", items: changes?.added ?? [] },
    { key: "resolved", label: "已解决", tone: "ok", items: changes?.resolved ?? [] },
    { key: "removed", label: "已清理", tone: "del", items: changes?.removed ?? [] },
  ];
  return groups.filter((group) => group.items.length > 0);
}
</script>

<template>
  <div v-if="!diagrams.length" class="arch-empty">{{ emptyText || "没有架构图改动" }}</div>
  <div v-else class="arch">
    <nav class="arch__list" aria-label="改动图谱">
      <button
        v-for="item in diagrams"
        :key="item.path"
        type="button"
        class="arch__item"
        :class="{ on: item.path === selectedPath }"
        @click="selectedPath = item.path"
      >
        <span class="badge" :class="`badge--${item.file_status}`">{{ statusLabel[item.file_status] || item.file_status }}</span>
        <span class="arch__name">
          {{ item.path }}
          <small>{{ layerLabel[item.layer] || item.layer }} · {{ kindLabel[item.kind] || item.kind }}</small>
        </span>
        <span class="arch__stat">
          <span class="add">+{{ item.added_lines }}</span>
          <span class="del">-{{ item.removed_lines }}</span>
        </span>
      </button>
    </nav>

    <section v-if="current" class="arch__detail">
      <header class="arch__head">
        <div>
          <strong class="mono">.arch/{{ current.path }}</strong>
          <small>
            {{ layerLabel[current.layer] || current.layer }} · {{ kindLabel[current.kind] || current.kind }}
            <template v-if="current.base_ref"> · 对比 {{ current.base_ref }}</template>
          </small>
        </div>
        <div class="arch__head-right">
          <span class="badge" :class="`badge--${current.file_status}`">{{ statusLabel[current.file_status] || current.file_status }}</span>
          <div class="view-toggle" role="tablist" aria-label="架构改动视图">
            <button type="button" role="tab" :aria-selected="view === 'graph'" :class="{ on: view === 'graph' }" @click="view = 'graph'">图谱</button>
            <button type="button" role="tab" :aria-selected="view === 'diff'" :class="{ on: view === 'diff' }" @click="view = 'diff'">对比</button>
          </div>
        </div>
      </header>

      <div v-if="current.nodes.length || current.removed_nodes.length" class="arch__block">
        <h5>节点变化</h5>
        <div class="node-chips">
          <span v-for="node in current.removed_nodes" :key="`rm-${node.id}`" class="node-chip node-chip--del">
            − {{ node.label }} <code>{{ node.id }}</code>
          </span>
          <span
            v-for="node in current.nodes"
            :key="`${node.status}-${node.id}`"
            class="node-chip"
            :class="node.status === 'added' ? 'node-chip--add' : 'node-chip--mod'"
          >
            {{ node.status === "added" ? "+" : "~" }}
            <template v-if="node.status === 'added'">{{ node.after_label || node.id }}</template>
            <template v-else>{{ node.before_label || node.id }} → {{ node.after_label || node.id }}</template>
            <code>{{ node.id }}</code>
          </span>
        </div>
      </div>

      <div v-if="annotationGroups(current).length" class="arch__block">
        <h5>批注变化</h5>
        <ul class="ann-changes">
          <template v-for="group in annotationGroups(current)" :key="group.key">
            <li v-for="item in group.items" :key="`${group.key}-${item.id}`" :class="`tone--${group.tone}`">
              <span class="ann-tag">{{ group.label }}</span>
              <span class="ann-kind">{{ annotationLabel[item.kind] || item.kind }}</span>
              <code>{{ item.targets.join(" · ") }}</code>
              <span class="ann-msg">{{ item.message }}</span>
              <small>{{ item.author }}</small>
            </li>
          </template>
        </ul>
      </div>

      <div v-if="view === 'graph'" class="arch__block">
        <h5>改动后图谱</h5>
        <div v-if="current.after" class="arch__canvas">
          <MermaidDiagram :source="current.after" :label="'.arch/' + current.path" />
        </div>
        <p v-else class="arch__empty">该图谱已删除，没有可预览的改动后版本。</p>
      </div>
      <div v-else-if="current.lines.length" class="arch__block">
        <h5>图谱正文对比</h5>
        <div class="diff" role="table" aria-label="图谱行级对比">
          <div
            v-for="(line, index) in current.lines"
            :key="index"
            class="diff__row"
            :class="`diff__row--${line.type}`"
            role="row"
          >
            <span class="diff__sign">{{ line.type === "add" ? "+" : line.type === "del" ? "−" : " " }}</span>
            <span class="diff__text">{{ line.text }}</span>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.arch-empty {
  padding: 18px;
  border: 1px dashed var(--line-strong);
  border-radius: var(--radius);
  color: var(--muted);
  text-align: center;
  line-height: 1.7;
}
.arch {
  display: grid;
  grid-template-columns: minmax(190px, 240px) minmax(0, 1fr);
  gap: 12px;
  align-items: start;
}
.arch__list {
  display: grid;
  gap: 6px;
}
.arch__item {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  gap: 8px;
  align-items: center;
  padding: 9px 10px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  text-align: left;
  cursor: pointer;
  font: inherit;
}
.arch__item:hover {
  border-color: var(--line-strong);
}
.arch__item.on {
  border-color: var(--accent);
  background: var(--accent-soft);
}
.arch__name {
  min-width: 0;
  overflow-wrap: anywhere;
  font-size: 13px;
  line-height: 1.4;
}
.arch__name small {
  color: var(--muted);
  font-size: 11px;
}
.arch__stat {
  display: grid;
  font-size: 11px;
  font-family: var(--mono);
  text-align: right;
}
.add { color: var(--ok); }
.del { color: var(--bad); }
.badge {
  display: inline-block;
  padding: 2px 6px;
  border-radius: var(--radius-xs);
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
  background: var(--bg-sunken);
  color: var(--text-soft);
}
.badge--added { background: var(--ok-soft); color: var(--ok); }
.badge--modified { background: var(--warn-soft); color: var(--warn); }
.badge--deleted { background: var(--bad-soft); color: var(--bad); }
.arch__detail {
  display: grid;
  gap: 12px;
  padding: 14px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  min-width: 0;
}
.arch__head {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  align-items: flex-start;
}
.arch__head small {
  display: block;
  margin-top: 3px;
  color: var(--muted);
  font-size: 12px;
}
.arch__head-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: flex-end;
}
.view-toggle {
  display: inline-flex;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  padding: 2px;
  gap: 2px;
}
.view-toggle button {
  border: 0;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  padding: 4px 10px;
  border-radius: 6px;
  cursor: pointer;
}
.view-toggle button.on {
  background: var(--accent);
  color: var(--accent-contrast);
}
.arch__canvas {
  background: var(--bg-sunken);
  border-radius: var(--radius-sm);
  padding: 12px;
  overflow: auto;
  min-height: 180px;
}
.arch__empty {
  margin: 0;
  padding: 14px;
  border: 1px dashed var(--line-strong);
  border-radius: var(--radius-sm);
  color: var(--muted);
  font-size: 12.5px;
  text-align: center;
}
.mono { font-family: var(--mono); font-size: 13px; overflow-wrap: anywhere; }
.arch__block h5 {
  margin: 0 0 7px;
  font-size: 12px;
  color: var(--muted);
  font-weight: 600;
  letter-spacing: 0.02em;
}
.node-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.node-chip {
  display: inline-flex;
  gap: 5px;
  align-items: baseline;
  padding: 4px 8px;
  border-radius: var(--radius-xs);
  border: 1px solid var(--line);
  font-size: 12px;
  background: var(--bg-sunken);
  overflow-wrap: anywhere;
}
.node-chip code { font-size: 11px; color: var(--muted); }
.node-chip--add { background: var(--ok-soft); border-color: transparent; }
.node-chip--mod { background: var(--warn-soft); border-color: transparent; }
.node-chip--del { background: var(--bad-soft); border-color: transparent; }
.ann-changes {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 6px;
}
.ann-changes li {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: baseline;
  font-size: 12.5px;
  line-height: 1.6;
  padding: 7px 9px;
  border-radius: var(--radius-sm);
  background: var(--bg-sunken);
}
.ann-tag { font-weight: 600; }
.tone--add .ann-tag { color: var(--ok); }
.tone--ok .ann-tag { color: var(--accent); }
.tone--del .ann-tag { color: var(--muted); }
.ann-kind { color: var(--text-soft); }
.ann-msg { flex: 1 1 200px; }
.ann-changes small { color: var(--muted); }
.diff {
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--bg-sunken);
  overflow-x: auto;
  max-height: 420px;
  overflow-y: auto;
  font-family: var(--mono);
  font-size: 12px;
  line-height: 1.55;
}
.diff__row {
  display: flex;
  gap: 8px;
  padding: 0 10px;
  white-space: pre;
}
.diff__row--add { background: var(--ok-soft); color: var(--text); }
.diff__row--del { background: var(--bad-soft); color: var(--text-soft); }
.diff__sign { width: 10px; flex: none; color: var(--muted); }
.diff__row--add .diff__sign { color: var(--ok); }
.diff__row--del .diff__sign { color: var(--bad); }
@media (max-width: 760px) {
  .arch { grid-template-columns: 1fr; }
  .arch__list { grid-auto-flow: column; grid-auto-columns: minmax(170px, 1fr); overflow-x: auto; }
}
</style>
