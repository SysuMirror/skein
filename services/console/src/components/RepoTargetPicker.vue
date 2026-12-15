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

.picker__option {
  padding: 9px 12px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 13px/1.4 var(--mono);
  text-align: left;
  cursor: pointer;
}

.picker__option:hover,
.picker__option:focus-visible {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
}

.picker__cancel {
  padding: 6px 12px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 13px/1.4 var(--sans);
  text-align: center;
  cursor: pointer;
}

.picker__cancel:hover,
.picker__cancel:focus-visible {
  border-color: var(--accent);
  color: var(--accent);
}

.picker__option:focus-visible,
.picker__cancel:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.picker__foot {
  display: flex;
  justify-content: flex-end;
}
</style>
