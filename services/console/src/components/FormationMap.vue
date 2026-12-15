<script setup lang="ts">
import { computed } from "vue";
import type { Dispatch, NodeRecord, Signal, Ticket, WorkerRecord } from "../api";
import { NODE_STALE_S, dispatchStatusLabel } from "../labels";
import { dedupeStuck } from "../home";

const props = defineProps<{
  nodes: NodeRecord[];
  workers: WorkerRecord[];
  tickets: Ticket[];
  dispatches: Dispatch[];
  signals: Signal[];
  now: number;
}>();

const emit = defineEmits<{
  node: [id: string];
  ticket: [id: string];
  signals: [];
}>();

const MAX_NODES = 8;
const MAX_REVIEW_MARKERS = 6;
const GATE = { x: 280, y: 92 };
const SLOTS = [
  { x: 236, y: 148, side: -1 },
  { x: 324, y: 148, side: 1 },
  { x: 194, y: 184, side: -1 },
  { x: 366, y: 184, side: 1 },
  { x: 152, y: 220, side: -1 },
  { x: 408, y: 220, side: 1 },
  { x: 110, y: 256, side: -1 },
  { x: 450, y: 256, side: 1 },
] as const;

interface NodeSlot {
  node: NodeRecord;
  x: number;
  y: number;
  side: number;
  busy: number;
  online: boolean;
  stale: boolean;
  active: number;
  stuck: number;
}

interface GateMarker {
  ticket: Ticket;
  x: number;
  y: number;
}

interface DispatchArc {
  id: string;
  path: string;
  labelX: number;
  labelY: number;
  code: string;
  title: string;
  offline: boolean;
}

interface ArcLabel extends DispatchArc {
  ticketId: string;
}

const onlineCount = computed(
  () => props.nodes.filter((node) => node.status === "online").length,
);
const busyCount = computed(
  () => props.workers.filter((worker) => worker.state === "busy").length,
);
const capacity = computed(() =>
  props.nodes.reduce((total, node) => total + (node.max_workers || 0), 0),
);
const active = computed(() =>
  props.dispatches.filter((dispatch) =>
    ["pending", "created", "dispatched", "running"].includes(dispatch.state),
  ),
);
const reviewTickets = computed(() =>
  props.tickets
    .filter((ticket) => ticket.status === "review")
    .sort((a, b) => a.updated_at - b.updated_at),
);
const stuck = computed(() => dedupeStuck(props.signals));
const ticketById = computed(
  () => new Map(props.tickets.map((ticket) => [ticket.id, ticket])),
);

const activeByNode = computed(() => {
  const map = new Map<string, number>();
  for (const dispatch of active.value) {
    map.set(dispatch.node_id, (map.get(dispatch.node_id) ?? 0) + 1);
  }
  return map;
});

const busyByNode = computed(() => {
  const map = new Map<string, number>();
  for (const worker of props.workers) {
    if (worker.state !== "busy") continue;
    map.set(worker.node_id, (map.get(worker.node_id) ?? 0) + 1);
  }
  return map;
});

const stuckByNode = computed(() => {
  const map = new Map<string, number>();
  for (const signal of stuck.value) {
    if (!signal.node_id) continue;
    map.set(signal.node_id, (map.get(signal.node_id) ?? 0) + 1);
  }
  return map;
});

const slots = computed<NodeSlot[]>(() => {
  const sorted = [...props.nodes].sort((a, b) => {
    const priority = (node: NodeRecord) => {
      if (node.status !== "online") return 0;
      if (activeByNode.value.get(node.id)) return 1;
      return 2;
    };
    return priority(a) - priority(b) || (a.name || a.id).localeCompare(b.name || b.id);
  });
  const positions =
    sorted.length === 1
      ? [{ x: 280, y: 190, side: 1 }]
      : SLOTS;
  return sorted.slice(0, MAX_NODES).map((node, index) => {
    const slot = positions[index];
    return {
      node,
      x: slot.x,
      y: slot.y,
      side: slot.side,
      online: node.status === "online",
      stale: node.status === "online" && props.now - node.last_seen > NODE_STALE_S,
      busy: busyByNode.value.get(node.id) ?? 0,
      active: activeByNode.value.get(node.id) ?? 0,
      stuck: stuckByNode.value.get(node.id) ?? 0,
    };
  });
});

const slotByNode = computed(
  () => new Map(slots.value.map((slot) => [slot.node.id, slot])),
);

const gateMarkers = computed<GateMarker[]>(() =>
  reviewTickets.value.slice(0, MAX_REVIEW_MARKERS).map((ticket, index) => {
    const angle =
      -Math.PI / 2 + (index / MAX_REVIEW_MARKERS) * Math.PI * 2;
    return {
      ticket,
      x: GATE.x + Math.cos(angle) * 46,
      y: GATE.y + Math.sin(angle) * 46,
    };
  }),
);

const arcs = computed<DispatchArc[]>(() => {
  const list: DispatchArc[] = [];
  for (const dispatch of active.value) {
    const slot = slotByNode.value.get(dispatch.node_id);
    if (!slot) continue;
    const ticket = ticketById.value.get(dispatch.ticket_id);
    const controlX = (slot.x + GATE.x) / 2;
    const controlY = (slot.y + GATE.y) / 2 - 22;
    const endX = GATE.x + (slot.x < GATE.x ? -18 : 18);
    const endY = GATE.y + 24;
    const labelX = 0.25 * slot.x + 0.5 * controlX + 0.25 * endX;
    const labelY = 0.25 * slot.y + 0.5 * controlY + 0.25 * endY;
    list.push({
      id: dispatch.id,
      path: `M${slot.x} ${slot.y} Q${controlX} ${controlY} ${endX} ${endY}`,
      labelX,
      labelY,
      code: ticket?.code ?? dispatch.ticket_id.slice(0, 8),
      title: `${ticket?.title ?? dispatch.ticket_id} · ${dispatch.repo_target} · ${dispatchStatusLabel(dispatch.state)}`,
      offline: !slot.online,
    });
  }
  return list;
});

const arcLabels = computed<ArcLabel[]>(() =>
  arcs.value
    .filter((arc) => {
      const dispatch = active.value.find((item) => item.id === arc.id);
      return dispatch ? Boolean(ticketById.value.get(dispatch.ticket_id)) : false;
    })
    .slice(0, 4)
    .map((arc) => {
      const dispatch = active.value.find((item) => item.id === arc.id);
      return { ...arc, ticketId: dispatch?.ticket_id ?? "" };
    }),
);

const nodeOverflow = computed(() => Math.max(0, props.nodes.length - slots.value.length));
const oldestReview = computed(() =>
  reviewTickets.value.length
    ? Math.max(0, props.now - reviewTickets.value[0].updated_at)
    : 0,
);

function formatAge(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 60) return "不到 1 分钟";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时`;
  return `${Math.floor(seconds / 86400)} 天`;
}

function clip(text: string, length = 16): string {
  return text.length > length ? `${text.slice(0, length)}…` : text;
}

function nodeLabel(slot: NodeSlot): string {
  const state = !slot.online ? "离线" : slot.stale ? "心跳过期" : "在线";
  return `节点 ${slot.node.name || slot.node.id}，${state}，${slot.busy}/${slot.node.max_workers} 个 Worker 在忙`;
}

function chevron(slot: NodeSlot): string {
  const size = 6 + Math.min(slot.node.max_workers || 1, 6) * 0.4;
  return `M0 ${-size} L${size * 1.15} ${size} L0 ${size * 0.45} L${-size * 1.15} ${size} Z`;
}

function pips(slot: NodeSlot): number {
  return Math.min(slot.node.max_workers || 1, 6);
}
</script>

<template>
  <figure class="formation">
    <svg
      class="formation__svg"
      viewBox="0 0 560 300"
      preserveAspectRatio="xMidYMid meet"
      role="group"
      aria-label="雁阵编队：节点在两翼，人的验收闸在阵眼"
    >
      <g class="wings" aria-hidden="true">
        <path class="wing wing--far" d="M280 128 L30 300" />
        <path class="wing wing--far" d="M280 128 L530 300" />
        <path class="wing wing--mid" d="M280 128 L74 276" />
        <path class="wing wing--mid" d="M280 128 L486 276" />
        <path class="wing wing--inner" d="M280 128 L130 240" />
        <path class="wing wing--inner" d="M280 128 L430 240" />
        <path class="cross" d="M126 236 Q280 258 434 236" />
        <path class="cross" d="M90 268 Q280 296 470 268" />
        <path class="spine" d="M280 128 L280 296" />
        <path class="spine spine--ticks" d="M274 160 L286 160 M274 200 L286 200 M274 240 L286 240 M274 280 L286 280" />
      </g>

      <g class="arcs" aria-hidden="true">
        <path
          v-for="arc in arcs"
          :key="arc.id"
          class="arc"
          :class="{ 'arc--offline': arc.offline }"
          :d="arc.path"
        >
          <title>{{ arc.title }}</title>
        </path>
      </g>

      <g class="arcs__labels">
        <g
          v-for="arc in arcLabels"
          :key="`label-${arc.id}`"
          class="arc-label"
          role="button"
          tabindex="0"
          :aria-label="`在途派工 ${arc.code}`"
          @click="emit('ticket', arc.ticketId)"
          @keydown.enter.prevent="emit('ticket', arc.ticketId)"
          @keydown.space.prevent="emit('ticket', arc.ticketId)"
        >
          <text :x="arc.labelX" :y="arc.labelY" text-anchor="middle">{{ arc.code }}</text>
        </g>
      </g>

      <g class="gate" :class="{ 'gate--empty': !reviewTickets.length }">
        <circle class="gate__orbit" :cx="GATE.x" :cy="GATE.y" r="58" />
        <circle class="gate__orbit gate__orbit--near" :cx="GATE.x" :cy="GATE.y" r="44" />
        <circle class="gate__halo" :cx="GATE.x" :cy="GATE.y" r="34" />
        <circle class="gate__outer" :cx="GATE.x" :cy="GATE.y" r="29" />
        <circle class="gate__inner" :cx="GATE.x" :cy="GATE.y" r="20" />
        <text class="gate__count mono" :x="GATE.x" :y="GATE.y + 6" text-anchor="middle">
          {{ reviewTickets.length }}
        </text>
        <text class="gate__label" :x="GATE.x" :y="GATE.y - 64" text-anchor="middle">
          {{ reviewTickets.length ? "验收闸" : "验收闸空着" }}
        </text>
        <g
          v-for="marker in gateMarkers"
          :key="marker.ticket.id"
          class="gate-marker"
          role="button"
          tabindex="0"
          :aria-label="`待验收 ${marker.ticket.code} ${marker.ticket.title}`"
          @click="emit('ticket', marker.ticket.id)"
          @keydown.enter.prevent="emit('ticket', marker.ticket.id)"
          @keydown.space.prevent="emit('ticket', marker.ticket.id)"
        >
          <title>{{ marker.ticket.code }} · {{ marker.ticket.title }}</title>
          <rect
            :x="marker.x - 4.5"
            :y="marker.y - 4.5"
            width="9"
            height="9"
            transform-origin="center"
          />
        </g>
        <text
          v-if="reviewTickets.length > MAX_REVIEW_MARKERS"
          class="gate__more mono"
          :x="GATE.x + 38"
          :y="GATE.y + 52"
          text-anchor="middle"
        >
          +{{ reviewTickets.length - MAX_REVIEW_MARKERS }}
        </text>
      </g>

      <g
        v-if="stuck.length"
        class="alarm"
        role="button"
        tabindex="0"
        :aria-label="`${stuck.length} 处异常，查看诊断`"
        @click="emit('signals')"
        @keydown.enter.prevent="emit('signals')"
        @keydown.space.prevent="emit('signals')"
      >
        <rect x="12" y="12" width="88" height="19" />
        <text x="20" y="25" class="alarm__text">⚠ {{ stuck.length }} 处异常 →</text>
      </g>

      <g class="nodes">
        <g
          v-for="slot in slots"
          :key="slot.node.id"
          class="node"
          :class="{ 'node--offline': !slot.online, 'node--stale': slot.stale }"
          role="button"
          tabindex="0"
          :aria-label="nodeLabel(slot)"
          @click="emit('node', slot.node.id)"
          @keydown.enter.prevent="emit('node', slot.node.id)"
          @keydown.space.prevent="emit('node', slot.node.id)"
        >
          <title>{{ nodeLabel(slot) }} · {{ slot.node.repo_targets.join(" / ") || "未登记仓库" }}</title>
          <path
            class="node__mark"
            :d="chevron(slot)"
            :transform="`translate(${slot.x} ${slot.y})`"
          />
          <text
            class="node__label"
            :x="slot.x + slot.side * 22"
            :y="slot.y + 3"
            :text-anchor="slot.side < 0 ? 'end' : 'start'"
          >
            {{ clip(slot.node.name || slot.node.id) }}
          </text>
          <g class="node__pips" :transform="`translate(${slot.x} ${slot.y + 13})`">
            <rect
              v-for="index in pips(slot)"
              :key="index"
              :x="(index - 1) * 5 - (pips(slot) * 5) / 2 + 2"
              width="3"
              height="3"
              :class="{ 'is-busy': index <= slot.busy }"
            />
          </g>
          <g v-if="slot.stuck" class="node__alarm" :transform="`translate(${slot.x + 10} ${slot.y - 10})`">
            <circle r="7" />
            <text y="3.5" text-anchor="middle">!</text>
          </g>
        </g>
      </g>
    </svg>

    <figcaption class="formation__foot">
      <span class="formation__legend" aria-hidden="true">
        <i class="lg lg--node"></i>节点
        <i class="lg lg--worker"></i>Worker
        <i class="lg lg--review"></i>待验收
        <i class="lg lg--arc"></i>派工
      </span>
      <span class="formation__stats">
        在线 <b>{{ onlineCount }}/{{ nodes.length }}</b>
        · Worker <b>{{ busyCount }}/{{ capacity }}</b>
        · 在途 <b>{{ active.length }}</b>
        · {{ oldestReview ? `最久等待 ${formatAge(oldestReview)}` : "验收闸空着" }}
        <template v-if="nodeOverflow"> · 另有 {{ nodeOverflow }} 台未显示</template>
      </span>
    </figcaption>
  </figure>
</template>

<style scoped>
.formation {
  position: relative;
  display: flex;
  flex-direction: column;
  min-width: 0;
  height: 100%;
  min-height: 280px;
  margin: 0;
  overflow: hidden;
  background: linear-gradient(180deg, #fbfaf6, #f6f4ee);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.formation__svg {
  display: block;
  flex: 1 1 auto;
  width: 100%;
  min-height: 0;
}

.formation__foot {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 4px 12px;
  padding: 8px 12px;
  border-top: 1px solid var(--line);
  color: var(--muted);
  font-family: var(--sans);
  font-size: 12px;
  letter-spacing: 0;
}

.formation__legend {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.formation__stats {
  font-variant-numeric: tabular-nums;
}

.formation__stats b {
  color: var(--text);
  font-family: var(--mono);
  font-weight: 600;
}

.lg {
  display: inline-block;
  width: 8px;
  height: 8px;
  margin-right: 3px;
  border-radius: 1px;
  vertical-align: 0;
}

.lg--node {
  background: var(--accent);
}

.lg--worker {
  background: var(--violet);
}

.lg--review {
  border-radius: 50%;
  background: var(--seal);
}

.lg--arc {
  width: 12px;
  height: 0;
  background: transparent;
  border-top: 1px dashed var(--accent);
  opacity: 0.35;
}

.wings path {
  fill: none;
  stroke: var(--line-strong);
  stroke-width: 1;
  stroke-dasharray: 3 6;
}

.wing--far {
  stroke: color-mix(in srgb, var(--line-strong) 55%, transparent);
}

.wing--mid {
  stroke: color-mix(in srgb, var(--line-strong) 78%, transparent);
}

.wing--inner {
  stroke: var(--line-strong);
}

.cross {
  stroke: color-mix(in srgb, var(--line-strong) 70%, transparent);
  stroke-dasharray: 2 10;
}

.spine {
  stroke: color-mix(in srgb, var(--line-strong) 70%, transparent);
  stroke-dasharray: 2 9;
}

.spine--ticks {
  stroke: var(--line-strong);
  stroke-dasharray: none;
}

.arc {
  fill: none;
  stroke: var(--accent);
  stroke-width: 1.2;
  stroke-dasharray: 4 5;
  opacity: 0.35;
  animation: arc-flow 7s linear infinite;
}

.arc--offline {
  stroke: var(--muted);
  opacity: 0.8;
  animation: none;
}

.arc-label {
  cursor: pointer;
}

.arc-label text {
  fill: var(--accent);
  font-family: var(--mono);
  font-size: 10px;
  letter-spacing: 0;
}

.arc-label:hover text,
.arc-label:focus-visible text {
  fill: var(--accent-hover);
}

.arc-label:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

@keyframes arc-flow {
  to {
    stroke-dashoffset: -72;
  }
}

.gate__halo {
  fill: var(--seal-soft);
  stroke: none;
}

.gate__orbit {
  fill: none;
  stroke: var(--line-strong);
  stroke-width: 1;
  stroke-dasharray: 1 7;
}

.gate__orbit--near {
  stroke: var(--line-strong);
  stroke-dasharray: 2 5;
}

.gate__outer {
  fill: none;
  stroke: var(--seal);
  stroke-width: 1.4;
  stroke-dasharray: 3 4;
}

.gate__inner {
  fill: none;
  stroke: color-mix(in srgb, var(--seal) 45%, transparent);
  stroke-width: 1;
}

.gate--empty .gate__outer {
  stroke: var(--seal);
  stroke-dasharray: 2 5;
  opacity: 0.45;
}

.gate--empty .gate__halo {
  fill: transparent;
}

.gate--empty .gate__count {
  fill: var(--muted);
}

.gate__count {
  fill: var(--seal);
  font-family: var(--mono);
  font-size: 18px;
  font-weight: 600;
  letter-spacing: 0;
}

.gate__label {
  fill: var(--muted);
  font-family: var(--sans);
  font-size: 10px;
  letter-spacing: 0;
}

.gate__more {
  fill: var(--muted);
  font-family: var(--mono);
  font-size: 10px;
  letter-spacing: 0;
}

.gate-marker {
  cursor: pointer;
}

.gate-marker rect {
  fill: var(--bg-elevated);
  stroke: var(--seal);
  stroke-width: 1.2;
}

.gate-marker:hover rect,
.gate-marker:focus-visible rect {
  fill: var(--seal-soft);
  stroke: var(--seal-hover);
}

.gate-marker:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.node {
  cursor: pointer;
}

.node__mark {
  fill: var(--accent);
  stroke: var(--accent);
  stroke-width: 1;
  transition: fill 0.15s ease, stroke 0.15s ease;
}

.node--offline .node__mark {
  fill: var(--bg-elevated);
  stroke: var(--muted);
  stroke-width: 1.2;
  stroke-dasharray: 2 2;
}

.node--stale .node__mark {
  fill: var(--warn);
  stroke: var(--warn);
  stroke-dasharray: none;
}

.node:hover .node__mark,
.node:focus-visible .node__mark {
  fill: var(--accent-hover);
  stroke: var(--accent-hover);
}

.node--offline:hover .node__mark,
.node--offline:focus-visible .node__mark {
  fill: var(--bg-sunken);
  stroke: var(--text);
}

.node--stale:hover .node__mark,
.node--stale:focus-visible .node__mark {
  fill: color-mix(in srgb, var(--warn) 72%, var(--text));
  stroke: color-mix(in srgb, var(--warn) 72%, var(--text));
}

.node:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.node__label {
  fill: var(--muted);
  font-family: var(--sans);
  font-size: 10px;
  letter-spacing: 0;
  pointer-events: none;
}

.node:hover .node__label,
.node:focus-visible .node__label {
  fill: var(--text);
}

.node__pips rect {
  fill: var(--line);
  stroke: none;
}

.node__pips rect.is-busy {
  fill: var(--violet);
  stroke: none;
}

.node__alarm circle {
  fill: var(--bad);
}

.node__alarm text {
  fill: var(--bg-elevated);
  font-family: var(--sans);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0;
  pointer-events: none;
}

.alarm {
  cursor: pointer;
}

.alarm rect {
  fill: var(--bad-soft);
  stroke: var(--bad);
  stroke-width: 1;
}

.alarm__text {
  fill: var(--bad);
  font-family: var(--sans);
  font-size: 10px;
  letter-spacing: 0;
}

.alarm:hover rect,
.alarm:focus-visible rect {
  fill: color-mix(in srgb, var(--bad) 16%, var(--bg-elevated));
  stroke: var(--bad);
}

.alarm:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

@media (prefers-reduced-motion: reduce) {
  .arc {
    animation: none;
  }
}

@media (max-width: 640px) {
  .formation {
    min-height: 236px;
  }

  .formation__legend {
    display: none;
  }
}
</style>
