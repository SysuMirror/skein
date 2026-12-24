<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { controlPath, request } from "../api";
import { useConsoleStore } from "../store";
import Icon from "../components/Icon.vue";

type Mode = "inspect" | "frontend" | "stack";
type Connection = { id: string; title: string; modes: Mode[]; logs: boolean; credential: boolean };
type Plan = {
  id: string; revision: number; summary: string; mode: Mode; connection: string; sha: string;
  result?: { ok: boolean; at: number; checks: Record<string, boolean>; actual_sha?: string; expires_at?: number; url?: string };
};
type Project = {
  id: string; repository: string; title: string; branch: string; sha: string; runtime: string;
  connections: Connection[]; services: { path: string; stack: string[]; suggestions?: string[] }[]; draft?: Plan; history: Plan[];
};
type Sandbox = { work: string; title: string; state: string; sha: string; expires?: number };
const store = useConsoleStore();
const projects = ref<Project[]>([]);
const current = ref<Project>();
const connection = ref("");
const selected = computed(() => current.value?.connections.find(c => c.id === connection.value));
const form = ref({ title: "", repository: "", branch: "develop" });
const showImport = ref(false);
const tab = ref(0);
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
const logConnection = computed(() => current.value?.connections.find(c => c.id === (saved.value || draft.value)?.connection));
const labels = { inspect: "只读检查", frontend: "前端联调", stack: "整套验收" };
const examples = { inspect: "只核对版本，不部署", frontend: "只跑前端，接测试后端", stack: "前后端一起跑，数据隔离" };
const facts: Record<string, string> = {
  revision: "运行版本", readonly: "只读限制", isolated: "隔离环境", frontend: "前端", backend: "接口",
  lines: "采样行数", errors: "错误", warnings: "警告", healthy: "运行中", unavailable: "不可用",
};
const previewPath = (path: string) => path.startsWith("/") ? controlPath(path) : path;
const endpoint = () => "/internal/hub/" + current.value!.id;
const post = <T,>(url: string, args: object) => request<T>(url, { method: "POST", body: JSON.stringify(args) });
async function run(title: string, fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = title;
  error.value = "";
  try { await fn(); } catch (e) { error.value = e instanceof Error ? e.message : "操作失败，请刷新重试"; }
  finally { busy.value = ""; }
}
function select(p: Project) {
  current.value = p;
  tab.value = 0;
  error.value = prompt.value = previous.value = password.value = "";
  boxes.value = [];
  logs.value = undefined;
  connection.value = (p.draft || p.history.slice(-1)[0])?.connection || p.connections[0]?.id || "";
  showImport.value = false;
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
function onboard() {
  return run("只读扫描目录", async () => {
    const p = await post<Project>("/internal/hub/import", form.value);
    projects.value.push(p); select(p);
    form.value = { title: "", repository: "", branch: "develop" };
  });
}
function change(action: string, args: object) {
  const text = prompt.value;
  return run(action === "plan" ? "生成草稿" : action === "trial" ? "节点试跑中" : "核对版本并保存", async () => {
    const p = await post<Project>(endpoint() + "/" + action, args);
    const old = previous.value;
    projects.value = projects.value.map(o => o.id === p.id ? p : o);
    select(p);
    previous.value = action === "plan" ? text : old;
    if (action === "apply") await store.refresh();
  });
}
function propose(example = "") {
  if (example) prompt.value = example;
  const message = prompt.value.trim();
  if (!message) return;
  if (/日志|异常|报错/.test(message)) { prompt.value = ""; void show(2); return; }
  void change("plan", { message, connection: connection.value });
}
function show(i: number) {
  tab.value = i; error.value = ""; password.value = "";
  if (i === 1) return run("查询预览", async () => {
    boxes.value = (await request<{ items: Sandbox[] }>(endpoint() + "/sandboxes")).items;
  });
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
  url.searchParams.set("project", current.value!.runtime);
  url.hash = path; location.assign(url.href);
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
        <p>先读取目录和分支版本。扫描不会运行仓库脚本，也不会推送代码。</p>
        <label>项目名称<input v-model.trim="form.title" maxlength="60" placeholder="团队使用的名字" required /></label>
        <label>仓库<input v-model.trim="form.repository" placeholder="组织/仓库名" required /></label>
        <label>测试分支<input v-model.trim="form.branch" required /></label>
        <button class="btn btn--primary" type="submit">扫描并导入</button>
      </form>
      <template v-else-if="current">
        <div class="line spread wrap">
          <div class="line wrap">
            <select aria-label="当前项目" :value="current.id" @change="select(projects.find(p => p.id === ($event.target as HTMLSelectElement).value)!)">
              <option v-for="p in projects" :key="p.id" :value="p.id">{{ p.title }}</option>
            </select>
            <span class="meta">{{ current.repository }} · {{ current.branch }} · {{ current.sha.slice(0,8) }}</span>
          </div>
          <button v-if="current.runtime" class="btn" @click="jump('/chat')">进入项目对话 →</button>
        </div>
        <nav><button v-for="(name,i) in ['联调方案','验收沙箱','节点日志','配置历史']" :key="i" :class="{on: tab===i}" @click="show(i)">{{ name }}</button></nav>
        <div v-if="tab===0" class="layout">
          <article class="sheet">
            <div class="line spread"><h2>服务连接</h2><small>{{ saved ? '已保存 v'+saved.revision : '尚未启用' }}</small></div>
            <div class="services">
              <div v-for="s in current.services" :key="s.path" class="line"><Icon name="folder" :size="19" />
                <strong>{{ s.path === '.' ? '仓库根目录' : s.path }}</strong><span class="meta">{{ s.stack.join(' · ') }}<template v-if="s.suggestions?.length"><br>启动建议 · {{ s.suggestions.join(' / ') }}</template></span></div>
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
            <div class="meta" v-if="saved">当前默认 · {{ labels[saved.mode] }} {{ current.runtime ? ' · 已连接执行器' : ' · 未启用代码写入' }}</div>
          </article>
          <article class="sheet">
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
              <button v-if="logConnection?.logs" class="chip" @click="show(2)">查日志</button></div>
            <form @submit.prevent="propose()" class="compose">
              <textarea v-model="prompt" aria-label="配置需求" maxlength="600" rows="3" placeholder="例如，只跑前端，连接测试后端"></textarea>
              <div class="line spread"><small>不要在对话中输入密钥</small><button class="btn btn--primary" :disabled="!prompt.trim()">生成方案</button></div>
            </form>
          </article>
        </div>        <article v-else-if="tab===1" class="sheet">
          <h2>当前验收环境</h2>
          <p v-if="!boxes.length">{{ current.runtime ? '当前没有待验收的提交。' : '此项目尚未启用开发执行器。' }}</p>
          <div v-for="b in boxes" :key="b.work" class="line spread wrap">
            <div>{{ b.title }}<p>{{ b.sha.slice(0,8) }} · {{ b.state==='ready'?'可以验收':'查看检查详情' }} {{ b.expires ? ' · '+new Date(b.expires*1000).toLocaleString()+' 回收' : '' }}</p></div>
            <button class="btn" @click="jump('/works/'+b.work)">进入任务</button>
          </div>
        </article>
        <article v-else-if="tab===2" class="sheet intake">
          <h2>节点日志</h2>
          <p v-if="!logConnection?.logs">请先选择支持日志查询的授权连接并生成方案。</p>
          <template v-else>
            <p>{{ logConnection.title }} · 仅返回最近样本的统计信息，原始内容留在节点。</p>
            <form @submit.prevent="query" autocomplete="off">
              <label v-if="logConnection.credential">一次性连接密码<input type="password" autocomplete="new-password" v-model="password" maxlength="512" required /></label>
              <button class="btn" type="submit">查询日志摘要</button>
            </form>
            <div v-if="logs" class="result"><div v-for="(v,k) in logs" :key="k" class="line spread"><span>{{facts[k]}}</span><b>{{v}}</b></div></div>
          </template>
        </article>
        <article v-else class="sheet">
          <h2>配置历史</h2><p v-if="!saved">还没有已保存的方案。</p>
          <div v-for="v in [...current.history].reverse()" :key="v.id" class="line spread wrap">
            <span>v{{v.revision}} · {{labels[v.mode]}} · {{v.sha.slice(0,8)}} · {{current.connections.find(c=>c.id===v.connection)?.title}}</span>
            <button class="btn" @click="change('plan',{restore:v.revision})">恢复到草稿</button>
          </div>
        </article>
      </template>
    </fieldset>
  </section>
</template>

<style scoped>
.hub{max-width:1100px;margin:auto;padding-bottom:32px;color:var(--text)}
fieldset{margin:0;padding:0;min-width:0;border:0}
.line,nav{display:flex;align-items:center;gap:10px}
.wrap{flex-wrap:wrap}.spread{justify-content:space-between}header{margin-bottom:20px}
nav{border-bottom:1px solid var(--line-strong);margin:15px 0 18px;gap:24px}
nav button{padding:10px 0;border:0;border-bottom:2px solid transparent;color:var(--muted);background:none}
nav .on{color:var(--accent);border-color:currentColor}
.layout{display:grid;grid-template-columns:1fr 1fr;gap:18px;align-items:start}
.sheet{background:var(--bg-elevated);border:1px solid var(--line-strong);border-radius:15px;padding:20px;min-width:0;display:grid;gap:15px;overflow-wrap:anywhere}
h2,p{margin:0}h2{font-size:17px}p{color:var(--text-soft);line-height:1.7}
small,.meta{font-size:12px;color:var(--muted);overflow-wrap:anywhere}
.intake{max-width:580px;margin:auto}
input,select,textarea{display:block;width:100%;padding:10px;border:1px solid var(--line-strong);border-radius:9px;color:inherit;background:var(--bg-elevated);font:inherit;min-width:0}
label input,label select{margin:6px 0}.line select{width:auto;max-width:100%;font-weight:600}
.compose{border:1px solid var(--line-strong);padding:11px;border-radius:12px}
.compose textarea{border:0;padding:4px;resize:vertical}
.result,.notice,.bubble,.diagram{background:var(--bg-sunken);padding:13px;border-radius:10px;line-height:1.8}
.diagram{font-size:13px}.diagram div{display:flex;align-items:center;justify-content:center;gap:6px;margin:14px 0 5px}
.diagram span,.chip{background:var(--bg-elevated);border:1px solid var(--line-strong);border-radius:8px;padding:6px 9px;color:var(--text)}
.chip{font-size:13px}.chip:hover{color:var(--accent)}.notice{margin-bottom:12px}
.services .line{border-bottom:1px solid var(--line);padding:11px 0;flex-wrap:wrap}
.good{color:var(--ok)}.bad{color:var(--bad)}.bubble{margin-left:12%;background:var(--accent-soft)}
@media(max-width:800px){.layout{grid-template-columns:1fr;gap:9px}.sheet{padding:13px;gap:10px}nav{gap:0;justify-content:space-between;margin:8px 0 12px}nav button{font-size:13px}.services{display:flex;flex-wrap:wrap;gap:8px}.services .line{padding:3px;gap:5px;font-size:12px}.diagram{display:none}header{margin-bottom:12px}.line{gap:6px}.compose textarea{height:60px}.layout .sheet:first-child h2{font-size:15px}}
</style>
