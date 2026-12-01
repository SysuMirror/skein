<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useMessage } from "naive-ui";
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

const store = useConsoleStore();
const message = useMessage();
const connectors = ref<ConnectorRecord[]>([]);
const loading = ref(true);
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

async function rotate(item: ConnectorRecord) {
  if (!window.confirm(`轮换 ${item.name} 的密钥？旧密钥立即失效。`)) return;
  try {
    issued.value = await rotateConnector(item.id);
    message.success("已轮换；新密钥只显示这一次");
    await load();
  } catch (err) {
    message.error(errorText(err));
  }
}

async function revoke(item: ConnectorRecord) {
  if (!window.confirm(`吊销 ${item.name}？该凭证立即失效。`)) return;
  try {
    await revokeConnector(item.id);
    message.success("已吊销");
    await load();
  } catch (err) {
    message.error(errorText(err));
  }
}

async function saveCallback(item: ConnectorRecord) {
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

function formatStamp(ts: number | null): string {
  if (ts == null) return "—";
  const date = new Date(ts * 1000);
  if (Number.isNaN(date.getTime())) return "—";
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

onMounted(() => {
  void load();
});
</script>

<template>
  <section class="connectors">
    <header class="head">
      <div>
        <h2>连接器</h2>
        <p class="muted">
          连接器把任意来源的事件提交成 trigger。每个凭证只能提交自己声明的来源；密钥只显示一次。
        </p>
      </div>
      <button type="button" class="ghost" :disabled="loading" @click="load">
        {{ loading ? "刷新中" : "刷新" }}
      </button>
    </header>

    <ErrorBar v-if="error" :message="error" @retry="load" />

    <section v-if="store.can('connector.manage')" class="panel">
      <h3>签发连接器</h3>
      <div class="form">
        <label>名称<input v-model="form.name" placeholder="inbox" /></label>
        <label>来源<input v-model="form.source" placeholder="webhook / forum / chat" /></label>
        <label>用途<input v-model="form.purpose" placeholder="turns webhook events into tickets" /></label>
        <label>回调 URL<input v-model="form.callback_url" placeholder="https://bot.example.com/hook" /></label>
        <button type="button" class="primary" :disabled="issuing" @click="issue">
          {{ issuing ? "签发中" : "签发" }}
        </button>
      </div>
      <p class="muted small">
        来源写 <span class="mono">*</span> 表示该凭证可提交任意来源；一般连接器只应声明一个来源。
      </p>
    </section>

    <section v-if="issued?.key || issued?.callback_secret" class="panel panel--issued">
      <h3>只显示这一次</h3>
      <dl class="kv">
        <template v-if="issued.key">
          <dt>连接器密钥</dt>
          <dd class="mono key">{{ issued.key }}</dd>
        </template>
        <template v-if="issued.callback_secret">
          <dt>回调签名密钥</dt>
          <dd class="mono key">{{ issued.callback_secret }}</dd>
        </template>
      </dl>
      <p class="muted small">
        放进连接器自己的环境变量，例如 <span class="mono">SKEIN_CONNECTOR_KEY</span>。不要提交进仓库。
      </p>
    </section>

    <section class="panel">
      <h3>已签发 <span class="muted">{{ connectors.length }}</span></h3>
      <div v-if="loading" class="muted pad">读取中…</div>
      <EmptyState v-else-if="!connectors.length" title="还没有连接器" description="签发一个凭证，或从环境文件声明。" />
      <div v-else class="scroll">
        <table class="dense">
          <thead>
            <tr>
              <th>名称</th>
              <th>来源</th>
              <th>用途</th>
              <th>回调</th>
              <th>最近使用</th>
              <th>状态</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in connectors" :key="item.id">
              <td>
                <span class="mono">{{ item.name }}</span>
                <div class="muted tiny">{{ item.created_via }}</div>
              </td>
              <td><span class="mono">{{ item.source }}</span></td>
              <td>{{ item.purpose || "—" }}</td>
              <td>
                <div class="callback">
                  <input v-model="callbackDrafts[item.id]" placeholder="https://…" />
                  <button type="button" class="mini" @click="saveCallback(item)">保存</button>
                </div>
              </td>
              <td class="mono">{{ formatStamp(item.last_used_at) }}</td>
              <td>
                <span :class="item.revoked_at ? 'bad' : 'ok'">
                  {{ item.revoked_at ? "已吊销" : "有效" }}
                </span>
              </td>
              <td class="actions">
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
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="panel">
      <h3>提交一个 trigger</h3>
      <pre class="code">{{ example }}</pre>
      <p class="muted small">
        参考 [docs/connectors.md]：幂等键是 <span class="mono">(source, external_id)</span>；
        同一个 <span class="mono">thread_key</span> 的后续事件会进入同一个工单或同一个 worker。
      </p>
    </section>
  </section>
</template>

<style scoped>
.connectors {
  min-width: 0;
  display: grid;
  gap: 12px;
}

.head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.head h2 {
  margin: 0;
  color: var(--text);
  font-size: 16px;
  letter-spacing: 0.14em;
}

.head p {
  margin: 4px 0 0;
  font-size: 12px;
}

.ghost {
  border: none;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.ghost:hover:not(:disabled) {
  color: var(--accent);
}

.panel {
  padding: 14px;
  border: 1px solid var(--line);
  background: rgba(8, 12, 26, 0.72);
}

.panel h3 {
  margin: 0 0 10px;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  letter-spacing: 0.12em;
}

.panel--issued {
  border-color: rgba(79, 216, 235, 0.5);
  background: rgba(12, 24, 42, 0.85);
}

.form {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 10px;
  align-items: end;
}

.form label {
  display: grid;
  gap: 4px;
  color: var(--muted);
  font-size: 11px;
}

input {
  padding: 7px 8px;
  border: 1px solid var(--line);
  background: rgba(4, 6, 14, 0.8);
  color: var(--text);
  font: inherit;
  font-size: 12px;
}

input:focus {
  outline: none;
  border-color: var(--accent);
}

.primary {
  padding: 8px 14px;
  border: 1px solid var(--accent);
  background: transparent;
  color: var(--accent);
  cursor: pointer;
  font: inherit;
}

.primary:hover:not(:disabled) {
  background: rgba(79, 216, 235, 0.08);
}

.primary:disabled {
  opacity: 0.4;
  cursor: default;
}

.kv {
  display: grid;
  grid-template-columns: 120px 1fr;
  gap: 8px 12px;
  margin: 0;
  font-size: 12px;
}

.kv dt {
  color: var(--dim);
}

.kv dd {
  margin: 0;
  word-break: break-all;
}

.key {
  color: var(--accent);
}

.scroll {
  overflow-x: auto;
}

table.dense {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}

table.dense th,
table.dense td {
  padding: 8px;
  border-bottom: 1px solid var(--line);
  text-align: left;
  vertical-align: top;
}

table.dense th {
  color: var(--dim);
  font-weight: 500;
}

.callback {
  display: flex;
  gap: 6px;
}

.callback input {
  min-width: 180px;
}

.mini {
  padding: 4px 8px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  font: inherit;
  font-size: 11px;
}

.mini:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}

.mini.danger:hover:not(:disabled) {
  border-color: var(--bad);
  color: var(--bad);
}

.mini:disabled {
  opacity: 0.4;
  cursor: default;
}

.actions {
  display: flex;
  gap: 6px;
}

.code {
  margin: 0 0 8px;
  padding: 10px;
  overflow-x: auto;
  border: 1px solid var(--line);
  background: rgba(4, 6, 14, 0.85);
  color: var(--text);
  font-size: 11px;
  white-space: pre;
}

.small {
  margin: 6px 0 0;
  font-size: 11px;
}

.tiny {
  font-size: 10px;
}

.ok {
  color: var(--ok);
}

.bad {
  color: var(--bad);
}

.pad {
  padding: 14px;
}
</style>
