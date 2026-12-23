<script setup lang="ts">
import Icon from "./Icon.vue";
defineProps<{
  title: string;
  description?: string;
}>();
</script>

<template>
  <div class="empty">
    <div class="empty__mark" aria-hidden="true">
      <slot name="icon">
        <Icon name="inbox" :size="22" />
      </slot>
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
  justify-content: center;
  padding: 40px 20px;
  text-align: center;
}

.empty__mark {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 46px;
  height: 46px;
  margin-bottom: 12px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--bg-sunken);
  color: var(--muted);
}

.empty__title {
  margin: 0;
  color: var(--text);
  font-size: 14.5px;
  font-weight: 650;
}

.empty__desc {
  margin: 6px 0 0;
  max-width: 440px;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.7;
}

.empty__actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin-top: 16px;
}
</style>
