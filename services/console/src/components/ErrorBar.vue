<script setup lang="ts">
defineProps<{ message: string }>();
const emit = defineEmits<{
  (event: "retry"): void;
}>();
</script>

<template>
  <div class="error-bar" role="alert">
    <span class="error-bar__text">{{ message }}</span>
    <button type="button" class="error-bar__retry" @click="emit('retry')">重试</button>
  </div>
</template>

<style scoped>
.error-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
  max-width: 100%;
  margin-bottom: 12px;
  padding: 8px 12px;
  background: var(--bad-soft);
  border: 1px solid color-mix(in srgb, var(--bad) 30%, transparent);
  border-radius: 8px;
  color: var(--bad);
}

.error-bar__text {
  flex: 1 1 auto;
  min-width: 0;
  overflow-wrap: anywhere;
  color: var(--bad);
  font-size: 13px;
}

.error-bar__retry {
  flex: 0 0 auto;
  padding: 0;
  background: transparent;
  border: none;
  color: var(--accent);
  font-size: 12px;
  cursor: pointer;
}

.error-bar__retry:hover,
.error-bar__retry:focus-visible {
  text-decoration: underline;
}
</style>
