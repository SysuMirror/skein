<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from "vue";

const props = defineProps<{ source: string; label?: string }>();

const host = ref<HTMLElement | null>(null);
const error = ref("");
const rendering = ref(false);
let counter = 0;
let seq = 0;
let observer: MutationObserver | null = null;

const FONT =
  '"Noto Sans SC", "HarmonyOS Sans SC", "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", system-ui, sans-serif';

function isDark(): boolean {
  return document.documentElement.dataset.theme === "dark";
}

async function draw() {
  const code = (props.source || "").trim();
  const target = host.value;
  if (!target) return;
  if (!code) {
    target.innerHTML = "";
    error.value = "";
    return;
  }
  const current = ++seq;
  const id = `skein-mermaid-${++counter}`;
  rendering.value = true;
  error.value = "";
  try {
    const mermaid = (await import("mermaid")).default;
    const dark = isDark();
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      suppressErrorRendering: true,
      theme: "base",
      fontFamily: FONT,
      themeVariables: dark
        ? {
            darkMode: true,
            background: "#212120",
            primaryColor: "#30302d",
            primaryTextColor: "#f6f4ef",
            primaryBorderColor: "#ff946d",
            lineColor: "#b6b2ab",
            secondaryColor: "#2c2b29",
            secondaryTextColor: "#dedbd4",
            tertiaryColor: "#212120",
            tertiaryTextColor: "#dedbd4",
            noteBkgColor: "#30302d",
            noteTextColor: "#f6f4ef",
            noteBorderColor: "#ff946d",
            fontSize: "13px",
          }
        : {
            darkMode: false,
            background: "#ffffff",
            primaryColor: "#f5f3ef",
            primaryTextColor: "#232220",
            primaryBorderColor: "#b8421b",
            lineColor: "#706c66",
            secondaryColor: "#edeae5",
            secondaryTextColor: "#232220",
            tertiaryColor: "#f8f7f4",
            tertiaryTextColor: "#232220",
            noteBkgColor: "#fff7ed",
            noteTextColor: "#484644",
            noteBorderColor: "#b8421b",
            fontSize: "13px",
          },
    });
    const { svg, bindFunctions } = await mermaid.render(id, code);
    if (current !== seq || !host.value) return;
    host.value.innerHTML = svg;
    bindFunctions?.(host.value);
  } catch (err) {
    if (current !== seq) return;
    target.innerHTML = "";
    const message = err instanceof Error ? err.message : "图谱语法无法解析";
    error.value = message.replace(/^Parse error on line \d+:\s*/i, "语法解析失败：").slice(0, 300);
    document.getElementById(`d${id}`)?.remove();
    document.getElementById(id)?.remove();
  } finally {
    if (current === seq) rendering.value = false;
  }
}

watch(() => props.source, () => void draw());

onMounted(() => {
  void draw();
  observer = new MutationObserver(() => void draw());
  observer.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-theme"],
  });
});

onBeforeUnmount(() => {
  observer?.disconnect();
  observer = null;
  seq += 1;
});
</script>

<template>
  <div class="mermaid-box" :aria-busy="rendering">
    <p v-if="error" class="mermaid-box__error" role="alert">图谱渲染失败：{{ error }}</p>
    <div ref="host" class="mermaid-box__host" role="img" :aria-label="label || '架构图谱'" />
    <p v-if="rendering && !error" class="mermaid-box__loading">渲染图谱中…</p>
  </div>
</template>

<style scoped>
.mermaid-box {
  position: relative;
  min-width: 0;
  overflow-x: auto;
}
.mermaid-box__host {
  display: flex;
  justify-content: center;
  min-width: 0;
}
.mermaid-box__host :deep(svg) {
  max-width: 100%;
  height: auto;
  display: block;
  min-width: 420px;
}
.mermaid-box__loading {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  color: var(--muted);
  font-size: 12px;
  pointer-events: none;
  background: color-mix(in srgb, var(--bg-sunken) 70%, transparent);
}
.mermaid-box__error {
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--bad-soft);
  color: var(--bad);
  font-size: 12.5px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
</style>
