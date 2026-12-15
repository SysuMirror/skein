<script setup lang="ts">
import { computed } from "vue";

interface SignalField {
  label: string;
  value: string;
  mono: boolean;
  wide?: boolean;
  to?: string;
}

const props = defineProps<{
  id: string;
  tone: "bad" | "warn" | "muted";
  fields: SignalField[];
}>();

const shownId = computed(() => (props.id.trim() ? props.id : "—"));
</script>

<template>
  <article class="signal" :class="`signal--${tone}`">
    <span class="signal__id mono" :title="shownId">{{ shownId }}</span>
    <template v-for="field in fields" :key="field.label">
      <span v-if="field.wide" class="field field--wide">
        <span class="field__label">{{ field.label }}</span>
        <span class="field__value">{{ field.value }}</span>
      </span>
      <span v-else class="field">
        <span class="field__label">{{ field.label }}</span>
        <router-link
          v-if="field.to"
          :to="field.to"
          class="field__value field__link"
          :class="{ mono: field.mono }"
          :title="field.mono ? field.value : undefined"
        >{{ field.value }}</router-link>
        <span
          v-else
          class="field__value"
          :class="{ mono: field.mono }"
          :title="field.mono ? field.value : undefined"
        >{{ field.value }}</span>
      </span>
    </template>
  </article>
</template>

<style scoped>
.signal {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 18px;
  padding: 9px 14px;
  border-top: 1px solid var(--line);
  min-width: 0;
}

.signal__id {
  flex: 0 1 auto;
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--muted);
  font-size: 11.5px;
}

.field {
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
  min-width: 0;
  max-width: 100%;
}

.field--wide {
  flex: 1 1 100%;
}

.field__label {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 11.5px;
}

.field__value {
  min-width: 0;
  color: var(--text);
  font-size: 12.5px;
  overflow-wrap: anywhere;
}

.field--wide .field__value {
  white-space: pre-wrap;
}

.mono {
  font-family: var(--mono);
  font-variant-numeric: tabular-nums;
}

.field__link {
  color: var(--accent);
  text-decoration: none;
}

.field__link:hover,
.field__link:focus-visible {
  text-decoration: underline;
}
</style>
