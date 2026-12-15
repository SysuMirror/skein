<script setup lang="ts">
import { computed } from "vue";
import { statusTone } from "../labels";
import StatusTag from "./StatusTag.vue";

const props = defineProps<{
  title: string;
  nodeId: string;
  status: string;
  statusLabel: string;
  statusCode: string;
  host: string;
  repoTargets: string[];
  capacity: string;
  heartbeat: string;
  heartbeatStale: boolean;
  heartbeatTitle: string;
  statusTitle: string;
}>();

const emit = defineEmits<{
  (event: "select", nodeId: string): void;
}>();

const tone = computed(() => statusTone(props.status));

const rawCode = computed(() => props.statusLabel === props.status && props.status !== "neutral");
</script>

<template>
  <article
    class="card"
    :class="`is-${tone}`"
    role="button"
    tabindex="0"
    @click="emit('select', props.nodeId)"
    @keydown.enter.prevent="emit('select', props.nodeId)"
    @keydown.space.prevent="emit('select', props.nodeId)"
  >
    <div class="card__top">
      <h3 class="card__title">{{ title }}</h3>
      <span class="card__status" :title="statusTitle || undefined">
        <StatusTag :class="{ 'is-code': rawCode }" :status="status" :label="statusLabel" />
        <span v-if="statusCode" class="status-code mono">{{ statusCode }}</span>
      </span>
    </div>
    <p v-if="title !== nodeId" class="card__id mono">{{ nodeId }}</p>
    <dl class="meta">
      <dt>主机</dt>
      <dd class="mono meta__fine">{{ host }}</dd>
      <dt>仓库目标</dt>
      <dd>
        <ul v-if="repoTargets.length" class="tags">
          <li v-for="(tag, index) in repoTargets" :key="`${index}-${tag}`" class="tag">
            {{ tag }}
          </li>
        </ul>
        <span v-else class="muted">未声明</span>
      </dd>
      <dt>容量</dt>
      <dd title="max_workers">{{ capacity }}</dd>
      <dt>最近心跳</dt>
      <dd class="mono meta__fine" :class="{ 'is-stale': heartbeatStale }" :title="heartbeatTitle || undefined">
        {{ heartbeat }}
      </dd>
    </dl>
  </article>
</template>

<style scoped>
.card {
  --bar: var(--muted);
  position: relative;
  min-width: 0;
  padding: 16px;
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  border-left: 3px solid var(--bar);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
  cursor: pointer;
}

.card:hover {
  border-color: var(--line-strong);
  border-left-color: var(--bar);
}

.card:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.card.is-ok {
  --bar: var(--ok);
}

.card.is-warn {
  --bar: var(--warn);
}

.card.is-bad {
  --bar: var(--bad);
}

.card.is-info {
  --bar: var(--accent);
}

.card__top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  min-width: 0;
}

.card__title {
  min-width: 0;
  margin: 0;
  overflow-wrap: anywhere;
  color: var(--text);
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.4;
  letter-spacing: 0;
}

.card__status {
  display: inline-flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
  flex: 0 1 auto;
  min-width: 0;
  max-width: 48%;
}

.card__status :deep(.status-tag.is-code) {
  font-family: var(--mono);
  font-size: 12px;
}

.status-code {
  min-width: 0;
  overflow: hidden;
  color: var(--muted);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.card__id {
  margin: 2px 0 0;
  color: var(--muted);
  font-size: 12px;
  overflow-wrap: anywhere;
}

.meta {
  display: grid;
  grid-template-columns: 4.5em minmax(0, 1fr);
  gap: 4px 8px;
  margin: 10px 0 0;
}

.meta dt,
.meta dd {
  min-width: 0;
  margin: 0;
  overflow-wrap: anywhere;
}

.meta dt {
  color: var(--muted);
  font-size: 12px;
  letter-spacing: 0;
}

.meta dd {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.meta__fine {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}

.tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.tag {
  max-width: 100%;
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--text);
  font-size: 12px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}

.is-stale {
  color: var(--warn);
}
</style>
