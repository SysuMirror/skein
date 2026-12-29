<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { errorText } from "../api";
import { fetchAgentWork, type AgentThreadDetail, type AgentTodoList, type AgentWorkDetail, type ThreadWork } from "../coreApi";
import { runIcon, sessionStatusLabel, workStatusLabel, workTone } from "../labels";
import { formatShort } from "../time";
import ErrorBar from "./ErrorBar.vue";
import Icon from "./Icon.vue";
import WorkTrace from "./WorkTrace.vue";

const props = defineProps<{ thread: AgentThreadDetail | null; todos: AgentTodoList | null }>();
const emit = defineEmits<{ project: [code: string]; close: [] }>();
let touchStart = 0;
function endDrag(event: TouchEvent) {
  if (event.changedTouches[0].clientY - touchStart > 70) emit("close");
}

const inbox = ref(false);
const focus = ref("");
const runId = ref("");
const detail = ref<AgentWorkDetail | null>(null);
const error = ref("");
const selected = computed(() => props.thread?.works?.find(w => w.code === focus.value));
const groups = computed(() => {
  const projects = new Map<string, { title: string; code: string; tasks: ThreadWork[] }>();
  for (const project of props.thread?.sessions ?? []) {
    projects.set(project.id, { title: project.title, code: project.code, tasks: [] });
  }
  for (const work of props.thread?.works ?? []) {
    if (!projects.has(work.session_id)) {
      projects.set(work.session_id, { title: work.project_title, code: work.project_code, tasks: [] });
    }
    projects.get(work.session_id)!.tasks.push(work);
  }
  return [...projects.values()];
});
function show(code: string, run = "") {
  detail.value = null;
  error.value = "";
  inbox.value = false;
  runId.value = run;
  focus.value = code;
  if (selected.value && !loading) void refresh();
}
function showInbox() {
  show("");
  inbox.value = true;
}
defineExpose({ show, showInbox });

let loading = false;
async function refresh() {
  const task = selected.value;
  if (!task || loading) return;
  loading = true;
  try {
    const result = await fetchAgentWork(task.code);
    if (task.id === selected.value?.id) {
      detail.value = result;
      error.value = "";
    }
  } catch (e) {
    if (task.id === selected.value?.id) error.value = errorText(e);
  } finally {
    loading = false;
    if (selected.value && selected.value.id !== task.id) void refresh();
  }
}
watch(() => props.thread, () => {
  if (!selected.value) focus.value = "";
  else void refresh();
});
</script>

<template>
  <aside aria-label="后台追踪">
    <header @touchstart.passive="touchStart = $event.touches[0].clientY" @touchend.passive="endDrag">
      <button v-if="selected" class="back" @click="show('')"><Icon name="right" :size="15" />后台追踪</button>
      <template v-else>
        <button class="tab" :aria-pressed="!inbox" @click="inbox = false"><Icon name="trace" weight="bold" :size="16" />后台追踪</button>
        <button class="tab" :aria-pressed="inbox" @click="inbox = true">
          <Icon name="inbox" weight="duotone" :size="17" />全部待办 <b v-if="todos?.counts.total">{{ todos.counts.total }}</b>
        </button>
      </template>
      <button class="icon-btn" title="收起侧栏" @click="$emit('close')"><Icon name="close" :size="16" /></button>
    </header>
    <div v-if="selected" :key="selected.id" class="content">
      <small>{{ selected.project_title }}</small>
      <h3>{{ selected.title }}</h3>
      <router-link :to="'/works/'+encodeURIComponent(selected.code)" class="open">
        查看任务与审批 <Icon name="right" :size="14" />
      </router-link>
      <ErrorBar v-if="error" :message="error" @retry="refresh" />
      <WorkTrace v-if="detail" :detail="detail" :initial-run="runId" />
      <p v-else-if="!error" role="status">正在读取执行记录…</p>
    </div>
    <div v-else-if="inbox" key="inbox" class="content">
      <router-link v-for="item in todos?.todos" :key="item.kind+item.id" class="todo"
        :to="item.kind === 'question' ? { path: '/chat/'+encodeURIComponent(item.thread_id || ''), query: { question: item.id } } : item.work_code ? '/works/'+encodeURIComponent(item.work_code) : '/activity'">
        <small>{{ item.kind === 'question' ? '待回答' : item.kind === 'submission' ? '待验收' : item.kind === 'report' ? '待确认' : '异常' }}{{ item.pending_followups ? ' · 有补充待处理' : item.blocked ? ' · 检查未通过' : '' }}</small>
        {{ item.title }}
      </router-link>
      <p v-if="!todos?.todos.length" class="empty">{{ todos ? "暂无待办" : "待办暂不可用" }}</p>
    </div>
    <div v-else key="tree" class="content">
      <div v-if="!groups.length" class="empty">
        <Icon name="trace" :size="28" />
        <strong>暂无关联任务</strong>
        <span>分配任务后，可在这里查看任务组和每次执行的进展。</span>
      </div>
      <section v-for="project in groups" :key="project.code">
        <button class="project" title="查看任务组详情" @click="$emit('project', project.code)">
          <Icon name="folder" weight="duotone" :size="21" />{{ project.title }}<Icon name="right" :size="14" />
        </button>
        <p v-if="!project.tasks.length">当前对话还没有相关任务</p>
        <div v-for="task in project.tasks" :key="task.id" class="branch">
          <button class="task" @click="show(task.code)">
            <span>{{ task.title }}<em class="task-meta">{{ task.code }}<template v-if="task.repository"> · {{ task.repository }}</template></em></span>
            <small :class="workTone(task.status)">{{ workStatusLabel(task.status) }}</small>
          </button>
          <button v-for="(run,index) in task.runs" :key="run.id" class="run" @click="show(task.code,run.id)">
            <Icon :name="runIcon(run.status)" :class="run.status" weight="duotone" :size="17" />执行 {{ index+1 }}
            <span :class="run.status">{{ sessionStatusLabel(run.status) }}</span>
            <time>{{ formatShort(run.updated_at) }}</time>
          </button>
        </div>
      </section>
    </div>
  </aside>
</template>

<style scoped>
aside { min-height: 0; display: flex; flex-direction: column; border-left: 1px solid var(--line); background: var(--bg-elevated); }
header { height: 64px; border-bottom: 1px solid var(--line); padding: 0 12px 0 20px; display: flex; align-items: center; gap: 16px; flex: none; }
header .icon-btn { margin-left: auto; }
button:not(.icon-btn), .open { display: flex; align-items: center; gap: 7px; background: none; border: 0; padding: 0; color: inherit; font: inherit; text-align: left; cursor: pointer; }
button.tab { color: var(--muted); height: 100%; font-weight: 550; }
button.tab[aria-pressed=true] { color: var(--text); box-shadow: inset 0 -2px var(--accent); }
b { padding: 0 6px; font-size: 12px; background: var(--warn-soft); color: var(--warn); border-radius: 5px; }
.back svg { transform: rotate(180deg); }
.task-meta { display: block; font-style: normal; font-size: 11.5px; color: var(--muted); font-weight: 400; margin-top: 2px; }
.content { overflow: auto; padding: 20px; overflow-wrap: anywhere; }
h3 { margin: 3px 0 6px; font-size: 16px; }
.open { color: var(--accent); font-size: 13px; margin-bottom: 20px; }
section { margin-bottom: 24px; }
button.project { font-size: 15px; font-weight: 650; margin-bottom: 10px; width: 100%; }
.project svg:first-child { color: var(--warn); }
.project svg:last-child { margin-left: auto; color: var(--muted); }
.branch { position: relative; padding: 3px 0 12px 17px; margin-left: 8px; }
.branch::before { content: ""; position: absolute; top: -8px; left: 0; bottom: 0; border-left: 1px solid var(--line-strong); }
.branch:last-child::before { bottom: auto; height: 27px; }
.branch::after { content: ""; position: absolute; left: 0; top: 19px; width: 12px; border-top: 1px solid var(--line-strong); }
button.task, button.run { justify-content: space-between; padding: 6px; border-radius: 5px; width: 100%; font-size: 13px; }
button.task { font-size: 14px; align-items: baseline; font-weight: 550; }
button.run { color: var(--text-soft); font-size: 13px; justify-content: flex-start; flex-wrap: wrap; }
time { color: var(--muted); font-size: 12px; margin-left: auto; font-variant-numeric: tabular-nums; }
button.task:hover, button.run:hover, .todo:hover { background: var(--bg-hover); }
button.project:hover, button.back:hover { color: var(--accent); }
.active, .info { color: var(--progress); }
.released, .ok { color: var(--ok); }
small { color: var(--muted); font-size: 12px; white-space: nowrap; }
.warn, .waiting, .todo small { color: var(--warn); }
.failed { color: var(--bad); font-weight: 650; }
.todo { color: inherit; display: block; padding: 12px 4px; border-bottom: 1px solid var(--line); }
.todo small { display: block; }
.empty, section p, .content > p { font-size: 13px; color: var(--muted); }
.empty { display: grid; gap: 9px; justify-items: center; text-align: center; margin: 52px auto; max-width: 190px; }
.empty strong { color: var(--text-soft); font-size: 14px; }
@media (max-width: 800px) {
  header { position: relative; height: 63px; padding-top: 11px; touch-action: pan-x; }
  header::before {
    content: ""; position: absolute; top: 8px; left: calc(50% - 17px);
    background: var(--line-strong); width: 34px; height: 4px; border-radius: 3px;
  }
  header .icon-btn { width: 42px; height: 42px; }
  .content { padding: 14px 18px; overscroll-behavior: contain; }
  button.project { min-height: 36px; margin-bottom: 2px; }
  button.task, button.run { min-height: 40px; }
  .branch::after { top: 21px; }
  .branch:last-child::before { height: 29px; }
}
</style>
