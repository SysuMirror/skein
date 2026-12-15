<script lang="ts">
export interface FlowStage {
  key: string;
  label: string;
  value: number;
  sub: string;
  tone: "cyan" | "violet" | "amber" | "ok" | "bad" | "muted";
  to: string;
}
</script>

<script setup lang="ts">
import { useRouter } from "vue-router";
import CountUp from "./CountUp.vue";

defineProps<{
  stages: FlowStage[];
  active: number;
}>();

const router = useRouter();
</script>

<template>
  <nav class="flow" :class="{ 'flow--busy': active > 0 }" aria-label="闭环流水线">
    <div class="flow__rail" aria-hidden="true">
      <i class="flow__comet"></i>
    </div>
    <button
      v-for="(stage, index) in stages"
      :key="stage.key"
      type="button"
      class="stage"
      :class="`stage--${stage.tone}`"
      @click="router.push(stage.to)"
    >
      <span class="stage__idx">{{ String(index + 1).padStart(2, "0") }}</span>
      <span class="stage__label">{{ stage.label }}</span>
      <b class="stage__value"><count-up :value="stage.value" /></b>
      <span class="stage__sub">{{ stage.sub }}</span>
    </button>
  </nav>
</template>

<style scoped>
.flow {
  position: relative;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
  gap: 0;
  min-width: 0;
  overflow: hidden;
  padding: 4px;
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
}

.flow__rail {
  display: none;
}

.flow__comet {
  display: none;
}

.stage {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  min-width: 0;
  padding: 12px 16px 12px 18px;
  background: transparent;
  border: none;
  border-left: 1px solid var(--line);
  color: var(--text);
  text-align: left;
  cursor: pointer;
}

.stage:first-child {
  border-left: none;
}

.stage:not(:last-child)::after {
  content: "";
  position: absolute;
  top: 28px;
  right: 10px;
  width: 6px;
  height: 6px;
  border-top: 1px solid var(--line-strong);
  border-right: 1px solid var(--line-strong);
  transform: rotate(45deg);
  pointer-events: none;
}

.flow--busy .stage:not(:first-child) {
  border-left-color: color-mix(in srgb, var(--accent) 35%, var(--line));
}

.stage:hover,
.stage:focus-visible {
  background: var(--bg-sunken);
}

.stage:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.stage__idx {
  color: var(--accent);
  font-family: var(--mono);
  font-size: 12px;
  font-weight: 500;
  line-height: 1.4;
}

.stage__label {
  color: var(--text);
  font-size: 12.5px;
  font-weight: 500;
  line-height: 1.4;
}

.stage__value {
  color: var(--text);
  font-family: var(--sans);
  font-size: 18px;
  font-weight: 600;
  line-height: 1.2;
  font-variant-numeric: tabular-nums;
}

.stage__value :deep(.mono) {
  color: inherit;
  font-family: var(--sans);
  font-size: inherit;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.stage__sub {
  max-width: 100%;
  overflow: hidden;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.4;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stage--cyan,
.stage--violet,
.stage--amber,
.stage--ok,
.stage--bad,
.stage--muted {
  color: var(--text);
}

@media (prefers-reduced-motion: reduce) {
  .flow__comet {
    animation: none;
  }
}

@media (max-width: 720px) {
  .flow__rail {
    display: none;
  }

  .stage {
    padding: 10px 12px;
  }

  .stage:not(:last-child)::after {
    display: none;
  }
}
</style>
