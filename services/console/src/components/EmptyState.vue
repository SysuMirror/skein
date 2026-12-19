<script setup lang="ts">
defineProps<{
  title: string;
  description?: string;
}>();
</script>

<template>
  <div class="empty">
    <div class="empty__mark" aria-hidden="true">
      <slot name="icon" />
    </div>
    <p class="empty__title">{{ title }}</p>
    <p v-if="description" class="empty__desc">{{ description }}</p>
    <div v-if="$slots.default" class="empty__actions"><slot /></div>
  </div>
</template>

<style scoped>
.empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 34px 20px;
  text-align: center;
}

.empty__mark {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 40px;
  height: 40px;
  margin-bottom: 10px;
  border-radius: 12px;
  background: var(--bg-sunken);
  color: var(--muted);
}

.empty__mark:empty {
  display: none;
}

.empty__title {
  margin: 0;
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
}

.empty__desc {
  margin: 6px 0 0;
  max-width: 420px;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.65;
}

.empty__actions {
  display: flex;
  gap: 8px;
  margin-top: 14px;
}
</style>
