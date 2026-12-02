<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { NModal } from "naive-ui";

const props = defineProps<{
  show: boolean;
  ticketCode?: string;
  targets: string[];
}>();

const emit = defineEmits<{
  select: [target: string];
  close: [];
}>();

const optionsRef = ref<HTMLElement | null>(null);

const title = computed(() =>
  props.ticketCode ? `把 ${props.ticketCode} 派到哪个仓库？` : "选择仓库目标",
);

function onUpdateShow(value: boolean) {
  if (!value) emit("close");
}

watch(
  () => props.show,
  async (open) => {
    if (!open) return;
    await nextTick();
    optionsRef.value?.querySelector<HTMLButtonElement>("button")?.focus();
  },
);
</script>

<template>
  <n-modal
    :show="show"
    preset="card"
    :title="title"
    :style="{ width: 'min(420px, 92vw)' }"
    :mask-closable="true"
    :close-on-esc="true"
    @update:show="onUpdateShow"
  >
    <div ref="optionsRef" class="picker__options" role="group" aria-label="仓库目标列表">
      <button
        v-for="target in targets"
        :key="target"
        type="button"
        class="picker__option mono"
        @click="emit('select', target)"
      >
        {{ target }}
      </button>
    </div>
    <template #footer>
      <div class="picker__foot">
        <button type="button" class="picker__cancel" @click="emit('close')">取消</button>
      </div>
    </template>
  </n-modal>
</template>

<style scoped>
.picker__options {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.picker__option,
.picker__cancel {
  padding: 9px 11px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}

.picker__option:hover,
.picker__option:focus-visible,
.picker__cancel:hover,
.picker__cancel:focus-visible {
  border-color: var(--cyan);
  color: var(--cyan);
}

.picker__option:focus-visible,
.picker__cancel:focus-visible {
  outline: 1px solid var(--cyan);
  outline-offset: 2px;
}

.picker__foot {
  display: flex;
  justify-content: flex-end;
}

.picker__cancel {
  color: var(--muted);
}
</style>
