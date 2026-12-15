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
    <div class="signal__row">
      <div class="field field--id">
        <span class="field__label">编号</span>
        <span class="field__value mono" :title="shownId">{{ shownId }}</span>
      </div>
      <div
        v-for="field in fields"
        :key="field.label"
        class="field"
        :class="{ 'field--wide': field.wide }"
      >
        <span class="field__label">{{ field.label }}</span>
        <router-link
          v-if="field.to"
          :to="field.to"
          class="field__value field__link"
          :class="{ mono: field.mono }"
          :title="field.mono ? field.value : undefined"
        >
          {{ field.value }}
        </router-link>
        <span
          v-else
          class="field__value"
          :class="{ mono: field.mono }"
          :title="field.mono ? field.value : undefined"
        >
          {{ field.value }}
        </span>
      </div>
    </div>
  </article>
</template>

<style scoped>
.signal {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: start;
  column-gap: 16px;
  row-gap: 8px;
  min-width: 0;
  max-width: 100%;
  padding: 16px 16px 16px 19px;
  border: 1px solid var(--line);
  border-left: 3px solid var(--muted);
  border-radius: 10px;
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.signal--warn {
  border-left-color: var(--warn);
}

.signal--bad {
  border-left-color: var(--bad);
}

.signal--muted {
  border-left-color: var(--muted);
}

.signal__row {
  display: contents;
}

.field {
  display: flex;
  grid-column: 1;
  align-items: baseline;
  gap: 6px;
  min-width: 0;
  max-width: 100%;
}

.field:has(.field__link) {
  grid-column: 2;
  justify-self: end;
}

.field--wide {
  grid-column: 1 / -1;
}

.field__label {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 12px;
  letter-spacing: 0;
}

.field__value {
  min-width: 0;
  overflow: visible;
  color: var(--text);
  font-size: 13px;
  white-space: normal;
  overflow-wrap: anywhere;
  word-break: break-word;
}

.field--id .field__value {
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.45;
}

.field:not(.field--id):not(.field--wide) .field__value:not(.field__link) {
  color: var(--muted);
  font-size: 12px;
}

.mono {
  font-family: var(--mono);
  font-variant-numeric: tabular-nums;
}

.field--wide .field__value {
  color: var(--text);
  font-size: 13px;
  white-space: pre-wrap;
}

.field__link {
  display: inline-flex;
  align-items: center;
  padding: 4px 10px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: var(--bg-elevated);
  color: var(--text);
  font: 500 12px/1.4 var(--sans);
  text-decoration: none;
}

.field__link.mono {
  font-family: var(--mono);
  font-size: 12px;
  font-weight: 500;
}

.field__link:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.field__link:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
</style>
