<script setup lang="ts">
import { usePhone } from "../phone";
import MobileSheet from "../components/MobileSheet.vue";
import Icon from "../components/Icon.vue";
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
  { value: "session", label: "项目" },
  { value: "work", label: "任务" },
];

const dialog = useDialog();
const message = useMessage();
const phone = usePhone();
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

const adding = ref(false);
const addError = ref("");
const optionsFor = ref<AgentMemory | null>(null);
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
const pinnedCount = computed(() => memories.value.filter((item) => item.pinned).length);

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
  addError.value = "";
  const text = content.value.trim();
  if (!text || saving.value) return;
  if (newScope.value !== "global" && !newScopeId.value.trim()) {
    if (phone.value) addError.value = "请选择项目或任务";
    else message.warning("请选择项目或任务");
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
    adding.value = false;
    content.value = "";
    newTags.value = "";
    newPinned.value = false;
    if (newScope.value === "global") newScopeId.value = "";
    message.success(duplicate ? "已存在同样的记忆，已合并标签/置顶" : "已记住");
    await load();
  } catch (err) {
    if (phone.value && adding.value) addError.value = errorText(err);
    else message.error(errorText(err));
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
        <p class="page-sub">管理调度助手在全局、项目和任务中使用的记忆。</p>
      </div>
      <div class="page-head__side">
        <span class="mem-stat"><b>{{ memories.length }}</b> 条记忆</span>
        <span class="mem-stat"><b>{{ pinnedCount }}</b> 条置顶</span>
        <button type="button" class="btn" :disabled="loading" @click="load">刷新</button>
        <button v-if="phone && canManage" class="btn btn--primary" @click="addError = ''; adding = true"><Icon name="add" />新增</button>
      </div>
    </header>

    <component :is="phone ? MobileSheet : 'div'" v-if="canManage && (!phone || adding)"
      :title="phone ? '新增记忆' : undefined" @close="adding = false">
      <form class="card add" @submit.prevent="remember">
        <div class="add__head">
          <span class="add__mark" aria-hidden="true">
            <Icon name="memory" />
          </span>
          <div>
            <h3>记一条新记忆</h3>
            <p>写长期有效的偏好、约束或已确认的事实；不要写临时进度或凭据。</p>
          </div>
        </div>
        <textarea
          v-model="content"
          class="textarea add__content"
          rows="2"
          placeholder="例如：客户要求接口默认使用 v2；合并前必须跑后端全量测试"
        ></textarea>
        <p v-if="addError" class="callout" role="alert">{{ addError }}</p>
        <div class="add__row">
          <label class="field add__scope">
            可见域
            <select v-model="newScope" class="select">
              <option value="global">全局（所有对话可见）</option>
              <option value="session">项目</option>
              <option value="work">任务</option>
            </select>
          </label>
          <label v-if="newScope === 'session'" class="field add__id">
            项目
            <select v-model="newScopeId" class="select">
              <option value="">选择一个项目…</option>
              <option v-for="item in activeSessions" :key="item.code" :value="item.code">
                {{ item.code }} · {{ item.title }}
              </option>
            </select>
          </label>
          <label v-else-if="newScope === 'work'" class="field add__id">
            任务
            <select v-model="newScopeId" class="select">
              <option value="">选择任务…</option>
              <option v-for="item in works" :key="item.code" :value="item.code">
                {{ item.code }} · {{ item.title }}
              </option>
            </select>
          </label>
          <label class="field add__tags">
            标签（逗号分隔，可空）
            <input v-model="newTags" class="input" type="text" placeholder="偏好，测试" />
          </label>
          <label class="pin-toggle">
            <input v-model="newPinned" type="checkbox" />
            <span class="pin-toggle__box" aria-hidden="true">
              <Icon name="check" :size="14" />
            </span>
            <span>置顶</span>
          </label>
          <button type="submit" class="btn btn--primary add__submit" :disabled="saving || !content.trim()">
            {{ saving ? "保存中" : "记住" }}
          </button>
        </div>
      </form>
    </component>

    <div class="toolbar">
      <form class="search" @submit.prevent="load">
        <Icon name="search" :size="17" />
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
            : '在对话里记下的偏好和约定会出现在这里。'
        "
      />
    </div>
    <ul v-else class="memory-list">
      <li
        v-for="memory in memories"
        :key="memory.id"
        class="card memory"
        :class="[`memory--${memory.scope}`, { 'memory--pinned': memory.pinned }]"
      >
        <div class="memory__head">
          <span v-if="memory.pinned" class="memory__pin" title="已置顶">
            <Icon name="pin" :size="14" />
            置顶
          </span>
          <span class="memory__scope">{{ scopeLabel(memory.scope) }}</span>
          <span v-if="memory.scope !== 'global'" class="mono memory__target">{{ scopeTarget(memory) }}</span>
          <span v-if="!phone && memory.source" class="chip">{{ memory.source }}</span>
          <span class="memory__time mono">{{ formatShort(memory.updated_at) }}</span>
          <button v-if="canManage && phone" class="icon-btn" title="记忆操作" @click="optionsFor = memory"><Icon name="more" weight="bold" :size="21" /></button>
          <template v-else-if="canManage">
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
          <textarea v-model="editContent" class="textarea" rows="3"></textarea>
          <input v-model="editTags" class="input" type="text" placeholder="标签（逗号分隔）" />
          <div class="memory__edit-actions">
            <button type="button" class="btn btn--sm" @click="cancelEdit">取消</button>
            <button
              type="button"
              class="btn btn--sm btn--primary"
              :disabled="busy === `edit:${memory.id}` || !editContent.trim()"
              @click="saveEdit(memory)"
            >
              保存修改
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
    <MobileSheet v-if="phone && optionsFor" title="记忆操作" @close="optionsFor = null">
      <div class="sheet-actions">
        <button @click="togglePin(optionsFor); optionsFor = null"><Icon name="pin" />{{ optionsFor.pinned ? '取消置顶' : '置顶' }}</button>
        <button @click="startEdit(optionsFor); optionsFor = null"><Icon name="edit" />编辑</button>
        <button @click="forget(optionsFor); optionsFor = null"><Icon name="archive" />忘记</button>
      </div>
    </MobileSheet>
  </section>
</template>

<style scoped>
.memories-page {
  max-width: 1040px;
}

.mem-stat {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}

.mem-stat b {
  color: var(--text);
  font: 700 14px/1 var(--mono);
}

.add {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 18px;
  border-color: color-mix(in srgb, var(--accent) 20%, var(--line));
}

.add__head {
  display: flex;
  align-items: center;
  gap: 10px;
}

.add__mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  flex: 0 0 auto;
  border-radius: 10px;
  background: var(--accent-soft);
  color: var(--accent);
}

.add__head h3 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 680;
}

.add__head p {
  margin: 2px 0 0;
  color: var(--muted);
  font-size: 11.5px;
}

.add__content {
  min-height: 64px;
}

.add__row {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
}

.add__scope {
  flex: 0 0 170px;
}

.add__id {
  flex: 0 1 220px;
}

.add__tags {
  flex: 1 1 170px;
}

.pin-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 38px;
  padding: 0 4px;
  color: var(--muted);
  font-size: 12.5px;
  cursor: pointer;
  user-select: none;
}

.pin-toggle input {
  position: absolute;
  opacity: 0;
  pointer-events: none;
}

.pin-toggle__box {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border: 1.5px solid var(--line-strong);
  border-radius: 6px;
  color: transparent;
  transition: background 0.15s ease, border-color 0.15s ease;
}

.pin-toggle input:checked + .pin-toggle__box {
  border-color: var(--accent);
  background: var(--accent);
  color: var(--accent-contrast);
}

.pin-toggle input:focus-visible + .pin-toggle__box {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.add__submit {
  min-height: 38px;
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
  color: var(--faint);
}

.search .input {
  flex: 1 1 auto;
}

.pinned-only {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--muted);
  font-size: 12.5px;
  cursor: pointer;
}

.memory-list {
  display: flex;
  flex-direction: column;
  gap: 9px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.memory {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 13px 15px 13px 17px;
  overflow: hidden;
}

.memory::before {
  content: "";
  position: absolute;
  left: 0;
  top: 12px;
  bottom: 12px;
  width: 3px;
  border-radius: 3px;
  background: var(--muted);
}

.memory--session::before {
  background: var(--accent);
}

.memory--work::before {
  background: var(--accent-2);
}

.memory--pinned {
  border-color: color-mix(in srgb, var(--accent) 35%, var(--line));
  background: var(--bg-elevated);
}

.memory__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  font-size: 11.5px;
}

.memory__pin {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 650;
}

.memory__scope {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--text-soft);
  font-weight: 600;
}

.memory--session .memory__scope {
  background: var(--accent-soft);
  color: var(--accent);
}

.memory--work .memory__scope {
  background: var(--accent-2-soft);
  color: var(--accent-2);
}

.memory__target {
  color: var(--muted);
  font-size: 11px;
}

.memory__head .btn--link {
  margin-left: 2px;
}

.memory__time {
  margin-left: auto;
  color: var(--faint);
  font-size: 11px;
}

.memory__content {
  margin: 0;
  color: var(--text);
  font-size: 13.5px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}

.memory__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.memory__edit-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
@media (max-width: 800px) {
  .mem-stat, .add__head h3, .add__mark, .search > svg, .memory::before { display: none; }
  .add { padding: 0; border: none; }
  .add__row > label { min-width: 0; }
  .add__scope, .add__id { flex: 1 0 100%; }
  .add__tags { flex: 1 1 120px; }
  .search { flex: 1 0 100%; max-width: none; }
  .search .input { min-width: 0; }
  .seg__item { padding: 5px 8px; }
  .memory-list { gap: 0; border-radius: 12px; overflow: hidden; }
  .memory { padding: 12px; border-radius: 0; border: none; border-bottom: 1px solid var(--line); }
  .memory__target { font-family: inherit; overflow-wrap: anywhere; }
  .memory__head { gap: 7px; }
  .memory__head .icon-btn { width: 40px; height: 36px; }
  .memory__content { order: -1; }
}
</style>
