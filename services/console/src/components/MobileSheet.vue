<script setup lang="ts">
import { onMounted, ref } from "vue";
import Icon from "./Icon.vue";

defineProps<{ title: string }>();
defineEmits<{ close: [] }>();
const sheet = ref<HTMLDialogElement | null>(null);
onMounted(() => sheet.value?.showModal());
</script>

<template>
  <Teleport to="body">
    <dialog ref="sheet" :aria-label="title" @cancel.prevent="$emit('close')" @click.self="$emit('close')">
      <div>
        <header>
          <strong>{{ title }}</strong>
          <button type="button" class="icon-btn" aria-label="关闭面板" @click="$emit('close')"><Icon name="close" /></button>
        </header>
        <section><slot /></section>
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
dialog {
  position: fixed; inset: auto 0 0; margin: 0; padding: 0; width: 100%; max-width: none;
  border: none; border-radius: 20px 20px 0 0; color: var(--text); background: var(--bg-elevated);
}
dialog::backdrop { background: #15141366; }
dialog > div { display: flex; flex-direction: column; max-height: 88dvh; }
header { display: flex; align-items: center; justify-content: space-between; padding: 6px 12px 6px 18px; font-size: 17px; border-bottom: 1px solid var(--line); }
header button { width: 44px; height: 44px; }
section { padding: 14px 16px calc(18px + env(safe-area-inset-bottom)); overflow: auto; overscroll-behavior: contain; }
@media (min-width: 801px) {
  dialog { inset: 0; margin: auto; max-width: 390px; border-radius: 16px; box-shadow: 0 12px 48px #0002; }
}
@media (prefers-reduced-motion: no-preference) {
  dialog[open] { animation: slide .18s ease-out; }
  @keyframes slide { from { transform: translateY(40px); opacity: .6; } }
}
</style>
