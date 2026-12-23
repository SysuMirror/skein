<script setup lang="ts">
import type { AgentState } from "../coreApi";

defineProps<{ state: AgentState | null }>();
</script>

<template>
  <div v-if="state" class="state-bar" aria-label="超级代理核心状态">
    <span class="state-bar__chip state-bar__chip--loop">
      <span class="state-bar__dot" :class="{ off: !state.running }" aria-hidden="true"></span>
      {{ state.running ? "在线" : "未运行" }}
    </span>
    <span v-if="state.model" class="state-bar__chip">
      模型 <b class="mono">{{ state.model }}</b>
    </span>
    <span class="state-bar__chip">
      执行器 <b class="mono">{{ state.driver || "未配置" }}</b>
    </span>
    <span class="state-bar__chip" :class="{ 'is-warn': state.workers > 0 }">
      员工在跑 <b class="mono">{{ state.workers }}</b>
    </span>
    <span class="state-bar__chip">
      排队事件 <b class="mono">{{ state.pending_events }}</b>
    </span>
    <span v-if="state.failed_events > 0" class="state-bar__chip is-warn">
      失败事件 <b class="mono">{{ state.failed_events }}</b>
    </span>
    <span class="state-bar__chip" :class="{ 'is-warn': state.open_reports > 0 }">
      待决定 <b class="mono">{{ state.open_reports }}</b>
    </span>
  </div>
</template>

<style scoped>
.state-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.state-bar__chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 9px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--bg-elevated);
  color: var(--muted);
  font-size: 12px;
  line-height: 1.55;
  white-space: nowrap;
}

.state-bar__chip b {
  color: var(--text);
  font-weight: 600;
}

.state-bar__chip.is-warn {
  border-color: color-mix(in srgb, var(--warn) 38%, transparent);
  background: var(--warn-soft);
  color: var(--warn);
}

.state-bar__chip.is-warn b {
  color: var(--warn);
}

.state-bar__chip--loop {
  color: var(--text);
}

.state-bar__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ok);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--ok) 20%, transparent);
}

.state-bar__dot.off {
  background: var(--warn);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--warn) 20%, transparent);
}
</style>
