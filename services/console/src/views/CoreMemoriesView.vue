<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useDialog, useMessage } from "naive-ui";
import { ApiError } from "../api";
import {
  fetchAgentMemories,
  forgetAgentMemory,
  rememberAgentMemory,
  type AgentMemory,
} from "../coreApi";
import ErrorBar from "../components/ErrorBar.vue";
import { useConsoleStore } from "../store";
import { formatShort } from "../time";

const SCOPES = [
  { value: "", label: "全部" },
  { value: "global", label: "全局" },
  { value: "thread", label: "按线程" },
  { value: "work", label: "按工作项" },
];

const SCOPE_LABEL: Record<string, string> = {
  global: "全局",
  thread: "线程",
  work: "工作项",
};

const dialog = useDialog();
const message = useMessage();
const store = useConsoleStore();
const canManage = computed(() => store.can("memory.manage"));

const memories = ref<AgentMemory[]>([]);
const query = ref("");
const scope = ref("");
const loading = ref(true);
const error = ref<string | null>(null);
const unavailable = ref(false);
const deleting = ref("");

const content = ref("");
const newScope = ref<"global" | "thread" | "work">("global");
const newScopeId = ref("");
const newTags = ref("");
const saving = ref(false);

let alive = true;

function errorText(err: unknown): string {
  if (err instanceof Error && err.message) return err.message;
  return "请求失败";
}

function isGone(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404;
}

async function load() {
  loading.value = true;
  error.value = null;
  try {
    const result = await fetchAgentMemories({
      query: query.value.trim() || undefined,
      scope: scope.value || undefined,
      limit: 100,
    });
    if (!alive) return;
    memories.value = result.memories;
    unavailable.value = false;
  } catch (err) {
    if (!alive) return;
    if (isGone(err)) {
      unavailable.value = true;
      memories.value = [];
      return;
    }
    error.value = errorText(err);
    memories.value = [];
  } finally {
    if (alive) loading.value = false;
  }
}

function pickScope(value: string) {
  if (scope.value === value) return;
  scope.value = value;
  void load();
}

async function remember() {
  const text = content.value.trim();
  if (!text || saving.value) return;
  if (newScope.value !== "global" && !newScopeId.value.trim()) {
    message.warning("非全局记忆需要填写范围的 id（线程 id 或工作项编号）");
    return;
  }
  saving.value = true;
  try {
    await rememberAgentMemory({
      content: text,
      scope: newScope.value,
      scope_id: newScope.value === "global" ? "" : newScopeId.value.trim(),
      tags: newTags.value
        .split(/[,，]/)
        .map((tag) => tag.trim())
        .filter(Boolean),
    });
    content.value = "";
    newTags.value = "";
    if (newScope.value === "global") newScopeId.value = "";
    message.success("已记住");
    await load();
  } catch (err) {
    message.error(errorText(err));
  } finally {
    saving.value = false;
  }
}

function forget(memory: AgentMemory) {
  if (deleting.value) return;
  dialog.warning({
    title: "忘记这条记忆？",
    content: memory.content.slice(0, 120),
    positiveText: "忘记",
    negativeText: "取消",
    showIcon: false,
    positiveButtonProps: { type: "error" },
    onPositiveClick: async () => {
      deleting.value = memory.id;
      try {
        await forgetAgentMemory(memory.id);
        message.success("已忘记");
        await load();
      } catch (err) {
        message.error(errorText(err));
      } finally {
        deleting.value = "";
      }
    },
  });
}

onMounted(() => {
  void load();
});
</script>

<template>
  <section v-if="unavailable" class="core-memories">
    <div class="notice">
      <h3>超级代理核心未启用</h3>
      <p>
        当前控制面没有挂载 <span class="mono">/internal/agent</span>。设置
        <span class="mono">SKEIN_AGENT=1</span> 后，这里会出现超级代理的长期记忆。
      </p>
    </div>
  </section>

  <section v-else class="core-memories">
    <header class="head">
      <div>
        <h2>记忆</h2>
        <p class="muted">
          超级代理 Router 的长期记忆（全局 / 按线程 / 按工作项）。它会在对话里自行
          remember / recall；你也可以在这里查看、补充或删除。
        </p>
      </div>
    </header>

    <form v-if="canManage" class="add" @submit.prevent="remember">
      <label class="field">
        新记忆
        <textarea
          v-model="content"
          rows="2"
          placeholder="例如：客户要求接口默认使用 v2；合并前必须跑后端全量测试"
        ></textarea>
      </label>
      <div class="add__row">
        <label class="field field--scope">
          范围
          <select v-model="newScope">
            <option value="global">全局</option>
            <option value="thread">按线程</option>
            <option value="work">按工作项</option>
          </select>
        </label>
        <label v-if="newScope !== 'global'" class="field">
          {{ newScope === "thread" ? "线程 id" : "工作项编号" }}
          <input v-model="newScopeId" type="text" placeholder="例如 W-ABC123" />
        </label>
        <label class="field field--tags">
          标签（逗号分隔，可空）
          <input v-model="newTags" type="text" placeholder="preference, testing" />
        </label>
        <button type="submit" class="primary" :disabled="saving || !content.trim()">
          {{ saving ? "保存中" : "记住" }}
        </button>
      </div>
    </form>

    <div class="toolbar">
      <form class="search" @submit.prevent="load">
        <input v-model="query" type="text" placeholder="按关键词回忆…" />
        <button type="submit" class="ghost" :disabled="loading">搜索</button>
      </form>
      <div class="filters" role="group" aria-label="范围筛选">
        <button
          v-for="item in SCOPES"
          :key="item.value || 'all'"
          type="button"
          class="filter"
          :class="{ on: scope === item.value }"
          :aria-pressed="scope === item.value"
          @click="pickScope(item.value)"
        >
          {{ item.label }}
        </button>
      </div>
    </div>

    <error-bar v-if="error" :message="error" @retry="load" />

    <div v-if="loading" class="hint" aria-busy="true">正在读取记忆…</div>
    <div v-else-if="!memories.length" class="hint">
      {{ query.trim() || scope ? "没有匹配的记忆。" : "还没有记忆。超级代理在对话里记住的事，以及你在上面补充的内容，都会出现在这里。" }}
    </div>
    <ul v-else class="list">
      <li v-for="memory in memories" :key="memory.id" class="memory">
        <div class="memory__head">
          <span class="chip">{{ SCOPE_LABEL[memory.scope] ?? memory.scope }}</span>
          <span v-if="memory.scope_id" class="mono muted">{{ memory.scope_id }}</span>
          <span class="memory__time mono">{{ formatShort(memory.updated_at) }}</span>
          <button
            v-if="canManage"
            type="button"
            class="link danger"
            :disabled="deleting === memory.id"
            @click="forget(memory)"
          >
            忘记
          </button>
        </div>
        <p class="memory__content">{{ memory.content }}</p>
        <div v-if="memory.tags.length" class="memory__tags">
          <span v-for="tag in memory.tags" :key="tag" class="tag">{{ tag }}</span>
        </div>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.core-memories {
  width: 100%;
  max-width: 960px;
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 14px;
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

.add {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.add__row {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
}

.field {
  display: flex;
  flex: 1 1 180px;
  flex-direction: column;
  gap: 5px;
  color: var(--muted);
  font-size: 12px;
}

.field--scope {
  flex: 0 0 110px;
}

.field--tags {
  flex: 1 1 200px;
}

.field input,
.field textarea,
.field select {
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
.field textarea:focus,
.field select:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

.ghost,
.primary {
  padding: 6px 12px;
  border-radius: 8px;
  font: 500 13px/1.4 var(--sans);
  cursor: pointer;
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

.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.search {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1 1 260px;
  max-width: 420px;
}

.search input {
  flex: 1 1 auto;
  min-width: 0;
  padding: 6px 9px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 13px/1.5 var(--sans);
}

.search input:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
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

.list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.memory {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.memory__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}

.memory__time {
  margin-left: auto;
  color: var(--muted);
  font-size: 11.5px;
}

.memory__content {
  margin: 0;
  color: var(--text);
  font-size: 13.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}

.memory__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.chip,
.tag {
  display: inline-flex;
  align-items: center;
  padding: 1px 7px;
  border-radius: 4px;
  font-size: 11.5px;
  line-height: 1.5;
  white-space: nowrap;
}

.chip {
  background: var(--accent-soft);
  color: var(--accent);
}

.tag {
  background: var(--bg-sunken);
  color: var(--muted);
}

.link {
  border: none;
  background: none;
  color: var(--accent);
  font: 12px/1.4 var(--sans);
  cursor: pointer;
}

.link.danger {
  color: var(--bad);
}

.link:hover:not(:disabled) {
  text-decoration: underline;
}

.link:disabled {
  opacity: 0.45;
  cursor: default;
}
</style>
