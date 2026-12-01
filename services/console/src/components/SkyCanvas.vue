<script setup lang="ts">
// 星野 + 程序雁群 V 形编队。落地页横穿，传入 landing=false 时改为上方巡航。
import { onBeforeUnmount, onMounted, ref } from "vue";

const props = withDefaults(
  defineProps<{
    landing?: boolean;
  }>(),
  { landing: true },
);

interface Star {
  x: number;
  y: number;
  r: number;
  p: number;
  s: number;
}

interface Bird {
  ox: number;
  oy: number;
  s: number;
  p: number;
}

const canvasRef = ref<HTMLCanvasElement | null>(null);
let ctx: CanvasRenderingContext2D | null = null;
let raf = 0;
let width = 0;
let height = 0;
let stars: Star[] = [];
const t0 = performance.now();

const flock: Bird[] = [
  { ox: 0, oy: 0, s: 1.3, p: 0 },
  ...Array.from({ length: 8 }, (_, i): Bird => {
    const side = i % 2 ? 1 : -1;
    const rank = Math.floor(i / 2) + 1;
    return {
      ox: -rank * 28 - (i % 2 ? 2 : 0),
      oy: side * rank * 18,
      s: 1.02 - rank * 0.05,
      p: Math.random() * 6.28,
    };
  }),
];

function resize() {
  const canvas = canvasRef.value;
  if (!canvas) return;
  const ratio = window.devicePixelRatio || 1;
  width = canvas.width = window.innerWidth * ratio;
  height = canvas.height = window.innerHeight * ratio;
  canvas.style.width = `${window.innerWidth}px`;
  canvas.style.height = `${window.innerHeight}px`;
  stars = Array.from({ length: 150 }, () => ({
    x: Math.random() * width,
    y: Math.random() * height,
    r: Math.random() * 1.4 + 0.3,
    p: Math.random() * 6.28,
    s: 0.5 + Math.random() * 1.5,
  }));
}

function goose(
  context: CanvasRenderingContext2D,
  x: number,
  y: number,
  ang: number,
  flap: number,
  size: number,
  alpha: number,
  hue: string,
) {
  const ratio = window.devicePixelRatio || 1;
  const lift = Math.sin(flap) * 3.1;
  const tip = 9.5;
  context.save();
  context.translate(x, y);
  context.rotate(ang);
  context.scale(size * ratio, size * ratio);
  context.globalAlpha = alpha;
  context.strokeStyle = hue;
  context.fillStyle = hue;
  context.lineWidth = 1.25;
  context.lineCap = "round";
  context.lineJoin = "round";
  context.shadowColor = hue;
  context.shadowBlur = 7;

  context.beginPath();
  context.moveTo(-tip, 1.3 + lift * 0.2);
  context.quadraticCurveTo(-tip * 0.42, -4.1 - lift, 0, -0.2);
  context.quadraticCurveTo(tip * 0.42, -4.1 - lift, tip, 1.3 + lift * 0.2);
  context.stroke();

  context.beginPath();
  context.moveTo(-1.0, -0.1);
  context.quadraticCurveTo(1.4, -1.7, 3.6, -1.05);
  context.stroke();
  context.beginPath();
  context.arc(3.65, -1.05, 0.62, 0, 6.28);
  context.fill();

  context.restore();
}

function draw(now: number) {
  const context = ctx;
  if (!context) return;
  const t = (now - t0) / 1000;
  context.clearRect(0, 0, width, height);
  const ratio = window.devicePixelRatio || 1;
  for (const star of stars) {
    context.globalAlpha = 0.25 + 0.5 * Math.abs(Math.sin(t * star.s + star.p));
    context.fillStyle = "#9fb4ff";
    context.beginPath();
    context.arc(star.x, star.y, star.r * ratio, 0, 6.28);
    context.fill();
  }
  context.globalAlpha = 1;
  const landing = props.landing;
  let lx: number;
  let ly: number;
  let ang: number;
  if (landing) {
    const c = (t % 26) / 26;
    lx = (-0.12 + c * 1.24) * width;
    // 从标题上方掠过，避免压在字上影响阅读
    ly = height * (0.16 + 0.06 * Math.sin(c * 6.28 * 1.5));
    ang = Math.atan2(
      ((0.06 * 6.28 * 1.5 * Math.cos(c * 6.28 * 1.5) * height) / 26),
      (1.24 * width) / 26,
    );
  } else {
    lx = width * (0.72 + 0.16 * Math.cos(t * 0.11));
    ly = height * (0.16 + 0.07 * Math.sin(t * 0.17));
    ang = Math.atan2(0.07 * 0.17 * Math.cos(t * 0.17), -0.16 * 0.11 * Math.sin(t * 0.11));
  }
  const scale = landing ? 1.75 : 0.85;
  const alpha = landing ? 0.95 : 0.4;
  for (const member of flock) {
    const jx = Math.sin(t * 0.9 + member.p) * 1.2;
    const jy = Math.cos(t * 1.1 + member.p) * 0.9;
    goose(
      context,
      lx + (member.ox + jx) * scale * ratio,
      ly + (member.oy + jy) * scale * ratio,
      ang,
      t * 3.0 + member.p,
      member.s * scale,
      member.ox === 0 ? alpha : Math.max(0.45, alpha * 0.68),
      member.ox === 0 ? "#f5b942" : "#bfe9f5",
    );
  }
}

function frame(now: number) {
  draw(now);
  if (running) raf = requestAnimationFrame(frame);
}

let running = false;
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

function start() {
  if (running) return;
  running = true;
  raf = requestAnimationFrame(frame);
}

function stop() {
  running = false;
  cancelAnimationFrame(raf);
}

function staticFrame() {
  draw(t0 + 11_000);
}

function onResize() {
  resize();
  if (reduceMotion.matches) staticFrame();
}

function onMotionChange() {
  if (reduceMotion.matches) {
    stop();
    staticFrame();
  } else {
    start();
  }
}

onMounted(() => {
  const canvas = canvasRef.value;
  if (!canvas) return;
  ctx = canvas.getContext("2d");
  if (!ctx) return;
  resize();
  window.addEventListener("resize", onResize);
  reduceMotion.addEventListener("change", onMotionChange);
  if (reduceMotion.matches) staticFrame();
  else start();
});

onBeforeUnmount(() => {
  stop();
  window.removeEventListener("resize", onResize);
  reduceMotion.removeEventListener("change", onMotionChange);
});
</script>

<template>
  <canvas ref="canvasRef" class="sky" aria-hidden="true"></canvas>
</template>

<style scoped>
.sky {
  position: fixed;
  inset: 0;
  z-index: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
}
</style>
