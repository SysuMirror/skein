<script setup lang="ts">
import { computed } from "vue";
import { statusLabel, statusTone, type StatusTone } from "../labels";

const props = defineProps<{
  status: string;
  label?: string;
  tone?: StatusTone;
}>();

const tone = computed(() => props.tone ?? statusTone(props.status));
const text = computed(() => props.label ?? statusLabel(props.status));
</script>

<template>
  <span class="status-tag" :class="`status-tag--${tone}`">{{ text }}</span>
</template>

<style scoped>
.status-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 500;
  line-height: 1.6;
  white-space: nowrap;
}

.status-tag::before {
  content: "";
  width: 5px;
  height: 5px;
  flex: 0 0 auto;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.9;
}

.status-tag--ok {
  background: var(--ok-soft);
  color: var(--ok);
}

.status-tag--warn {
  background: var(--warn-soft);
  color: var(--warn);
}

.status-tag--bad {
  background: var(--bad-soft);
  color: var(--bad);
}

.status-tag--info {
  background: var(--accent-soft);
  color: var(--accent);
}

.status-tag--neutral {
  background: var(--bg-sunken);
  color: var(--muted);
}
</style>
