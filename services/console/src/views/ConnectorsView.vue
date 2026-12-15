<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import { useDialog, useMessage } from "naive-ui";
import {
  fetchConnectors,
  issueConnector,
  revokeConnector,
  rotateConnector,
  updateConnector,
  type ConnectorRecord,
  type IssuedConnector,
} from "../api";
import EmptyState from "../components/EmptyState.vue";
import ErrorBar from "../components/ErrorBar.vue";
import { useConsoleStore } from "../store";
import { formatUnixFull } from "../time";

const store = useConsoleStore();
const dialog = useDialog();
const message = useMessage();
const canManage = computed(() => store.can("connector.manage"));
const connectors = ref<ConnectorRecord[]>([]);
const loading = ref(false);
const error = ref<string | null>(null);
const issuing = ref(false);
const issued = ref<IssuedConnector | null>(null);
const callbackDrafts = ref<Record<string, string>>({});

const form = ref({
  name: "",
  purpose: "",
  source: "webhook",
  callback_url: "",
});

const example = computed(() => {
  const base = window.location.origin;
  return `curl -s -X POST ${base}/api/v1/triggers \\
  -H "Authorization: Bearer $SKEIN_CONNECTOR_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"source":"${form.value.source || "webhook"}","external_id":"event:1001","thread_key":"event:1001","title":"A bug","description":"What happened","mentioned":true}'`;
});

function errorText(err: unknown): string {
  return err instanceof Error && err.message ? err.message : "请求失败";
}

async function load() {
  if (!canManage.value) return;
  loading.value = true;
  error.value = null;
  try {
    const body = await fetchConnectors();
    connectors.value = body.connectors;
    for (const item of connectors.value) {
      callbackDrafts.value[item.id] = item.callback_url;
    }
  } catch (err) {
    error.value = errorText(err);
  } finally {
    loading.value = false;
  }
}

async function copySecret(value: string) {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(value);
      message.success("已复制到剪贴板");
      return;
    }
  } catch {
    // 回退到旧版复制路径
  }
  const textarea = document.createElement("textarea");
  textarea.value = value;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.select();
  try {
    const ok = document.execCommand("copy");
    if (ok) message.success("已复制到剪贴板");
    else message.warning("请手动选中密钥复制");
  } catch {
    message.warning("请手动选中密钥复制");
  } finally {
    document.body.removeChild(textarea);
  }
}

async function issue() {
  const name = form.value.name.trim().toLowerCase();
  if (!name || issuing.value) {
    if (!name) message.warning("请填写连接器名称");
    return;
  }
  issuing.value = true;
  try {
    issued.value = await issueConnector({
      name,
      purpose: form.value.purpose.trim(),
      source: form.value.source.trim() || "*",
      callback_url: form.value.callback_url.trim(),
    });
    form.value.name = "";
    form.value.purpose = "";
    form.value.callback_url = "";
    message.success("已签发；密钥只显示这一次");
    await load();
  } catch (err) {
    message.error(errorText(err));
  } finally {
    issuing.value = false;
  }
}

function rotate(item: ConnectorRecord) {
  dialog.warning({
    title: `轮换 ${item.name} 的密钥？`,
    content: "旧密钥立即失效，新密钥只显示这一次。",
    positiveText: "确认轮换",
    negativeText: "取消",
    showIcon: false,
    onPositiveClick: async () => {
      try {
        issued.value = await rotateConnector(item.id);
        message.success("已轮换；新密钥只显示这一次");
        await load();
      } catch (err) {
        message.error(errorText(err));
      }
    },
  });
}

function revoke(item: ConnectorRecord) {
  dialog.warning({
    title: `吊销 ${item.name}？`,
    content: "该凭证立即失效，无法恢复。",
    positiveText: "确认吊销",
    negativeText: "取消",
    showIcon: false,
    positiveButtonProps: { type: "error" },
    onPositiveClick: async () => {
      try {
        await revokeConnector(item.id);
        message.success("已吊销");
        await load();
      } catch (err) {
        message.error(errorText(err));
      }
    },
  });
}

async function saveCallback(item: ConnectorRecord) {
  if (item.revoked_at != null) return;
  try {
    const result = await updateConnector(item.id, {
      callback_url: (callbackDrafts.value[item.id] || "").trim(),
    });
    issued.value = result.callback_secret ? result : issued.value;
    message.success(result.callback_secret ? "已保存；签名密钥只显示这一次" : "已保存");
    await load();
  } catch (err) {
    message.error(errorText(err));
  }
}

watch(canManage, (allowed) => {
  if (allowed) void load();
});

onMounted(() => {
  if (canManage.value) void load();
});
</script>

<template>
  <section v-if="!canManage" class="connectors">
    <header class="page-head">
      <div class="page-head__lead">
        <h2 class="page__title">连接器</h2>
        <p class="page-sub">当前账号没有管理连接器的权限：查看、签发、轮换与吊销连接器凭证仅对管理员开放。</p>
      </div>
    </header>
  </section>
  <section v-else class="connectors">
    <header class="page-head">
      <div class="page-head__lead">
        <h2 class="page__title">连接器</h2>
        <p class="page-sub">连接器把任意来源的事件提交成 trigger。每个凭证只能提交自己声明的来源；密钥只显示一次。</p>
      </div>
      <div class="page-head__actions">
        <button type="button" class="ghost" :disabled="loading" @click="load">
          {{ loading ? "刷新中" : "刷新" }}
        </button>
      </div>
    </header>

    <ErrorBar v-if="error" :message="error" @retry="load" />

    <section class="pane">
      <header class="pane__head"><h3>签发连接器</h3></header>
      <div class="form">
        <label><span>名称</span><input v-model="form.name" placeholder="inbox" /></label>
        <label><span>来源</span><input v-model="form.source" placeholder="webhook / forum / chat" /></label>
        <label><span>用途</span><input v-model="form.purpose" placeholder="turns webhook events into tickets" /></label>
        <label><span>回调 URL</span><input v-model="form.callback_url" placeholder="https://bot.example.com/hook" /></label>
        <button type="button" class="primary" :disabled="issuing" @click="issue">
          {{ issuing ? "签发中" : "签发" }}
        </button>
      </div>
      <p class="hint">
        来源写 <span class="mono">*</span> 表示该凭证可提交任意来源；一般连接器只应声明一个来源。
      </p>
    </section>

    <section v-if="issued?.key || issued?.callback_secret" class="pane pane--issued">
      <div class="issued__head">
        <h3>只显示这一次</h3>
        <button type="button" class="mini" @click="issued = null">关闭</button>
      </div>
      <dl class="kv">
        <template v-if="issued.key">
          <dt>连接器密钥</dt>
          <dd class="secret-row">
            <span class="mono key">{{ issued.key }}</span>
            <button type="button" class="mini" @click="copySecret(issued.key)">复制</button>
          </dd>
        </template>
        <template v-if="issued.callback_secret">
          <dt>回调签名密钥</dt>
          <dd class="secret-row">
            <span class="mono key">{{ issued.callback_secret }}</span>
            <button type="button" class="mini" @click="copySecret(issued.callback_secret)">复制</button>
          </dd>
        </template>
      </dl>
      <p class="hint">
        放进连接器自己的环境变量，例如 <span class="mono">SKEIN_CONNECTOR_KEY</span>。不要提交进仓库。
      </p>
    </section>

    <div class="split">
      <section class="pane">
        <header class="pane__head">
          <h3>已签发 <span class="muted mono">{{ connectors.length }}</span></h3>
        </header>
        <div v-if="loading" class="pad muted">读取中…</div>
        <EmptyState
          v-else-if="!connectors.length"
          title="还没有连接器"
          description="签发一个凭证，或从环境文件声明。"
        />
        <div v-else class="creds">
          <article v-for="item in connectors" :key="item.id" class="cred">
            <header class="cred__top">
              <span class="cred__name">{{ item.name }}</span>
              <span class="cred__source mono" :title="item.source">{{ item.source }}</span>
              <span class="pill" :class="item.revoked_at ? 'pill--bad' : 'pill--ok'">
                {{ item.revoked_at ? "已吊销" : "有效" }}
              </span>
              <span class="cred__via muted">{{ item.created_via }}</span>
              <span class="cred__actions">
                <button
                  type="button"
                  class="mini"
                  :disabled="item.revoked_at != null"
                  @click="rotate(item)"
                >
                  轮换
                </button>
                <button
                  type="button"
                  class="mini danger"
                  :disabled="item.revoked_at != null"
                  @click="revoke(item)"
                >
                  吊销
                </button>
              </span>
            </header>
            <p class="cred__purpose">{{ item.purpose || "—" }}</p>
            <div class="cred__callback">
              <span class="muted">回调</span>
              <input
                v-model="callbackDrafts[item.id]"
                placeholder="https://…"
                :disabled="item.revoked_at != null"
              />
              <button
                type="button"
                class="mini"
                :disabled="item.revoked_at != null"
                @click="saveCallback(item)"
              >
                保存
              </button>
            </div>
            <p class="cred__used">
              <span class="muted">最近使用</span>
              <span class="mono">{{ formatUnixFull(item.last_used_at, "—", { precision: "minutes", allowNonPositive: true }) }}</span>
            </p>
          </article>
        </div>
      </section>

      <aside class="pane pane--docs">
        <header class="pane__head"><h3>提交一个 trigger</h3></header>
        <pre class="code">{{ example }}</pre>
        <p class="hint">
          参考仓库连接器文档 <span class="mono">docs/connectors.md</span>：幂等键是
          <span class="mono">(source, external_id)</span>；同一个 <span class="mono">thread_key</span>
          的后续事件会进入同一个工单或同一个 worker。
        </p>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.connectors {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.page-head__lead {
  min-width: 0;
}

.page__title {
  margin: 0;
  color: var(--text);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.35;
}

.page-sub {
  margin: 4px 0 0;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.ghost {
  flex: 0 0 auto;
  padding: 6px 12px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 13px/1.4 var(--sans);
  white-space: nowrap;
  cursor: pointer;
}

.ghost:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.ghost:disabled {
  opacity: 0.45;
  cursor: default;
}

.pane {
  min-width: 0;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--bg-elevated);
}

.pane__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 10px;
}

.pane__head h3 {
  margin: 0;
  color: var(--text);
  font-size: 13.5px;
  font-weight: 600;
}

.pane__head .muted {
  font-size: 11.5px;
  font-weight: 400;
}

.pane--issued {
  border-color: color-mix(in srgb, var(--warn) 45%, var(--line));
  background: var(--warn-soft);
}

.issued__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}

.issued__head h3 {
  margin: 0;
  color: var(--text);
  font-size: 13.5px;
  font-weight: 600;
}

.split {
  display: grid;
  grid-template-columns: minmax(0, 1.2fr) minmax(300px, 0.8fr);
  gap: 12px;
  align-items: start;
}

@media (max-width: 980px) {
  .split {
    grid-template-columns: minmax(0, 1fr);
  }
}

.form {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 10px;
  align-items: end;
}

.form label {
  display: grid;
  gap: 4px;
  color: var(--muted);
  font-size: 12px;
  min-width: 0;
}

input {
  width: 100%;
  min-width: 0;
  padding: 6px 9px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 13px/1.5 var(--sans);
}

input::placeholder {
  color: var(--muted);
}

input:focus-visible {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

input:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.primary {
  padding: 6px 16px;
  border: 1px solid var(--accent);
  border-radius: var(--radius-sm);
  background: var(--accent);
  color: #fff;
  font: 500 13px/1.4 var(--sans);
  cursor: pointer;
}

.primary:hover:not(:disabled) {
  border-color: var(--accent-hover);
  background: var(--accent-hover);
}

.primary:disabled {
  opacity: 0.45;
  cursor: default;
}

.form .primary {
  justify-self: start;
}

.kv {
  display: grid;
  grid-template-columns: 96px minmax(0, 1fr);
  gap: 6px 12px;
  margin: 0 0 8px;
  font-size: 13px;
}

.kv dt {
  color: var(--muted);
  font-size: 12px;
}

.kv dd {
  margin: 0;
  color: var(--text);
  font-size: 13px;
  min-width: 0;
}

.secret-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.key {
  color: var(--text);
  font-family: var(--mono);
  font-size: 12px;
  overflow-wrap: anywhere;
}

.pad {
  padding: 14px 0;
  margin: 0;
  font-size: 13px;
}

.connectors :deep(.empty) {
  padding: 24px 12px;
  text-align: center;
}

.creds {
  display: flex;
  flex-direction: column;
}

.cred {
  display: grid;
  gap: 6px;
  padding: 10px 0;
  border-top: 1px solid var(--line);
}

.cred:first-child {
  border-top: none;
  padding-top: 2px;
}

.cred__top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 10px;
  min-width: 0;
}

.cred__name {
  color: var(--text);
  font-size: 13.5px;
  font-weight: 600;
}

.cred__source {
  color: var(--muted);
  font-size: 12px;
}

.cred__via {
  font-size: 11.5px;
}

.cred__actions {
  margin-left: auto;
  display: flex;
  gap: 6px;
}

.cred__purpose {
  margin: 0;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.55;
}

.cred__callback {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  color: var(--muted);
  font-size: 12px;
}

.cred__callback input {
  flex: 1 1 180px;
  width: auto;
  font-family: var(--mono);
  font-size: 12px;
}

.cred__used {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}

.cred__used .mono {
  font-size: 12px;
}

.mini {
  padding: 4px 10px;
  border: 1px solid var(--line-strong);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 12px/1.4 var(--sans);
  cursor: pointer;
}

.mini:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.mini.danger {
  border-color: color-mix(in srgb, var(--bad) 35%, var(--line));
  color: var(--bad);
  font-weight: 600;
}

.mini.danger:hover:not(:disabled) {
  border-color: var(--bad);
  background: var(--bad-soft);
  color: var(--bad);
}

.mini:disabled {
  opacity: 0.45;
  cursor: default;
}

.code {
  margin: 0 0 8px;
  padding: 9px 10px;
  max-height: 280px;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--bg-sunken);
  color: var(--text);
  font-family: var(--mono);
  font-size: 11.5px;
  line-height: 1.55;
  white-space: pre;
}

.hint {
  margin: 8px 0 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 11.5px;
  line-height: 1.6;
  white-space: nowrap;
}

.pill::before {
  content: "";
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.85;
}

.pill--ok {
  background: var(--ok-soft);
  color: var(--ok);
}

.pill--bad {
  background: var(--bad-soft);
  color: var(--bad);
}

.muted {
  color: var(--muted);
}

.mono {
  font-family: var(--mono);
}
</style>
