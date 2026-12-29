<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { useMessage } from "naive-ui";
import { controlPath, request } from "../api";
import { fetchArchitectureWorks, type ArchitectureWorkItem } from "../coreApi";
import { useConsoleStore } from "../store";
import Icon from "../components/Icon.vue";
import MermaidDiagram from "../components/MermaidDiagram.vue";

type Mode = "inspect" | "frontend" | "stack";
type Connection = { id: string; title: string; modes: Mode[]; logs: boolean; credential: boolean };
type Plan = {
  id: string; revision: number; summary: string; mode: Mode; connection: string; sha: string;
  result?: { ok: boolean; at: number; checks: Record<string, boolean>; actual_sha?: string; expires_at?: number; url?: string };
};
type ArchitectureMeta = {
  status: "absent" | "modeling" | "ready" | "failed";
  source: string; revision: string; updated_at: number; started_at: number; finished_at: number;
  error: string; trigger: string; sha: string; modeling_available: boolean;
  summary: {
    total?: number; architecture?: number; impl?: number;
    by_kind?: Record<string, number>; open_annotations?: number; open_by_kind?: Record<string, number>;
  };
};
type ExecutionMeta = {
  status: string; connection: string; title: string; error: string; sha: string;
  enabled_at: number; ready: boolean; choices: { id: string; title: string }[];
};
type ProjectLink = {
  target: string; title: string; repository: string; executable?: boolean;
  relation: "coupled" | "shared-environment" | "depends-on" | string;
  note: string; direction: "out" | "in" | "derived"; source: "manual" | "derived";
  environment?: string; by: string; at: number;
};
type ProjectGroup = { id: string; title: string };
type BranchMeta = {
  role: string; label: string; branch: string; sha: string;
  architecture: ArchitectureMeta;
};
type Project = {
  id: string; repository: string; title: string; branch: string; sha: string;
  execution?: ExecutionMeta;
  group?: ProjectGroup; develop_branch?: string; branches?: BranchMeta[];
  connections: Connection[]; services: { path: string; stack: string[]; suggestions?: string[] }[];
  draft?: Plan; history: Plan[]; architecture: ArchitectureMeta; links: ProjectLink[];
};
type ArchAnnotation = {
  id: string; author: string; kind: string; status: string; targets: string[];
  message: string; replies: { author: string; message: string; line?: number }[];
};
type ArchDiagram = {
  path: string; kind: string; layer: string; mermaid: string;
  annotations: ArchAnnotation[]; entities: number;
};
type ArchitectureDetail = Omit<ArchitectureMeta, "summary"> & {
  summary: ArchitectureMeta["summary"];
  role?: string; branch?: string;
  diagrams: ArchDiagram[];
  history: {
    trigger: string; status: string; sha: string; started_at: number; finished_at: number;
    error: string; diagrams: number; revision: string;
  }[];
};
type Sandbox = {
  work: string; title: string; state: string; sha: string; expires?: number;
  submission_id?: string; head_sha?: string; reason?: string;
};

const store = useConsoleStore();
const message = useMessage();
const projects = ref<Project[]>([]);
const current = ref<Project>();
const connection = ref("");
const selected = computed(() => current.value?.connections.find(c => c.id === connection.value));
const form = ref({ title: "", repository: "", branch: "develop", develop_branch: "", group_title: "" });
const showImport = ref(false);
const busy = ref("");
const error = ref("");
const prompt = ref("");
const previous = ref("");
const password = ref("");
const logs = ref<Record<string, number>>();
const boxes = ref<Sandbox[]>([]);
const saved = computed(() => current.value?.history.slice(-1)[0]);
const draft = computed(() => current.value?.draft);
const plan = computed(() => draft.value || saved.value);
const execConnection = ref("");
const logConnection = computed(() => {
  const chosen = current.value?.connections.find(c => c.id === (saved.value || draft.value)?.connection);
  if (chosen?.logs) return chosen;
  return current.value?.connections.find(c => c.logs) || chosen;
});
const labels = { inspect: "只读检查", frontend: "前端联调", stack: "整套验收" };
const examples = { inspect: "只核对版本，不部署", frontend: "只跑前端，接测试后端", stack: "前后端一起跑，数据隔离" };
const facts: Record<string, string> = {
  revision: "运行版本", readonly: "只读限制", isolated: "隔离环境", frontend: "前端", backend: "接口",
  lines: "采样行数", errors: "错误", warnings: "警告", healthy: "运行中", unavailable: "不可用",
};
const previewPath = (path: string) => path.startsWith("/") ? controlPath(path) : path;
const endpoint = () => "/internal/hub/" + current.value!.id;
const post = <T,>(url: string, args: object) => request<T>(url, { method: "POST", body: JSON.stringify(args) });
const projectGroups = computed(() => {
  const out: { id: string; title: string; projects: Project[] }[] = [];
  const byId = new Map<string, { id: string; title: string; projects: Project[] }>();
  for (const p of projects.value) {
    const group = p.group?.id ? p.group : { id: "__ungrouped", title: "未分组" };
    let bucket = byId.get(group.id);
    if (!bucket) {
      bucket = { id: group.id, title: group.title, projects: [] };
      byId.set(group.id, bucket);
      out.push(bucket);
    }
    bucket.projects.push(p);
  }
  return out;
});
const groupSiblings = computed(() => {
  const gid = current.value?.group?.id;
  return gid ? projects.value.filter(p => p.group?.id === gid) : [];
});
const groupSummary = computed(() => {
  let modeled = 0; let diagrams = 0; let open = 0;
  for (const p of groupSiblings.value) {
    const main = (p.branches || []).find(b => b.role === "main")?.architecture || p.architecture;
    if (main?.status === "ready") {
      modeled += 1;
      diagrams += main.summary?.total ?? 0;
      open += main.summary?.open_annotations ?? 0;
    }
  }
  return { repositories: groupSiblings.value.length, modeled, diagrams, open };
});

// 3 top-level tabs: 架构模型 · 工单架构改动 · 仓库设置
const TAB_ARCH = 0;
const TAB_WORKS = 1;
const TAB_REPO = 2;

// 仓库设置 sub-tabs
const repoSub = ref(0);
const REPO_LINKS = 0;
const REPO_PLAN = 1;
const REPO_SANDBOX = 2;
const REPO_LOGS = 3;
const tab = ref(TAB_ARCH);

// ---------- architecture model ----------
const arch = ref<ArchitectureDetail | null>(null);
const archRole = ref<"main" | "develop">("main");
const archBusy = ref(false);
const archError = ref("");
const archPath = ref("");
const archView = ref<"graph" | "source">("graph");
const annOpen = ref(true);
let archTimer: number | undefined;
const archStatusLabel: Record<string, string> = {
  absent: "未建模", modeling: "后台建模中", ready: "已就绪", failed: "建模失败",
};
const archSourceLabel: Record<string, string> = { modeling: "后台建模", checkout: "仓库 .arch" };
const archKindLabel: Record<string, string> = {
  OVERVIEW: "全景边界", DOMAIN: "领域概念", FLOW: "业务流", SEQUENCE: "协议时序",
  STATE: "状态机", CLASS: "组件契约", DATA: "数据契约", OTHER: "其他",
};
const archLayerLabel: Record<string, string> = { architecture: "架构层", impl: "实现层" };
const annotationKindLabel: Record<string, string> = {
  proposal: "设计说明", impl: "待落码", question: "待拍板", design: "设计缺陷",
  commonality: "共性未抽象", accidental: "偶发/搬家", drift: "偏差/卡点",
};
const relationLabel: Record<string, string> = {
  coupled: "有耦合", "shared-environment": "同环境", "depends-on": "依赖",
};
const works = ref<ArchitectureWorkItem[]>([]);
const workListAvailable = ref(false);
const worksMode = ref<"work" | "diagram">("work");
const fileStatusLabel: Record<string, string> = { added: "新增", modified: "修改", deleted: "删除", unchanged: "未变" };
type DiagramGroup = { path: string; kind: string; layer: string; works: { item: ArchitectureWorkItem; status: string }[] };
const diagramGroups = computed<DiagramGroup[]>(() => {
  const map = new Map<string, DiagramGroup>();
  for (const item of works.value) {
    for (const entry of item.paths ?? []) {
      let group = map.get(entry.path);
      if (!group) {
        group = { path: entry.path, kind: entry.kind, layer: entry.layer, works: [] };
        map.set(entry.path, group);
      }
      group.works.push({ item, status: entry.file_status });
    }
  }
  return [...map.values()].sort(
    (a, b) => b.works.length - a.works.length || a.path.localeCompare(b.path),
  );
});
function revisionState(item: ArchitectureWorkItem): "" | "current" | "stale" {
  if (!item.after_revision || !arch.value?.revision) return "";
  return item.after_revision === arch.value.revision ? "current" : "stale";
}
const archDiagrams = computed(() => arch.value?.diagrams ?? []);
const archLayers = computed(() => {
  const groups: { key: string; label: string; items: ArchDiagram[] }[] = [];
  for (const key of ["architecture", "impl"]) {
    const items = archDiagrams.value.filter(item => item.layer === key);
    if (items.length) groups.push({ key, label: archLayerLabel[key], items });
  }
  return groups;
});
const selectedDiagram = computed(() => archDiagrams.value.find(item => item.path === archPath.value) || archDiagrams.value[0]);
const openAnnotations = computed(() => arch.value?.summary.open_by_kind ?? {});
const diagramOpenCount = computed(() => (selectedDiagram.value?.annotations ?? []).filter(item => item.status === "open").length);
const tabs = computed(() => [
  { label: "架构模型" },
  { label: "工单架构改动", count: works.value.length },
  { label: "仓库设置" },
]);
const repoPills = computed(() => [
  { label: "关联仓库", count: current.value?.links.length ?? 0 },
  { label: "联调方案" },
  { label: "验收沙箱" },
  { label: "节点日志" },
  { label: "配置历史" },
]);

function clearArchTimer() {
  if (archTimer !== undefined) {
    window.clearTimeout(archTimer);
    archTimer = undefined;
  }
}

async function loadArchitecture(poll = false) {
  const project = current.value;
  if (!project) return;
  if (!poll) archBusy.value = true;
  archError.value = "";
  try {
    const role = archRole.value;
    const roleQuery = role === "main" ? "" : "?role=" + role;
    const result = await request<{ project: Project; architecture: ArchitectureDetail }>(
      "/internal/hub/" + project.id + "/architecture" + roleQuery,
    );
    if (current.value?.id !== project.id || archRole.value !== role) return;
    projects.value = projects.value.map(item => item.id === result.project.id ? result.project : item);
    current.value = result.project;
    arch.value = result.architecture;
    if (!arch.value.diagrams.some(item => item.path === archPath.value)) {
      archPath.value = arch.value.diagrams[0]?.path ?? "";
    }
    if (result.project.execution?.ready) {
      try {
        const listing = await fetchArchitectureWorks(60, result.project.id);
        if (current.value?.id === project.id) {
          works.value = listing.works;
          workListAvailable.value = true;
        }
      } catch {
        workListAvailable.value = false;
      }
    } else {
      works.value = [];
      workListAvailable.value = false;
    }
    if (arch.value.status === "modeling") {
      clearArchTimer();
      archTimer = window.setTimeout(() => { void loadArchitecture(true); }, 1500);
    }
  } catch (e) {
    if (!poll) archError.value = e instanceof Error ? e.message : "读取架构模型失败";
  } finally {
    if (!poll) archBusy.value = false;
  }
}

// ---------- links ----------
const linkForm = ref({ target: "", relation: "coupled", note: "" });
const showLinkForm = ref(false);
const otherProjects = computed(() => projects.value.filter(item => item.id !== current.value?.id));
const projectLinks = computed(() => current.value?.links ?? []);
function updateProject(p: Project) {
  projects.value = projects.value.map(item => item.id === p.id ? p : item);
  if (current.value?.id === p.id) {
    current.value = p;
    syncExecConnection(p);
  }
}
function syncExecConnection(p: Project) {
  const meta = p.execution;
  const pick = meta?.connection || meta?.choices?.[0]?.id || "";
  execConnection.value = meta?.choices?.some(choice => choice.id === pick)
    ? pick
    : meta?.choices?.[0]?.id || "";
}
function addLink() {
  if (!linkForm.value.target) return;
  return run("添加关联", async () => {
    const p = await post<Project>(endpoint() + "/links", linkForm.value);
    updateProject(p);
    linkForm.value = { target: "", relation: "coupled", note: "" };
    showLinkForm.value = false;
  });
}
function removeLink(link: ProjectLink) {
  return run("解除关联", async () => {
    const p = await request<Project>(endpoint() + "/links/" + encodeURIComponent(link.target), { method: "DELETE" });
    updateProject(p);
  });
}
function jumpToProject(link: ProjectLink) {
  const target = projects.value.find(item => item.id === link.target);
  if (target) select(target);
}
function switchBranch(role: "main" | "develop") {
  if (archRole.value === role) return;
  clearArchTimer();
  archRole.value = role;
  archPath.value = "";
  arch.value = null;
  void loadArchitecture();
}
function modelNow() {
  const roleQuery = archRole.value === "main" ? "" : "?role=" + archRole.value;
  return run("请求后台建模", async () => {
    const result = await post<{ project: Project; architecture: ArchitectureDetail }>(
      endpoint() + "/architecture/refresh" + roleQuery, {},
    );
    updateProject(result.project);
    arch.value = result.architecture;
    clearArchTimer();
    archTimer = window.setTimeout(() => { void loadArchitecture(true); }, 800);
  });
}

async function run(title: string, fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = title;
  error.value = "";
  try { await fn(); } catch (e) { error.value = e instanceof Error ? e.message : "操作失败，请刷新重试"; }
  finally { busy.value = ""; }
}
function select(p: Project, targetTab = TAB_ARCH) {
  clearArchTimer();
  current.value = p;
  tab.value = targetTab;
  repoSub.value = REPO_LINKS;
  error.value = prompt.value = previous.value = password.value = "";
  archError.value = "";
  boxes.value = [];
  logs.value = undefined;
  arch.value = null;
  archRole.value = "main";
  archPath.value = "";
  annOpen.value = true;
  works.value = [];
  workListAvailable.value = false;
  showLinkForm.value = false;
  linkForm.value = { target: "", relation: "coupled", note: "" };
  connection.value = (p.draft || p.history.slice(-1)[0])?.connection || p.connections[0]?.id || "";
  syncExecConnection(p);
  showImport.value = false;
  void loadArchitecture();
}
function refresh() {
  return run("读取项目", async () => {
    projects.value = (await request<{ projects: Project[] }>("/internal/hub")).projects;
    const p = projects.value.find(item => item.id === current.value?.id) || projects.value[0];
    if (p) select(p);
    else showImport.value = true;
  });
}
onMounted(refresh);
onBeforeUnmount(clearArchTimer);
function onboard() {
  return run("只读扫描目录", async () => {
    const groupTitle = form.value.group_title.trim();
    const groupId = groupTitle.toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 48);
    if (groupTitle && !groupId) throw new Error("所属项目名称请使用字母、数字、下划线或连字符");
    const p = await post<Project>("/internal/hub/import", {
      title: form.value.title,
      repository: form.value.repository,
      branch: form.value.branch,
      develop_branch: form.value.develop_branch.trim(),
      group: groupId,
      group_title: groupTitle,
    });
    projects.value.push(p); select(p);
    form.value = { title: "", repository: "", branch: "develop", develop_branch: "", group_title: "" };
  });
}
function change(action: string, args: object) {
  const text = prompt.value;
  return run(action === "plan" ? "生成草稿" : action === "trial" ? "节点试跑中" : "核对版本并保存", async () => {
    const p = await post<Project>(endpoint() + "/" + action, args);
    const old = previous.value;
    updateProject(p);
    select(p, TAB_REPO);
    repoSub.value = REPO_PLAN;
    previous.value = action === "plan" ? text : old;
    if (action === "apply") await store.refresh();
  });
}
function propose(example = "") {
  if (example) prompt.value = example;
  const message = prompt.value.trim();
  if (!message) return;
  if (/日志|异常|报错/.test(message)) { prompt.value = ""; openRepo(REPO_LOGS); return; }
  void change("plan", { message, connection: connection.value });
}
function showTab(i: number) {
  tab.value = i;
  error.value = "";
  if (i === TAB_ARCH) { void loadArchitecture(); return; }
  if (i === TAB_REPO) openRepo(repoSub.value);
}
function openRepo(i: number) {
  tab.value = TAB_REPO;
  repoSub.value = i;
  error.value = "";
  password.value = "";
  if (i === REPO_SANDBOX) return loadSandboxes();
}
function loadSandboxes() {
  return run("查询预览", async () => {
    boxes.value = (await request<{ items: Sandbox[] }>(endpoint() + "/sandboxes")).items;
  });
}
function sandboxPreviewLink(box: Sandbox) {
  if (box.state !== "ready" || !box.submission_id || !box.head_sha) return "";
  const parts = [box.work, "preview", box.submission_id, box.head_sha].map(encodeURIComponent);
  return controlPath("/internal/agent/works/" + parts.join("/"));
}
function query() {
  return run("查询脱敏摘要", async () => {
    const credential = password.value || null; password.value = "";
    logs.value = undefined;
    logs.value = (await post<{counts: Record<string, number>}>(endpoint() + "/logs",
      { credential, connection: logConnection.value?.id })).counts;
  });
}
function jump(path: string) {
  const url = new URL(location.href);
  url.searchParams.delete("project");
  url.hash = path; location.assign(url.href);
}
function enableExecution() {
  return run("启用执行环境", async () => {
    const p = await post<Project>(endpoint() + "/execution", { connection: execConnection.value });
    updateProject(p);
    await store.refresh();
    message.success(p.execution?.ready ? "已启用为可派工项目" : "执行环境未就绪");
  });
}
function jumpWorkArchitecture(code: string, diagram = "") {
  jump(
    "/works/" + encodeURIComponent(code) + "?tab=architecture"
    + (diagram ? "&diagram=" + encodeURIComponent(diagram) : ""),
  );
}
function formatTime(ts: number) {
  return ts ? new Date(ts * 1000).toLocaleString() : "—";
}
</script>

<template>
  <section class="hub">
    <header class="line spread"><h1 class="page-title">项目</h1>
      <div class="line"><button class="btn" :disabled="!!busy" @click="refresh"><Icon name="refresh" :size="16" />刷新</button>
      <button class="btn btn--primary" :disabled="!!busy" @click="showImport = !showImport; error = ''; password = ''">
        {{ showImport && current ? "返回" : "导入仓库" }}</button></div>
    </header>
    <p v-if="error" role="alert" class="notice bad">{{ error }}</p>
    <p v-if="busy" role="status" class="notice">{{ busy }}…</p>
    <fieldset :disabled="!!busy">
      <form v-if="showImport" class="sheet intake" @submit.prevent="onboard">
        <h2>从 GitHub 导入</h2>
        <p>先读取目录和分支版本，扫描不会运行仓库脚本，也不会推送代码。导入后会按操作者策略在后台建立 <code>.arch</code> 架构模型。</p>
        <label>项目名称<input v-model.trim="form.title" maxlength="60" placeholder="团队使用的名字" required /></label>
        <label>仓库<input v-model.trim="form.repository" placeholder="组织/仓库名" required /></label>
        <label>主分支<input v-model.trim="form.branch" required /></label>
        <label>开发分支（可选）<input v-model.trim="form.develop_branch" maxlength="120" placeholder="例如 develop" /></label>
        <label>所属项目（可选）<input v-model.trim="form.group_title" maxlength="60" placeholder="例如 SSE_Market" /></label>
        <button class="btn btn--primary" type="submit">扫描并导入</button>
      </form>

      <article v-else-if="current" class="sheet workspace">
        <div class="ws-head">
          <div class="ws-title">
            <select aria-label="当前项目" :value="current.id" @change="select(projects.find(p => p.id === ($event.target as HTMLSelectElement).value)!)">
              <optgroup v-for="g in projectGroups" :key="g.id" :label="g.title">
                <option v-for="p in g.projects" :key="p.id" :value="p.id">{{ p.title }}</option>
              </optgroup>
            </select>
            <span class="ws-meta">{{ current.repository }} · 主分支 {{ current.branch }} · {{ current.sha.slice(0, 8) }}<template v-if="current.develop_branch"> · 开发分支 {{ current.develop_branch }}</template></span>
          </div>
          <div class="line"></div>
        </div>

        <div v-if="current.group?.id" class="group-bar">
          <span class="ws-meta">所属项目 <b>{{ current.group.title }}</b> · {{ groupSummary.repositories }} 个仓库 · 主分支已建模 {{ groupSummary.modeled }} / {{ groupSummary.repositories }} · {{ groupSummary.diagrams }} 张图谱 · 未解决批注 {{ groupSummary.open }}</span>
          <span class="group-repos">
            <button
              v-for="p in groupSiblings"
              :key="p.id"
              type="button"
              class="btn"
              :class="{ on: p.id === current.id }"
              :aria-current="p.id === current.id ? 'true' : undefined"
              @click="p.id !== current.id && select(p)"
            >{{ p.title }}</button>
          </span>
        </div>

        <div class="exec-bar">
          <span class="ws-meta">
            <template v-if="current.execution?.ready">
              可派工执行 · {{ current.execution.title || current.execution.connection }}
            </template>
            <template v-else-if="current.execution?.status === 'failed'">
              执行未启用：{{ current.execution.error || "启动失败" }}
            </template>
            <template v-else>尚未启用为可派工项目</template>
          </span>
          <span class="line exec-actions">
            <select v-if="(current.execution?.choices?.length || 0) > 1" v-model="execConnection" aria-label="执行配置">
              <option v-for="choice in current.execution?.choices" :key="choice.id" :value="choice.id">{{ choice.title }}</option>
            </select>
            <button v-if="current.execution?.choices?.length" class="btn btn--primary" :disabled="!!busy || !execConnection"
              @click="enableExecution">
              {{ current.execution?.status === 'failed' ? "重试启用" : (current.execution?.ready ? "重新启用" : "启用执行") }}
            </button>
            <button v-if="current.execution?.ready" class="btn" @click="jump('/chat?target=' + encodeURIComponent(current.id))">与调度助手对话 →</button>
          </span>
        </div>

        <nav class="ws-tabs" role="tablist" aria-label="项目功能">
          <button
            v-for="(item, i) in tabs"
            :key="item.label"
            type="button"
            role="tab"
            :aria-selected="tab === i"
            :class="{ on: tab === i }"
            @click="showTab(i)"
          >
            {{ item.label }}
            <span v-if="item.count" class="tab-count">{{ item.count }}</span>
          </button>
        </nav>

        <!-- 架构模型 -->
        <section v-if="tab === TAB_ARCH" class="pane">
          <div v-if="current.develop_branch && current.branches?.length" class="branch-tabs" role="tablist" aria-label="架构分支">
            <button
              v-for="b in current.branches"
              :key="b.role"
              type="button"
              role="tab"
              :aria-selected="archRole === b.role"
              :class="{ on: archRole === b.role }"
              :disabled="archBusy && archRole !== b.role"
              @click="switchBranch(b.role as 'main' | 'develop')"
            >{{ b.label }} · {{ b.branch }} · {{ archStatusLabel[b.architecture.status] || "未建模" }}</button>
          </div>
          <div class="arch-bar">
            <div class="arch-bar__info">
              <span class="arch-pill" :class="'arch-pill--' + (arch?.status || current.architecture.status)">
                {{ archStatusLabel[arch?.status || current.architecture.status] || "未建模" }}
              </span>
              <span v-if="arch?.source" class="ws-meta">{{ archSourceLabel[arch.source] || arch.source }}</span>
              <template v-if="arch && arch.status === 'ready'">
                <span class="ws-meta">{{ arch.summary.total ?? 0 }} 张图谱 · 架构层 {{ arch.summary.architecture ?? 0 }} · 实现层 {{ arch.summary.impl ?? 0 }} · 未解决批注 {{ arch.summary.open_annotations ?? 0 }}</span>
                <span class="ws-meta">修订 {{ arch.revision }} · 更新于 {{ formatTime(arch.updated_at) }}</span>
              </template>
            </div>
            <div class="line">
              <button class="btn" :disabled="archBusy" @click="loadArchitecture()">{{ archBusy ? "读取中…" : "刷新" }}</button>
              <button
                class="btn btn--primary"
                :disabled="!!busy || arch?.status === 'modeling' || !(arch?.modeling_available ?? current.architecture.modeling_available)"
                @click="modelNow"
              >{{ arch?.status === "ready" ? "重新建模" : "开始后台建模" }}</button>
            </div>
          </div>
          <p v-if="archError" role="alert" class="notice bad">{{ archError }}</p>
          <p v-if="(arch?.status || current.architecture.status) === 'modeling'" class="notice" role="status">
            正在后台分析仓库并生成 <code>.arch/*.mmd</code> 图谱；完成前，Agent 仍基于原代码工作。
          </p>
          <p v-if="arch?.error" class="notice bad" role="alert">{{ arch.error }}</p>
          <div v-if="Object.keys(openAnnotations).length" class="ann-summary">
            <span v-for="(count, kind) in openAnnotations" :key="kind" class="ann-summary__item">
              <i class="ann-summary__dot" :class="'ann-summary__dot--' + kind" />
              {{ annotationKindLabel[kind] || kind }} <b>{{ count }}</b>
            </span>
          </div>
          <p v-if="arch && !arch.modeling_available" class="ws-meta">
            当前策略未授权该仓库的后台建模。可在项目策略的 <code>modeling</code> 中配置受信任的建模连接。
          </p>

          <div v-if="arch && arch.diagrams.length" class="arch-browser">
            <aside class="arch-tree" aria-label="图谱目录">
              <div v-for="group in archLayers" :key="group.key" class="arch-group">
                <h3>{{ group.label }} <small>{{ group.items.length }}</small></h3>
                <button
                  v-for="item in group.items"
                  :key="item.path"
                  type="button"
                  class="arch-file"
                  :class="{ on: selectedDiagram?.path === item.path }"
                  @click="archPath = item.path"
                >
                  <span class="arch-file__name"><code>{{ item.path }}</code>
                    <small>{{ archKindLabel[item.kind] || item.kind }} · {{ item.entities }} 元素</small>
                  </span>
                  <span v-if="item.annotations.filter(a => a.status === 'open').length" class="arch-file__badge">
                    {{ item.annotations.filter(a => a.status === "open").length }}
                  </span>
                </button>
              </div>
            </aside>
            <div v-if="selectedDiagram" class="arch-main">
              <div class="arch-main__head">
                <div class="arch-main__title">
                  <h3>.arch/{{ selectedDiagram.path }}</h3>
                  <span class="ws-meta">{{ archLayerLabel[selectedDiagram.layer] || selectedDiagram.layer }} · {{ archKindLabel[selectedDiagram.kind] || selectedDiagram.kind }}</span>
                </div>
                <div class="view-toggle" role="tablist" aria-label="图谱视图">
                  <button type="button" role="tab" :aria-selected="archView === 'graph'" :class="{ on: archView === 'graph' }" @click="archView = 'graph'">图形</button>
                  <button type="button" role="tab" :aria-selected="archView === 'source'" :class="{ on: archView === 'source' }" @click="archView = 'source'">源码</button>
                </div>
              </div>
              <div v-if="archView === 'graph'" class="arch-canvas">
                <MermaidDiagram :source="selectedDiagram.mermaid" :label="'.arch/' + selectedDiagram.path" />
              </div>
              <pre v-else class="source" tabindex="0">{{ selectedDiagram.mermaid }}</pre>

              <div v-if="selectedDiagram.annotations.length" class="ann-panel">
                <button type="button" class="ann-panel__toggle" :aria-expanded="annOpen" @click="annOpen = !annOpen">
                  <span>批注与讨论 · {{ selectedDiagram.annotations.length }} 条<template v-if="diagramOpenCount">（{{ diagramOpenCount }} 条未解决）</template></span>
                  <span class="ann-panel__chevron" :class="{ open: annOpen }">▾</span>
                </button>
                <div v-if="annOpen" class="annotations">
                  <div v-for="item in selectedDiagram.annotations" :key="item.id" class="annotation" :class="[item.status, 'kind-' + item.kind]">
                    <div class="annotation__head">
                      <span class="ann-kind">{{ annotationKindLabel[item.kind] || item.kind }}</span>
                      <code>{{ item.targets.join(" · ") }}</code>
                      <span class="ws-meta">{{ item.author }}</span>
                      <span v-if="item.status === 'resolved'" class="ws-meta">已解决</span>
                    </div>
                    <p>{{ item.message }}</p>
                    <div v-for="(reply, index) in item.replies" :key="index" class="reply">
                      <span class="ws-meta">{{ reply.author }}</span> {{ reply.message }}
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
          <p v-else-if="arch" class="empty-line">
            {{ arch.status === "failed" ? "后台建模失败，修复后可以重新开始建模。" : arch.status === "modeling" ? "正在后台建模，完成后图谱会按架构层与实现层列出。" : "还没有架构模型：配置后台建模连接后，新导入的仓库会自动在后台建图；也可以在就绪后手动开始。" }}
          </p>
        </section>

        <!-- 工单架构改动 -->
        <section v-else-if="tab === TAB_WORKS" class="pane">
          <div class="pane-head">
            <span class="ws-meta">每个工单提交时相对基线记录的 <code>.arch/*.mmd</code> 改动；不同工单可以按工单或按图谱对照查看。</span>
            <div class="view-toggle" role="tablist" aria-label="工单改动视图">
              <button type="button" role="tab" :aria-selected="worksMode === 'work'" :class="{ on: worksMode === 'work' }" @click="worksMode = 'work'">按工单</button>
              <button type="button" role="tab" :aria-selected="worksMode === 'diagram'" :class="{ on: worksMode === 'diagram' }" @click="worksMode = 'diagram'">按图谱</button>
            </div>
          </div>
          <p v-if="!current.execution?.ready" class="ws-meta">启用执行后可追踪每个工单的架构改动。</p>
          <p v-else-if="!workListAvailable" class="ws-meta">尚未读取到执行器数据。</p>
          <p v-if="!works.length" class="empty-line">还没有工单改动过架构模型。</p>
          <template v-else-if="worksMode === 'work'">
            <div v-for="item in works" :key="item.work.code" class="row-item">
              <div class="row-item__main">
                <div class="row-title">
                  <code class="work-code">{{ item.work.code }}</code>
                  <strong>{{ item.work.title }}</strong>
                  <span v-if="revisionState(item) === 'current'" class="rev-tag rev-tag--ok">与当前模型一致</span>
                  <span v-else-if="revisionState(item) === 'stale'" class="rev-tag rev-tag--warn">基于旧版模型</span>
                </div>
                <div class="ws-meta">
                  {{ item.diagrams }} 张图 · +{{ item.added_lines }} −{{ item.removed_lines }}
                  · 批注 +{{ item.annotations_added }} / 解决 {{ item.annotations_resolved }}
                  · {{ item.modeled ? "建模已就绪" : "基于原代码" }}
                  <template v-if="item.base_revision || item.after_revision"> · 图谱修订 {{ item.base_revision || "—" }} → {{ item.after_revision || "—" }}</template>
                  · {{ formatTime(item.updated_at) }}
                </div>
              </div>
              <button class="btn" type="button" @click="jumpWorkArchitecture(item.work.code)">查看架构改动 →</button>
            </div>
          </template>
          <template v-else>
            <div v-for="group in diagramGroups" :key="group.path" class="diagram-group">
              <div class="row-title">
                <code>.arch/{{ group.path }}</code>
                <span class="ws-meta">{{ archLayerLabel[group.layer] || group.layer }} · {{ archKindLabel[group.kind] || group.kind }} · {{ group.works.length }} 个工单改动</span>
              </div>
              <div v-for="entry in group.works" :key="entry.item.work.code" class="diagram-work">
                <div class="row-title">
                  <span class="rev-tag" :class="'rev-tag--' + entry.status">{{ fileStatusLabel[entry.status] || entry.status }}</span>
                  <code class="work-code">{{ entry.item.work.code }}</code>
                  <span>{{ entry.item.work.title }}</span>
                  <span class="ws-meta">{{ entry.item.modeled ? "建模已就绪" : "基于原代码" }}</span>
                </div>
                <button class="btn btn--ghost" type="button" @click="jumpWorkArchitecture(entry.item.work.code, group.path)">查看此图谱 →</button>
              </div>
            </div>
          </template>
        </section>

        <!-- 仓库设置 -->
        <section v-else class="pane">
          <div class="sub-pills" role="tablist" aria-label="仓库设置">
            <button
              v-for="(item, i) in repoPills"
              :key="item.label"
              type="button"
              role="tab"
              :aria-selected="repoSub === i"
              :class="{ on: repoSub === i }"
              @click="openRepo(i)"
            >
              {{ item.label }}<span v-if="item.count" class="tab-count">{{ item.count }}</span>
            </button>
          </div>

          <!-- 关联仓库 -->
          <template v-if="repoSub === REPO_LINKS">
            <div class="pane-head">
              <span class="ws-meta">同一环境的仓库会自动出现；长期耦合的仓库可以手动关联并直接跳转。</span>
              <button v-if="otherProjects.length" class="btn" @click="showLinkForm = !showLinkForm">
                {{ showLinkForm ? "取消" : "添加关联" }}
              </button>
            </div>
            <form v-if="showLinkForm" class="link-form" @submit.prevent="addLink">
              <select v-model="linkForm.target" aria-label="关联目标">
                <option value="" disabled>选择仓库</option>
                <option v-for="p in otherProjects" :key="p.id" :value="p.id">{{ p.title }} · {{ p.repository }}</option>
              </select>
              <select v-model="linkForm.relation" aria-label="关联类型">
                <option value="coupled">有耦合</option>
                <option value="shared-environment">同环境</option>
                <option value="depends-on">依赖</option>
              </select>
              <input v-model.trim="linkForm.note" maxlength="300" placeholder="说明耦合点或共享环境" />
              <button class="btn btn--primary" type="submit" :disabled="!linkForm.target">保存关联</button>
            </form>
            <p v-if="!projectLinks.length" class="empty-line">还没有关联的仓库。</p>
            <div v-for="link in projectLinks" :key="link.direction + link.target" class="row-item">
              <div class="row-item__main">
                <div class="row-title">
                  <span class="rel-tag" :class="'rel-tag--' + link.relation">{{ relationLabel[link.relation] || link.relation }}</span>
                  <strong>{{ link.title }}</strong>
                  <span class="ws-meta">{{ link.repository }}</span>
                  <span class="ws-meta">{{ link.direction === "in" ? "→ 本仓库" : link.direction === "derived" ? "自动发现" : "本仓库 →" }}</span>
                </div>
                <p v-if="link.note" class="ws-meta">{{ link.direction === "derived" ? "环境 · " + link.note : link.note }}</p>
              </div>
              <div class="line">
                <button class="btn" type="button" @click="jumpToProject(link)">跳转到此仓库 →</button>
                <button v-if="link.direction === 'out' && link.source === 'manual'" class="btn btn--ghost" type="button" @click="removeLink(link)">解除关联</button>
              </div>
            </div>
          </template>

          <!-- 联调方案 -->
          <div v-else-if="repoSub === REPO_PLAN" class="layout">
            <div class="col">
              <div class="line spread"><h2>服务连接</h2><small>{{ saved ? '已保存 v'+saved.revision : '尚未启用' }}</small></div>
              <div class="services">
                <div v-for="s in current.services" :key="s.path" class="line"><Icon name="folder" :size="19" />
                  <strong>{{ s.path === '.' ? '仓库根目录' : s.path }}</strong><span class="ws-meta">{{ s.stack.join(' · ') }}<template v-if="s.suggestions?.length"><br>启动建议 · {{ s.suggestions.join(' / ') }}</template></span></div>
                <p v-if="!current.services.length">没有识别到常见构建文件，请核对运行环境。</p>
              </div>
              <label>授权连接<select v-model="connection">
                <option v-for="c in current.connections" :key="c.id" :value="c.id">{{ c.title }}</option>
              </select></label>
              <div v-if="plan" class="diagram">
                <b>{{ labels[plan.mode] }} · {{ current.connections.find(c=>c.id===plan?.connection)?.title }}</b>
                <div v-if="plan.mode==='stack'"><span>前端</span> → <span>后端</span> → <span>独立数据</span></div>
                <div v-else-if="plan.mode==='frontend'"><span>新前端</span> → <span>测试接口 · 只读</span></div>
                <div v-else><span>分支版本</span> ↔ <span>已部署版本</span></div>
              </div>
              <div class="ws-meta" v-if="saved">当前默认 · {{ labels[saved.mode] }} {{ current.execution?.ready ? ' · 已连接执行器' : ' · 未启用代码写入' }}</div>
            </div>
            <div class="col">
              <h2>告诉雁阵怎么联调</h2>
              <p v-if="previous" class="bubble">{{ previous }}</p>
              <p v-if="!plan">已扫描 {{ current.services.length }} 个目录。可以直接描述目标，也可以选择下方方案。</p>
              <template v-else>
                <p><b>{{ draft ? '配置草稿' : '已保存' }} v{{ plan.revision }}</b>　{{ plan.summary }}</p>
                <div v-if="plan.result" class="result">
                  <strong :class="plan.result.ok ? 'good' : 'bad'">{{ plan.result.ok?'检查通过':'检查未通过，不能应用' }}</strong>
                  <div v-for="(value,key) in plan.result.checks" :key="key">{{ value?'✓':'×' }} {{ facts[key] }}</div>
                  <p v-if="plan.result.actual_sha">运行版本 {{ plan.result.actual_sha.slice(0,8) }}
                    <template v-if="plan.result.actual_sha!==plan.sha"> 与 {{ current.branch }} 的 {{ plan.sha.slice(0,8) }} 不一致。可查日志，部署同步后再核对。</template></p>
                  <p v-else-if="plan.mode==='inspect' && !plan.result.ok">未能确认运行版本，已保留草稿。</p>
                  <small v-if="plan.result.expires_at">有效至 {{ new Date(plan.result.expires_at*1000).toLocaleString() }} </small>
                  <a v-if="plan.result.url && plan.result.ok && (!plan.result.expires_at || plan.result.expires_at*1000>Date.now())" :href="previewPath(plan.result.url)" target="_blank" rel="noreferrer">打开试跑环境 ↗</a>
                </div>
                <div v-if="draft" class="line wrap">
                  <button class="btn" @click="change('trial',{draft:draft.id})">{{draft.mode==='inspect'?'核对运行版本':'隔离试跑'}}</button>
                  <button v-if="draft.result?.ok && Date.now()/1000 < Math.min(draft.result.at+1800,draft.result.expires_at || Infinity)" class="btn btn--primary" @click="change('apply',{draft:draft.id})">保存为项目默认</button>
                </div>
                <small v-if="draft">保存前不会改变已有默认方案。试跑结果最多保留 30 分钟供确认。</small>
                <button v-else-if="saved" class="btn" @click="change('plan',{restore:saved.revision})">按当前配置重新检查</button>
              </template>
              <div class="line wrap"><button v-for="m in selected?.modes" :key="m" class="chip" @click="propose(examples[m])">{{ labels[m] }}</button>
                <button v-if="logConnection?.logs" class="chip" @click="openRepo(REPO_LOGS)">查日志</button></div>
              <form @submit.prevent="propose()" class="compose">
                <textarea v-model="prompt" aria-label="配置需求" maxlength="600" rows="3" placeholder="例如，只跑前端，连接测试后端"></textarea>
                <div class="line spread"><small>不要在对话中输入密钥</small><button class="btn btn--primary" :disabled="!prompt.trim()">生成方案</button></div>
              </form>
            </div>
          </div>

          <!-- 验收沙箱 -->
          <template v-else-if="repoSub === REPO_SANDBOX">
            <p v-if="!boxes.length" class="empty-line">{{ current.execution?.ready ? '当前没有待验收的提交。' : '此项目尚未启用开发执行器。' }}</p>
            <div v-for="b in boxes" :key="b.work" class="row-item">
              <div class="row-item__main">
                <strong>{{ b.title }}</strong>
                <p class="ws-meta">
                  {{ b.sha.slice(0,8) }} ·
                  {{ b.state === 'ready' ? '沙箱预览就绪，可体验后验收' : b.state === 'preview_failed' ? ('预览未就绪' + (b.reason ? '：' + b.reason : '')) : '查看检查详情' }}
                  {{ b.expires ? ' · '+new Date(b.expires*1000).toLocaleString()+' 回收' : '' }}
                </p>
              </div>
              <a v-if="sandboxPreviewLink(b)" class="btn btn--primary" :href="sandboxPreviewLink(b)"
                 target="_blank" rel="noopener noreferrer">打开预览 ↗</a>
              <button class="btn" @click="jump('/works/'+b.work)">进入任务</button>
            </div>
          </template>

          <!-- 节点日志 -->
          <template v-else-if="repoSub === REPO_LOGS">
            <p v-if="!logConnection?.logs" class="empty-line">当前仓库没有配置支持日志查询的授权连接。</p>
            <template v-else>
              <p class="ws-meta">{{ logConnection.title }} · 仅返回最近样本的统计信息，原始内容留在节点。</p>
              <form @submit.prevent="query" autocomplete="off" class="logs-form">
                <label v-if="logConnection.credential">一次性连接密码<input type="password" autocomplete="new-password" v-model="password" maxlength="512" required /></label>
                <button class="btn" type="submit">查询日志摘要</button>
              </form>
              <div v-if="logs" class="result"><div v-for="(v,k) in logs" :key="k" class="line spread"><span>{{facts[k]}}</span><b>{{v}}</b></div></div>
            </template>
          </template>

          <!-- 配置历史 -->
          <template v-else>
            <p v-if="!saved" class="empty-line">还没有已保存的方案。</p>
            <div v-for="v in [...current.history].reverse()" :key="v.id" class="row-item">
              <span>v{{v.revision}} · {{labels[v.mode]}} · {{v.sha.slice(0,8)}} · {{current.connections.find(c=>c.id===v.connection)?.title}}</span>
              <button class="btn" @click="change('plan',{restore:v.revision})">恢复到草稿</button>
            </div>
          </template>
        </section>
      </article>
    </fieldset>
  </section>
</template>

<style scoped>
.exec-bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:8px 18px;border-bottom:1px solid var(--line)}
.exec-bar .exec-actions{display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap}
.exec-bar select{padding:6px 8px;border-radius:8px;border:1px solid var(--line);background:var(--bg-elevated);color:var(--text);font:inherit;font-size:12.5px}

.group-bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:8px 18px;border-bottom:1px solid var(--line);background:var(--bg-sunken)}
.group-repos{display:inline-flex;flex-wrap:wrap;gap:6px}
.group-repos .btn.on{background:var(--bg-elevated);color:var(--text);font-weight:600}
.branch-tabs{display:inline-flex;flex-wrap:wrap;gap:2px;padding:3px;border-radius:10px;background:var(--bg-sunken);align-self:start;max-width:100%}
.branch-tabs button{display:inline-flex;align-items:center;gap:6px;border:0;border-radius:8px;background:transparent;color:var(--muted);font:inherit;font-size:12.5px;font-weight:550;padding:6px 11px;cursor:pointer}
.branch-tabs button:hover{color:var(--text)}
.branch-tabs button.on{background:var(--bg-elevated);color:var(--text);box-shadow:0 1px 2px rgba(0,0,0,.08)}
.hub{max-width:1100px;margin:auto;padding-bottom:32px;color:var(--text)}
fieldset{margin:0;padding:0;min-width:0;border:0}
.line{display:flex;align-items:center;gap:8px}
.wrap{flex-wrap:wrap}.spread{justify-content:space-between}header{margin-bottom:20px}
.sheet{background:var(--bg-elevated);border:1px solid var(--line-strong);border-radius:15px;padding:20px;min-width:0;display:grid;gap:14px;overflow-wrap:anywhere}
h2,h3,p{margin:0}h2{font-size:16px;font-weight:650}h3{font-size:14.5px;font-weight:650}p{color:var(--text-soft);line-height:1.7}
small,.ws-meta{font-size:12px;color:var(--muted);overflow-wrap:anywhere;line-height:1.6}
.intake{max-width:580px;margin:auto;display:grid;gap:15px}
input,select,textarea{display:block;width:100%;padding:10px;border:1px solid var(--line-strong);border-radius:9px;color:inherit;background:var(--bg-elevated);font:inherit;min-width:0}
label input,label select{margin:6px 0}.line select{width:auto;max-width:100%;font-weight:600}
.compose{border:1px solid var(--line-strong);padding:11px;border-radius:12px}
.compose textarea{border:0;padding:4px;resize:vertical}
.result,.notice,.bubble,.diagram{background:var(--bg-sunken);padding:12px 13px;border-radius:10px;line-height:1.8}
.diagram{font-size:13px}.diagram div{display:flex;align-items:center;justify-content:center;gap:6px;margin:14px 0 5px}
.diagram span,.chip{background:var(--bg-elevated);border:1px solid var(--line-strong);border-radius:8px;padding:6px 9px;color:var(--text)}
.chip{font-size:13px}.chip:hover{color:var(--accent)}.notice{margin-bottom:2px}
.services .line{border-bottom:1px solid var(--line);padding:10px 0;flex-wrap:wrap}
.good{color:var(--ok)}.bad{color:var(--bad)}.bubble{margin-left:12%;background:var(--accent-soft)}
code{font-family:var(--mono);font-size:12px;overflow-wrap:anywhere}

/* one workspace block */
.workspace{gap:0;padding:0;overflow:hidden}
.ws-head{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;padding:16px 20px 12px}
.ws-title{display:flex;align-items:center;flex-wrap:wrap;gap:10px;min-width:0}
.ws-meta{font-size:12px;color:var(--muted);overflow-wrap:anywhere}
.ws-tabs{display:flex;gap:6px;padding:0 20px;border-bottom:1px solid var(--line-strong)}
.ws-tabs button{display:inline-flex;align-items:center;gap:6px;padding:10px 4px;margin-bottom:-1px;border:0;border-bottom:2px solid transparent;background:none;color:var(--muted);font:inherit;font-size:14px;font-weight:550;cursor:pointer}
.ws-tabs button:hover{color:var(--text)}
.ws-tabs button.on{color:var(--accent);border-color:currentColor;font-weight:650}
.tab-count{font-size:11px;min-width:18px;padding:1px 5px;border-radius:999px;background:var(--bg-sunken);color:var(--muted);text-align:center;font-weight:600}
.ws-tabs button.on .tab-count,.sub-pills button.on .tab-count{background:var(--accent-soft);color:var(--accent)}
.pane{display:grid;gap:14px;padding:18px 20px 22px;min-width:0}
.pane-head{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px}
.empty-line{padding:20px;border:1px dashed var(--line-strong);border-radius:10px;color:var(--muted);font-size:13px;text-align:center;line-height:1.7}
.row-item{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;padding:12px 0;border-bottom:1px solid var(--line)}
.row-item:last-child{border-bottom:0;padding-bottom:2px}
.row-item__main{display:grid;gap:5px;min-width:0}
.row-item__main p{margin:0}
.row-title{display:flex;align-items:center;flex-wrap:wrap;gap:8px}
.work-code{background:var(--bg-sunken);border-radius:5px;padding:1px 6px;font-weight:600}
.rel-tag{font-size:11px;font-weight:600;padding:2px 7px;border-radius:999px;background:var(--bg-sunken);color:var(--text-soft)}
.rel-tag--coupled{background:var(--accent-soft);color:var(--accent)}
.rel-tag--shared-environment{background:var(--ok-soft);color:var(--ok)}
.rel-tag--depends-on{background:var(--violet-soft);color:var(--violet)}
.rev-tag{font-size:11px;font-weight:600;padding:2px 7px;border-radius:999px;background:var(--bg-sunken);color:var(--text-soft)}
.rev-tag--ok{background:var(--ok-soft);color:var(--ok)}
.rev-tag--warn{background:var(--warn-soft);color:var(--warn)}
.rev-tag--added{background:var(--ok-soft);color:var(--ok)}
.rev-tag--modified{background:var(--warn-soft);color:var(--warn)}
.rev-tag--deleted{background:var(--bad-soft);color:var(--bad)}
.diagram-group{display:grid;gap:8px;padding:12px 0;border-bottom:1px solid var(--line)}
.diagram-group:last-child{border-bottom:0;padding-bottom:2px}
.diagram-work{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;padding:8px 10px 8px 14px;border-left:2px solid var(--line-strong);border-radius:0 8px 8px 0;background:var(--bg-sunken)}

/* architecture */
.arch-pill{font-size:12px;padding:3px 9px;border-radius:999px;background:var(--bg-sunken);color:var(--muted);font-weight:600}
.arch-pill--modeling{background:var(--warn-soft);color:var(--warn)}
.arch-pill--ready{background:var(--ok-soft);color:var(--ok)}
.arch-pill--failed{background:var(--bad-soft);color:var(--bad)}
.arch-bar{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px}
.arch-bar__info{display:flex;align-items:center;flex-wrap:wrap;gap:4px 12px;min-width:0}
.ann-summary{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12.5px;color:var(--muted)}
.ann-summary__item{display:inline-flex;align-items:center;gap:5px}
.ann-summary__item b{color:var(--text);font-weight:600}
.ann-summary__dot{width:8px;height:8px;border-radius:50%;background:var(--muted)}
.ann-summary__dot--proposal{background:var(--ok)}
.ann-summary__dot--impl{background:var(--progress)}
.ann-summary__dot--question{background:var(--progress)}
.ann-summary__dot--design{background:var(--warn)}
.ann-summary__dot--commonality{background:var(--violet)}
.ann-summary__dot--accidental{background:var(--bad)}
.ann-summary__dot--drift{background:var(--bad)}
.arch-browser{display:grid;grid-template-columns:230px minmax(0,1fr);gap:18px;align-items:start;min-width:0}
.arch-tree{display:grid;gap:14px;padding:12px;border-radius:12px;background:var(--bg-sunken);align-content:start}
.arch-group{display:grid;gap:4px}
.arch-group h3{margin:0 0 2px;font-size:11.5px;color:var(--muted);font-weight:600;letter-spacing:.02em}
.arch-group h3 small{font-weight:400}
.arch-file{display:flex;justify-content:space-between;gap:8px;align-items:center;padding:8px 9px;border:1px solid transparent;border-radius:8px;background:transparent;color:var(--text);cursor:pointer;text-align:left;font:inherit}
.arch-file:hover{border-color:var(--line-strong);background:var(--bg-elevated)}
.arch-file.on{border-color:var(--accent);background:var(--bg-elevated)}
.arch-file__name{display:grid;gap:2px;min-width:0}
.arch-file__name code{font-size:12px;font-weight:600}
.arch-file__name small{color:var(--muted);font-size:11px}
.arch-file__badge{font-size:11px;min-width:20px;text-align:center;padding:1px 6px;border-radius:999px;background:var(--warn-soft);color:var(--warn);font-weight:600}
.arch-main{display:grid;gap:12px;min-width:0}
.arch-main__head{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px}
.arch-main__title{display:flex;align-items:baseline;flex-wrap:wrap;gap:4px 10px;min-width:0}
.arch-main__title h3{font-family:var(--mono);font-size:14px;font-weight:600;overflow-wrap:anywhere}
.view-toggle{display:inline-flex;border:1px solid var(--line-strong);border-radius:8px;padding:2px;gap:2px;background:var(--bg-elevated)}
.view-toggle button{border:0;background:transparent;color:var(--muted);font:inherit;font-size:12px;font-weight:550;padding:4px 12px;border-radius:6px;cursor:pointer}
.view-toggle button.on{background:var(--accent);color:var(--accent-contrast)}
.arch-canvas{background:var(--bg-sunken);border-radius:12px;padding:14px;min-height:200px;overflow:auto}
.source{margin:0;padding:12px;border-radius:12px;background:var(--bg-sunken);overflow:auto;max-height:480px;font-family:var(--mono);font-size:12px;line-height:1.65;color:var(--text)}
.ann-panel{display:grid;gap:8px}
.ann-panel__toggle{display:flex;justify-content:space-between;align-items:center;gap:10px;width:100%;padding:8px 0;border:0;border-top:1px solid var(--line);background:none;color:var(--text-soft);font:inherit;font-size:13px;font-weight:600;cursor:pointer;text-align:left}
.ann-panel__toggle:hover{color:var(--text)}
.ann-panel__chevron{color:var(--muted);font-size:12px;transition:transform .15s ease}
.ann-panel__chevron.open{transform:rotate(180deg)}
.annotations{display:grid;gap:0}
.annotation{padding:10px 0 10px 12px;border-left:3px solid var(--warn);display:grid;gap:5px}
.annotation + .annotation{border-top:1px solid var(--line)}
.annotation.resolved{border-left-color:var(--line-strong);opacity:.7}
.annotation.kind-proposal{border-left-color:var(--ok)}
.annotation.kind-impl,.annotation.kind-question{border-left-color:var(--progress)}
.annotation.kind-commonality{border-left-color:var(--violet)}
.annotation.kind-accidental,.annotation.kind-drift{border-left-color:var(--bad)}
.annotation__head{display:flex;align-items:baseline;flex-wrap:wrap;gap:4px 10px}
.annotation p{margin:0;font-size:13px;line-height:1.65;color:var(--text)}
.ann-kind{font-size:12px;font-weight:600;color:var(--text-soft)}
.annotation.resolved .ann-kind{color:var(--muted)}
.reply{font-size:12.5px;padding-left:10px;border-left:2px solid var(--line-strong);line-height:1.6;color:var(--text-soft)}

/* repo settings */
.sub-pills{display:inline-flex;flex-wrap:wrap;gap:2px;padding:3px;border-radius:10px;background:var(--bg-sunken);align-self:start;max-width:100%}
.sub-pills button{display:inline-flex;align-items:center;gap:6px;border:0;border-radius:8px;background:transparent;color:var(--muted);font:inherit;font-size:12.5px;font-weight:550;padding:6px 11px;cursor:pointer}
.sub-pills button:hover{color:var(--text)}
.sub-pills button.on{background:var(--bg-elevated);color:var(--text);box-shadow:0 1px 2px rgba(0,0,0,.08)}
.link-form{display:grid;grid-template-columns:1.3fr .8fr 1.4fr auto;gap:8px;align-items:center}
.link-form select,.link-form input{padding:8px 10px}

/* plan */
.layout{display:grid;grid-template-columns:1fr 1fr;gap:22px;align-items:start}
.col{display:grid;gap:12px;min-width:0}
.col:first-child{padding-right:22px;border-right:1px solid var(--line)}
.logs-form{display:grid;gap:10px;max-width:420px}

@media(max-width:800px){
  .sheet{padding:13px;gap:10px}
  .workspace{padding:0}
  .ws-head{padding:12px 13px 8px}
  .ws-tabs{padding:0 13px}
  .pane{padding:13px;gap:11px}
  .layout{grid-template-columns:1fr;gap:14px}
  .col:first-child{padding-right:0;border-right:0;padding-bottom:14px;border-bottom:1px solid var(--line)}
  .services{display:flex;flex-wrap:wrap;gap:8px}.services .line{padding:3px;gap:5px;font-size:12px}
  .diagram{display:none}
  .line{gap:6px}.compose textarea{height:60px}h2{font-size:15px}
  .arch-browser{grid-template-columns:1fr;gap:12px}
  .arch-tree{grid-auto-flow:column;grid-auto-columns:minmax(160px,1fr);overflow-x:auto}
  .link-form{grid-template-columns:1fr}
}
</style>
