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
  <span class="status-tag" :class="`status-tag--${tone}`">
    <span class="status-tag__dot" aria-hidden="true"></span>{{ text }}
  </span>
</template>

<style scoped>
.status-tag {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  padding: 2px 9px;
  border-radius: 999px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 620;
  line-height: 1.55;
  white-space: nowrap;
}

.status-tag__dot {
  width: 6px;
  height: 6px;
  flex: 0 0 auto;
  border-radius: 50%;
  background: currentColor;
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
  background: color-mix(in srgb, var(--progress) 10%, transparent);
  color: var(--progress);
}

.status-tag--neutral {
  background: var(--bg-sunken);
  color: var(--muted);
}
</style>
