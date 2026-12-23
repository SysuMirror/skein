<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useDialog, useMessage } from "naive-ui";
import { errorText } from "../api";
import {
  fetchAgentMemories,
  fetchAgentSessions,
  fetchAgentWorks,
  forgetAgentMemory,
  rememberAgentMemory,
  updateAgentMemory,
  type AgentMemory,
  type AgentProjectSession,
  type AgentWork,
} from "../coreApi";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import { scopeLabel } from "../labels";
import { useConsoleStore } from "../store";
import { formatShort } from "../time";

const SCOPES = [
  { value: "", label: "全部" },
  { value: "global", label: "全局" },
  { value: "session", label: "项目会话" },
  { value: "work", label: "工作项" },
];

const dialog = useDialog();
const message = useMessage();
const store = useConsoleStore();
const canManage = computed(() => store.can("memory.manage"));

const memories = ref<AgentMemory[]>([]);
const sessions = ref<AgentProjectSession[]>([]);
const works = ref<AgentWork[]>([]);
const query = ref("");
const scope = ref("");
const pinnedOnly = ref(false);
const loading = ref(true);
const error = ref<string | null>(null);
const busy = ref("");

const content = ref("");
const newScope = ref<"global" | "session" | "work">("global");
const newScopeId = ref("");
const newTags = ref("");
const newPinned = ref(false);
const saving = ref(false);

const editingId = ref("");
const editContent = ref("");
const editTags = ref("");

let alive = true;

const scopeNames = computed(() => {
  const names = new Map<string, string>();
  for (const item of sessions.value) names.set(`session:${item.id}`, `${item.code} · ${item.title}`);
  for (const item of works.value) names.set(`work:${item.id}`, `${item.code} · ${item.title}`);
  return names;
});

const activeSessions = computed(() => sessions.value.filter((item) => item.status === "active"));

function scopeTarget(memory: AgentMemory): string {
  if (memory.scope === "global") return "";
  return scopeNames.value.get(`${memory.scope}:${memory.scope_id}`) ?? memory.scope_id;
}

async function load() {
  loading.value = true;
  error.value = null;
  try {
    const result = await fetchAgentMemories({
      query: query.value.trim() || undefined,
      scope: scope.value || undefined,
      pinned: pinnedOnly.value ? true : undefined,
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

async function loadTargets() {
  try {
    const [sessionResult, workResult] = await Promise.all([
      fetchAgentSessions({ limit: 100 }),
      fetchAgentWorks({ limit: 200 }),
    ]);
    if (!alive) return;
    sessions.value = sessionResult.sessions;
    works.value = workResult.works;
  } catch {
    // scope pickers degrade to free-text ids if the lists are unavailable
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
    message.warning("请选择项目会话或工作项");
    return;
  }
  saving.value = true;
  try {
    const result = await rememberAgentMemory({
      content: text,
      scope: newScope.value,
      scope_id: newScope.value === "global" ? "" : newScopeId.value.trim(),
      tags: newTags.value
        .split(/[,，]/)
        .map((tag) => tag.trim())
        .filter(Boolean),
      pinned: newPinned.value,
    });
    const duplicate = Boolean((result.memory as AgentMemory & { deduplicated?: boolean }).deduplicated);
    content.value = "";
    newTags.value = "";
    newPinned.value = false;
    if (newScope.value === "global") newScopeId.value = "";
    message.success(duplicate ? "已存在同样的记忆，已合并标签/置顶" : "已记住");
    await load();
  } catch (err) {
    message.error(errorText(err));
  } finally {
    saving.value = false;
  }
}

async function togglePin(memory: AgentMemory) {
  if (busy.value || !canManage.value) return;
  busy.value = `pin:${memory.id}`;
  try {
    await updateAgentMemory(memory.id, { pinned: !memory.pinned });
    await load();
  } catch (err) {
    message.error(errorText(err));
  } finally {
    busy.value = "";
  }
}

function startEdit(memory: AgentMemory) {
  editingId.value = memory.id;
  editContent.value = memory.content;
  editTags.value = memory.tags.join(", ");
}

function cancelEdit() {
  editingId.value = "";
  editContent.value = "";
  editTags.value = "";
}

async function saveEdit(memory: AgentMemory) {
  const text = editContent.value.trim();
  if (!text || busy.value) return;
  busy.value = `edit:${memory.id}`;
  try {
    await updateAgentMemory(memory.id, {
      content: text,
      tags: editTags.value
        .split(/[,，]/)
        .map((tag) => tag.trim())
        .filter(Boolean),
    });
    message.success("已更新记忆");
    cancelEdit();
    await load();
  } catch (err) {
    message.error(errorText(err));
  } finally {
    busy.value = "";
  }
}

function forget(memory: AgentMemory) {
  if (busy.value) return;
  dialog.warning({
    title: "忘记这条记忆？",
    content: memory.content.slice(0, 120),
    positiveText: "忘记",
    negativeText: "取消",
    showIcon: false,
    positiveButtonProps: { type: "error" },
    onPositiveClick: async () => {
      busy.value = `del:${memory.id}`;
      try {
        await forgetAgentMemory(memory.id);
        message.success("已忘记");
        await load();
      } catch (err) {
        message.error(errorText(err));
      } finally {
        busy.value = "";
      }
    },
  });
}

onMounted(() => {
  void loadTargets();
  void load();
});
</script>

<template>
  <section class="page memories-page">
    <header class="page-head">
      <div>
        <h1>记忆</h1>
        <p class="page-sub">
          超级代理的长期记忆，按可见域分为全局、项目会话与工作项。置顶的记忆会优先进入 Router 上下文；
          它也会在对话里自行记住与回忆，你可以在这里查看、补充或纠正。
        </p>
      </div>
      <div class="page-head__side">
        <button type="button" class="btn" :disabled="loading" @click="load">刷新</button>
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
          可见域
          <select v-model="newScope" class="select">
            <option value="global">全局（所有对话可见）</option>
            <option value="session">项目会话</option>
            <option value="work">工作项</option>
          </select>
        </label>
        <label v-if="newScope === 'session'" class="field add__id">
          项目会话
          <select v-model="newScopeId" class="select">
            <option value="">选择一个项目会话…</option>
            <option v-for="item in activeSessions" :key="item.code" :value="item.code">
              {{ item.code }} · {{ item.title }}
            </option>
          </select>
        </label>
        <label v-else-if="newScope === 'work'" class="field add__id">
          工作项
          <select v-model="newScopeId" class="select">
            <option value="">选择工作项…</option>
            <option v-for="item in works" :key="item.code" :value="item.code">
              {{ item.code }} · {{ item.title }}
            </option>
          </select>
        </label>
        <label class="field add__tags">
          标签（逗号分隔，可空）
          <input v-model="newTags" class="input" type="text" placeholder="preference, testing" />
        </label>
        <label class="add__pin">
          <input v-model="newPinned" type="checkbox" />
          <span>置顶</span>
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
      <div class="seg" role="group" aria-label="可见域筛选">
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
      <label class="pinned-only">
        <input v-model="pinnedOnly" type="checkbox" @change="load" />
        <span>只看置顶</span>
      </label>
    </div>

    <ErrorBar v-if="error" :message="error" @retry="load" />

    <div v-if="loading" class="callout" aria-busy="true">正在读取记忆…</div>
    <div v-else-if="!memories.length" class="card">
      <EmptyState
        :title="query.trim() || scope || pinnedOnly ? '没有匹配的记忆' : '还没有记忆'"
        :description="
          query.trim() || scope || pinnedOnly
            ? '换一个关键词、可见域或取消只看置顶。'
            : '超级代理在对话里记住的事，以及你在上面补充的内容，都会出现在这里。'
        "
      />
    </div>
    <ul v-else class="list">
      <li v-for="memory in memories" :key="memory.id" class="card memory" :class="{ 'memory--pinned': memory.pinned }">
        <div class="memory__head">
          <span v-if="memory.pinned" class="chip chip--accent">置顶</span>
          <span class="chip" :class="memory.scope === 'global' ? '' : 'chip--accent'">{{ scopeLabel(memory.scope) }}</span>
          <span v-if="memory.scope !== 'global'" class="mono muted">{{ scopeTarget(memory) }}</span>
          <span v-if="memory.source" class="chip">{{ memory.source }}</span>
          <span class="memory__time mono">{{ formatShort(memory.updated_at) }}</span>
          <template v-if="canManage">
            <button
              type="button"
              class="btn--link"
              :disabled="busy === `pin:${memory.id}`"
              @click="togglePin(memory)"
            >
              {{ memory.pinned ? "取消置顶" : "置顶" }}
            </button>
            <button type="button" class="btn--link" @click="startEdit(memory)">编辑</button>
            <button
              type="button"
              class="btn--link is-danger"
              :disabled="busy === `del:${memory.id}`"
              @click="forget(memory)"
            >
              忘记
            </button>
          </template>
        </div>
        <template v-if="editingId === memory.id">
          <textarea v-model="editContent" class="textarea" rows="2"></textarea>
          <input v-model="editTags" class="input" type="text" placeholder="标签（逗号分隔）" />
          <div class="memory__edit-actions">
            <button type="button" class="btn btn--sm" @click="cancelEdit">取消</button>
            <button
              type="button"
              class="btn btn--sm btn--primary"
              :disabled="busy === `edit:${memory.id}` || !editContent.trim()"
              @click="saveEdit(memory)"
            >
              保存
            </button>
          </div>
        </template>
        <template v-else>
          <p class="memory__content">{{ memory.content }}</p>
          <div v-if="memory.tags.length" class="memory__tags">
            <span v-for="tag in memory.tags" :key="tag" class="chip">{{ tag }}</span>
          </div>
        </template>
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
  flex: 0 0 160px;
}

.add__id {
  flex: 0 1 220px;
}

.add__tags {
  flex: 1 1 180px;
}

.add__pin {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding-bottom: 8px;
  color: var(--muted);
  font-size: 12.5px;
  cursor: pointer;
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

.pinned-only {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--muted);
  font-size: 12.5px;
  cursor: pointer;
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

.memory--pinned {
  border-color: color-mix(in srgb, var(--accent) 45%, var(--line));
}

.memory__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}

.memory__head .btn--link {
  margin-left: 4px;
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

.memory__edit-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
