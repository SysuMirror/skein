<script setup lang="ts">
defineProps<{ message: string }>();
const emit = defineEmits<{
  (event: "retry"): void;
}>();
</script>

<template>
  <div class="error-bar" role="alert">
    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true">
      <circle cx="8" cy="8" r="6" />
      <path d="M8 4.8v3.6M8 11v.1" />
    </svg>
    <span class="error-bar__text">{{ message }}</span>
    <button type="button" class="error-bar__retry" @click="emit('retry')">重试</button>
  </div>
</template>

<style scoped>
.error-bar {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
  max-width: 100%;
  margin-bottom: 12px;
  padding: 9px 12px;
  background: var(--bad-soft);
  border: 1px solid color-mix(in srgb, var(--bad) 28%, transparent);
  border-radius: var(--radius-sm);
  color: var(--bad);
}

.error-bar svg {
  flex: 0 0 auto;
}

.error-bar__text {
  flex: 1 1 auto;
  min-width: 0;
  overflow-wrap: anywhere;
  color: var(--bad);
  font-size: 12.5px;
}

.error-bar__retry {
  flex: 0 0 auto;
  padding: 2px 8px;
  border: 1px solid color-mix(in srgb, var(--bad) 30%, transparent);
  border-radius: 7px;
  background: transparent;
  color: var(--bad);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}

.error-bar__retry:hover {
  background: color-mix(in srgb, var(--bad) 12%, transparent);
}
</style>
