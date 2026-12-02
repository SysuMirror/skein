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
            <circle r="4" />
            <text y="2.6" text-anchor="middle">!</text>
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
  border: 1px solid rgba(48, 58, 84, 0.55);
  background:
    radial-gradient(58% 58% at 50% 30%, rgba(79, 216, 235, 0.08), transparent 72%),
    rgba(2, 4, 10, 0.55);
  overflow: hidden;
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
  padding: 5px 10px 6px;
  border-top: 1px solid rgba(48, 58, 84, 0.45);
  color: var(--muted);
  font-size: 9px;
  letter-spacing: 0.04em;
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
  width: 6px;
  height: 6px;
  margin-right: 3px;
  vertical-align: 0;
}

.lg--node {
  background: var(--cyan);
  box-shadow: 0 0 6px var(--cyan);
}

.lg--worker {
  background: var(--violet);
}

.lg--review {
  background: var(--amber);
}

.lg--arc {
  width: 10px;
  height: 1px;
  background: var(--cyan);
}

.wings path {
  fill: none;
  stroke: rgba(79, 216, 235, 0.13);
  stroke-width: 1;
  stroke-dasharray: 3 6;
}

.wing--far {
  stroke: rgba(79, 216, 235, 0.07);
}

.wing--mid {
  stroke: rgba(79, 216, 235, 0.13);
}

.wing--inner {
  stroke: rgba(79, 216, 235, 0.19);
}

.cross {
  stroke: rgba(79, 216, 235, 0.07);
  stroke-dasharray: 2 10;
}

.spine {
  stroke: rgba(79, 216, 235, 0.07);
  stroke-dasharray: 2 9;
}

.spine--ticks {
  stroke: rgba(79, 216, 235, 0.12);
  stroke-dasharray: none;
}

.arc {
  fill: none;
  stroke: rgba(79, 216, 235, 0.55);
  stroke-width: 1.2;
  stroke-dasharray: 4 5;
  animation: arc-flow 7s linear infinite;
}

.arc--offline {
  stroke: rgba(242, 109, 125, 0.55);
  animation: none;
}

.arc-label {
  cursor: pointer;
  outline: none;
}

.arc-label text {
  fill: var(--cyan);
  font-family: var(--mono);
  font-size: 8px;
  paint-order: stroke;
  stroke: #04060e;
  stroke-width: 3px;
}

.arc-label:hover text,
.arc-label:focus-visible text {
  fill: #fff;
}

@keyframes arc-flow {
  to {
    stroke-dashoffset: -72;
  }
}

.gate__halo {
  fill: rgba(79, 216, 235, 0.05);
  stroke: none;
}

.gate__orbit {
  fill: none;
  stroke: rgba(79, 216, 235, 0.06);
  stroke-width: 1;
  stroke-dasharray: 1 7;
}

.gate__orbit--near {
  stroke: rgba(79, 216, 235, 0.1);
  stroke-dasharray: 2 5;
}

.gate__outer {
  fill: none;
  stroke: rgba(79, 216, 235, 0.72);
  stroke-width: 1.2;
  stroke-dasharray: 3 4;
  filter: drop-shadow(0 0 6px rgba(79, 216, 235, 0.5));
}

.gate__inner {
  fill: none;
  stroke: rgba(79, 216, 235, 0.24);
  stroke-width: 1;
}

.gate--empty .gate__outer {
  stroke: rgba(125, 137, 184, 0.5);
  stroke-dasharray: 2 5;
  filter: none;
}

.gate--empty .gate__count {
  fill: var(--muted);
}

.gate__count {
  fill: #eaf9ff;
  font-family: var(--mono);
  font-size: 19px;
  font-weight: 700;
  filter: drop-shadow(0 0 6px rgba(79, 216, 235, 0.8));
}

.gate__label {
  fill: var(--muted);
  font-size: 9px;
  letter-spacing: 0.12em;
}

.gate__more {
  fill: var(--muted);
  font-size: 8px;
}

.gate-marker {
  cursor: pointer;
  outline: none;
}

.gate-marker rect {
  fill: var(--amber);
  filter: drop-shadow(0 0 4px rgba(245, 185, 66, 0.8));
}

.gate-marker:hover rect,
.gate-marker:focus-visible rect {
  fill: #fff;
  filter: drop-shadow(0 0 7px var(--amber));
}

.node {
  cursor: pointer;
  outline: none;
}

.node__mark {
  fill: var(--cyan);
  stroke: var(--cyan);
  stroke-width: 1;
  filter: drop-shadow(0 0 5px rgba(79, 216, 235, 0.55));
  transition: filter 0.15s;
}

.node--offline .node__mark {
  fill: rgba(242, 109, 125, 0.08);
  stroke: var(--bad);
  stroke-width: 1.2;
  stroke-dasharray: 2 2;
  filter: none;
}

.node--stale .node__mark {
  fill: var(--warn);
  stroke: var(--warn);
  filter: drop-shadow(0 0 5px rgba(245, 185, 66, 0.55));
}

.node:hover .node__mark,
.node:focus-visible .node__mark {
  fill: #fff;
  stroke: #fff;
  filter: drop-shadow(0 0 8px var(--cyan));
}

.node--offline:hover .node__mark,
.node--offline:focus-visible .node__mark {
  fill: rgba(242, 109, 125, 0.2);
  stroke: var(--bad);
  filter: drop-shadow(0 0 8px var(--bad));
}

.node__label {
  fill: var(--muted);
  font-family: var(--mono);
  font-size: 9px;
  pointer-events: none;
}

.node:hover .node__label {
  fill: var(--text);
}

.node__pips rect {
  fill: none;
  stroke: rgba(177, 140, 255, 0.55);
  stroke-width: 1;
}

.node__pips rect.is-busy {
  fill: var(--violet);
  stroke: var(--violet);
  filter: drop-shadow(0 0 3px rgba(177, 140, 255, 0.7));
}

.node__alarm circle {
  fill: var(--bad);
  filter: drop-shadow(0 0 4px var(--bad));
}

.node__alarm text {
  fill: #fff;
  font-family: var(--mono);
  font-size: 7px;
  font-weight: 700;
  pointer-events: none;
}

.alarm {
  cursor: pointer;
  outline: none;
}

.alarm rect {
  fill: rgba(242, 109, 125, 0.08);
  stroke: rgba(242, 109, 125, 0.6);
  stroke-width: 1;
}

.alarm__text {
  fill: var(--bad);
  font-family: var(--mono);
  font-size: 9px;
}

.alarm:hover rect,
.alarm:focus-visible rect {
  stroke: var(--bad);
  fill: rgba(242, 109, 125, 0.16);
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
