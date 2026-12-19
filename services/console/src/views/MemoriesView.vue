<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useDialog, useMessage } from "naive-ui";
import {
  fetchAgentMemories,
  forgetAgentMemory,
  rememberAgentMemory,
  type AgentMemory,
} from "../coreApi";
import EmptyState from "../components/EmptyState.vue";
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
  } catch (err) {
    if (!alive) return;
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
  <section class="page memories-page">
    <header class="page-head">
      <div>
        <h1>记忆</h1>
        <p class="page-sub">
          超级代理 Router 的长期记忆（全局 / 按线程 / 按工作项）。它会在对话里自行记住与回忆；
          你也可以在这里查看、补充或删除。
        </p>
      </div>
    </header>

    <form v-if="canManage" class="card add" @submit.prevent="remember">
      <label class="field">
        新记忆
        <textarea
          v-model="content"
          class="textarea"
          rows="2"
          placeholder="例如：客户要求接口默认使用 v2；合并前必须跑后端全量测试"
        ></textarea>
      </label>
      <div class="add__row">
        <label class="field add__scope">
          范围
          <select v-model="newScope" class="select">
            <option value="global">全局</option>
            <option value="thread">按线程</option>
            <option value="work">按工作项</option>
          </select>
        </label>
        <label v-if="newScope !== 'global'" class="field add__id">
          {{ newScope === "thread" ? "线程 id" : "工作项编号" }}
          <input v-model="newScopeId" class="input" type="text" placeholder="例如 W-ABC123" />
        </label>
        <label class="field add__tags">
          标签（逗号分隔，可空）
          <input v-model="newTags" class="input" type="text" placeholder="preference, testing" />
        </label>
        <button type="submit" class="btn btn--primary" :disabled="saving || !content.trim()">
          {{ saving ? "保存中" : "记住" }}
        </button>
      </div>
    </form>

    <div class="toolbar">
      <form class="search" @submit.prevent="load">
        <input v-model="query" class="input" type="text" placeholder="按关键词回忆…" />
        <button type="submit" class="btn" :disabled="loading">搜索</button>
      </form>
      <div class="seg" role="group" aria-label="范围筛选">
        <button
          v-for="item in SCOPES"
          :key="item.value || 'all'"
          type="button"
          class="seg__item"
          :class="{ on: scope === item.value }"
          :aria-pressed="scope === item.value"
          @click="pickScope(item.value)"
        >
          {{ item.label }}
        </button>
      </div>
    </div>

    <ErrorBar v-if="error" :message="error" @retry="load" />

    <div v-if="loading" class="callout" aria-busy="true">正在读取记忆…</div>
    <div v-else-if="!memories.length" class="card">
      <EmptyState
        :title="query.trim() || scope ? '没有匹配的记忆' : '还没有记忆'"
        :description="
          query.trim() || scope
            ? '换一个关键词或范围。'
            : '超级代理在对话里记住的事，以及你在上面补充的内容，都会出现在这里。'
        "
      />
    </div>
    <ul v-else class="list">
      <li v-for="memory in memories" :key="memory.id" class="card memory">
        <div class="memory__head">
          <span class="chip chip--accent">{{ SCOPE_LABEL[memory.scope] ?? memory.scope }}</span>
          <span v-if="memory.scope_id" class="mono muted">{{ memory.scope_id }}</span>
          <span class="memory__time mono">{{ formatShort(memory.updated_at) }}</span>
          <button
            v-if="canManage"
            type="button"
            class="btn--link is-danger"
            :disabled="deleting === memory.id"
            @click="forget(memory)"
          >
            忘记
          </button>
        </div>
        <p class="memory__content">{{ memory.content }}</p>
        <div v-if="memory.tags.length" class="memory__tags">
          <span v-for="tag in memory.tags" :key="tag" class="chip">{{ tag }}</span>
        </div>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.memories-page {
  max-width: 920px;
}

.add {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
}

.add__row {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
}

.add__scope {
  flex: 0 0 110px;
}

.add__id {
  flex: 0 0 180px;
}

.add__tags {
  flex: 1 1 200px;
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
  max-width: 440px;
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
  padding: 13px 15px;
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
  color: var(--faint);
  font-size: 11.5px;
}

.memory__content {
  margin: 0;
  color: var(--text);
  font-size: 13.5px;
  line-height: 1.68;
  white-space: pre-wrap;
  word-break: break-word;
}

.memory__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
</style>
