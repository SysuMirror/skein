<script setup lang="ts">
// 总览力导网：节点 / 工单 / Worker。斥力、弹簧、锚点把布局拉开，冷却后停算。
// 视觉签名不变则不替换场景，节点 DOM 保持可点。
import { computed, onBeforeUnmount, ref, shallowRef, watch } from "vue";
import { useRouter } from "vue-router";
import type {
  Dispatch,
  NodeRecord,
  WorkerRecord,
  Ticket,
} from "../api";
import { statusLabel, ticketStatusLabel, workerStatusLabel } from "../labels";
import EmptyState from "./EmptyState.vue";

const TICKET_CAP = 20;
const MESH_H = 460;
const DISPATCH_REST = 140;
const WORKER_REST = 40;
const MESH_CUTOFF = 260;
const MESH_REPULSE = 1500;
const SPRING_K = 0.012;
const SLOT_K = 0.1;
const ANCHOR_X = 0.004;
const ANCHOR_Y = 0.002;
const DAMP = 0.7;
const WORKER_DAMP = 0.55;
const MAX_SPEED = 12;
const QUIET = 0.5;
const QUIET_FRAMES = 12;
const FRAME_CAP = 480;
const REDUCED_STEPS = 60;

type Kind = "node" | "ticket" | "worker";

interface Source {
  nodes: NodeRecord[];
  tickets: Ticket[];
  workers: WorkerRecord[];
  dispatches: Array<{ nodeId: string; ticketId: string }>;
  hiddenDispatches: number;
  ticketTotal: number;
  empty: boolean;
}

interface Body {
  key: string;
  kind: Kind;
  id: string;
  label: string;
  sub: string;
  title: string;
  color: string;
  off: boolean;
  ax: number;
  ay: number;
  anchorKey: string | null;
}

interface Link {
  key: string;
  kind: "dispatch" | "attach";
  a: string;
  b: string;
}

interface Pinned {
  key: string;
  id: string;
  x: number;
  y: number;
  title: string;
  color: string;
}

interface Built {
  bodies: Body[];
  pinned: Pinned[];
  links: Link[];
  meshKeys: string[];
  workersByHost: string[][];
  hiddenOrphans: number;
}

interface Glyph {
  key: string;
  kind: Kind;
  id: string;
  x: number;
  y: number;
  label: string;
  sub: string;
  title: string;
  color: string;
  off: boolean;
}

interface Edge {
  key: string;
  kind: "dispatch";
  d: string;
}

interface Scene {
  w: number;
  h: number;
  glyphs: Glyph[];
  edges: Edge[];
  hiddenOrphans: number;
}

interface Point {
  x: number;
  y: number;
  vx: number;
  vy: number;
}

interface Pad {
  x: number;
  top: number;
  limitY: number;
}

const props = defineProps<{
  nodes: NodeRecord[];
  tickets: Ticket[];
  dispatches: Dispatch[];
  workers: WorkerRecord[];
}>();

const router = useRouter();
const mesh = ref<HTMLElement | null>(null);
const selectedKey = ref<string | null>(null);
const scene = shallowRef<Scene>(blankScene());

const pos = new Map<string, Point>();
let meshEl: HTMLElement | null = null;
let observer: ResizeObserver | null = null;
let raf = 0;
let running = false;
let cool = 0;
let frames = 0;
let lastW = 0;
let lastStructure = "";
let lastVisual = "";
let stableFrames = 0;
let cachedBuilt: Built | null = null;
let cachedBuiltKey = "";

const source = computed(() =>
  buildSource(
    props.nodes,
    props.tickets,
    props.dispatches,
    props.workers,
  ),
);
const empty = computed(() => source.value.empty);
const structureKey = computed(() => signatureOf(source.value));
const displayKey = computed(() => `${structureKey.value}||${labelsOf(source.value)}`);
const selection = computed(() =>
  describeSelection(selectedKey.value, props.nodes, props.tickets, props.workers),
);
const footnote = computed(() => {
  const data = source.value;
  const parts: string[] = [];
  if (data.ticketTotal > TICKET_CAP) parts.push(`图中工单为最近 ${TICKET_CAP} 张`);
  if (data.hiddenDispatches > 0) parts.push(`另有 ${data.hiddenDispatches} 条派单未画出`);
  if (scene.value.hiddenOrphans > 0) {
    parts.push(`另有 ${scene.value.hiddenOrphans} 个未关联Worker未画出`);
  }
  return parts.join("；");
});

watch(displayKey, () => {
  syncSelection();
  if (source.value.empty) {
    stop();
    cachedBuilt = null;
    cachedBuiltKey = "";
    lastStructure = structureKey.value;
    lastVisual = "";
    scene.value = blankScene();
    return;
  }
  if (structureKey.value !== lastStructure) {
    lastStructure = structureKey.value;
    wake();
    return;
  }
  if (!running) publishNow();
});

watch(
  mesh,
  (el) => {
    observer?.disconnect();
    observer = null;
    meshEl = el;
    if (!el || source.value.empty) return;
    lastW = Math.floor(el.clientWidth);
    observer = new ResizeObserver(() => {
      if (!meshEl || source.value.empty) return;
      const width = Math.floor(meshEl.clientWidth);
      if (Math.abs(width - lastW) < 2) return;
      lastW = width;
      wake();
    });
    observer.observe(el);
    wake();
  },
  { flush: "post" },
);

onBeforeUnmount(() => {
  stop();
  observer?.disconnect();
  observer = null;
});

function detailRoute(kind: Kind, id: string): string {
  const encoded = encodeURIComponent(id);
  if (kind === "ticket") return `/tickets/${encoded}`;
  if (kind === "node") return `/nodes/${encoded}`;
  return `/workers/${encoded}`;
}

function pick(glyph: Glyph): void {
  if (glyph.kind === "ticket") {
    void router.push(detailRoute("ticket", glyph.id));
    return;
  }
  selectedKey.value = selectedKey.value === glyph.key ? null : glyph.key;
}

function openDetail(glyph: Glyph): void {
  void router.push(detailRoute(glyph.kind, glyph.id));
}

function clearSelection(): void {
  selectedKey.value = null;
}

function prefersReducedMotion(): boolean {
  return typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function getBuilt(width: number, height: number): Built {
  const key = `${displayKey.value}@${width}x${height}`;
  if (cachedBuilt && cachedBuiltKey === key) return cachedBuilt;
  cachedBuilt = layout(width, height);
  cachedBuiltKey = key;
  return cachedBuilt;
}

function settleStatic(width: number, height: number): void {
  const built = getBuilt(width, height);
  const pad = pads(width, height, built.pinned.length > 0);
  ensurePositions(built.bodies, width, pad);
  const population = Math.max(1, built.bodies.length);
  for (let i = 0; i < REDUCED_STEPS; i += 1) {
    const energy = applyForces(built, width, pad);
    if (energy / population < QUIET) break;
  }
  for (const point of pos.values()) {
    point.vx = 0;
    point.vy = 0;
  }
  publish(toScene(built, width, height));
}

function wake(): void {
  if (source.value.empty) {
    stop();
    return;
  }
  const width = Math.floor(meshEl?.clientWidth ?? 0);
  if (width < 40) {
    stop();
    return;
  }
  lastStructure = structureKey.value;
  if (prefersReducedMotion()) {
    stop();
    settleStatic(width, MESH_H);
    return;
  }
  frames = 0;
  cool = 0;
  stableFrames = 0;
  if (running) return;
  running = true;
  tick();
}

function stop(): void {
  running = false;
  if (raf !== 0) cancelAnimationFrame(raf);
  raf = 0;
}

function tick(): void {
  if (!running) return;
  const width = Math.floor(meshEl?.clientWidth ?? 0);
  if (width < 40) {
    stop();
    return;
  }
  const cooled = step(width, MESH_H);
  if (!running || cooled) {
    running = false;
    raf = 0;
    return;
  }
  raf = requestAnimationFrame(tick);
}

function publishNow(): void {
  const width = Math.floor(meshEl?.clientWidth ?? 0);
  if (width < 40 || source.value.empty) return;
  const built = getBuilt(width, MESH_H);
  const pad = pads(width, MESH_H, built.pinned.length > 0);
  ensurePositions(built.bodies, width, pad);
  publish(toScene(built, width, MESH_H));
}

function step(width: number, height: number): boolean {
  const built = getBuilt(width, height);
  const pad = pads(width, height, built.pinned.length > 0);
  ensurePositions(built.bodies, width, pad);
  const energy = applyForces(built, width, pad);
  const unchanged = publish(toScene(built, width, height));
  frames += 1;
  stableFrames = unchanged ? stableFrames + 1 : 0;
  const population = Math.max(1, built.bodies.length);
  cool = energy / population < QUIET ? cool + 1 : 0;
  // 画面已经不动，或能量降下来，就停掉 rAF，避免收敛后还在漂。
  if (cool > QUIET_FRAMES || stableFrames > QUIET_FRAMES || frames > FRAME_CAP) {
    for (const point of pos.values()) {
      point.vx = 0;
      point.vy = 0;
    }
    return true;
  }
  return false;
}

function syncSelection(): void {
  const key = selectedKey.value;
  if (!key) return;
  const split = key.indexOf(":");
  const kind = key.slice(0, split);
  const id = key.slice(split + 1);
  const data = source.value;
  const alive =
    kind === "node"
      ? data.nodes.some((node) => node.id === id)
      : kind === "worker"
        ? data.workers.some((worker) => worker.id === id)
        : false;
  if (!alive) selectedKey.value = null;
}

function blankScene(): Scene {
  return { w: 0, h: MESH_H, glyphs: [], edges: [], hiddenOrphans: 0 };
}

function pads(width: number, height: number, hasOrphans: boolean): Pad {
  const x = Math.min(64, Math.max(18, width * 0.06));
  const top = 40;
  const bottom = hasOrphans ? 86 : 58;
  return { x, top, limitY: Math.max(top + 8, height - bottom) };
}

function layout(width: number, height: number): Built {
  const data = source.value;
  const nodeById = new Map(props.nodes.map((node) => [node.id, node]));
  const ticketById = new Map(props.tickets.map((ticket) => [ticket.id, ticket]));
  const nodeIds = new Set(data.nodes.map((node) => node.id));
  const bodies: Body[] = [];
  for (const node of data.nodes) {
    const tone = nodeTone(node.status);
    bodies.push({
      key: `node:${node.id}`,
      kind: "node",
      id: node.id,
      label: clip(node.name.trim() || node.id, 12),
      sub: tone.label,
      title: nodeTitle(node),
      color: tone.color,
      off: tone.off,
      ax: 0.32,
      ay: 0.46,
      anchorKey: null,
    });
  }
  for (const ticket of data.tickets) {
    const tone = ticketTone(ticket.status);
    const code = ticket.code.trim() || ticket.id;
    bodies.push({
      key: `ticket:${ticket.id}`,
      kind: "ticket",
      id: ticket.id,
      label: clip(code, 12),
      sub: tone.label,
      title: ticketTitle(ticket),
      color: tone.color,
      off: false,
      ax: 0.7,
      ay: 0.44,
      anchorKey: null,
    });
  }

  const attached: WorkerRecord[] = [];
  const orphans: WorkerRecord[] = [];
  for (const worker of data.workers) {
    if (worker.node_id && nodeIds.has(worker.node_id)) attached.push(worker);
    else orphans.push(worker);
  }
  for (const worker of attached) {
    bodies.push({
      key: `worker:${worker.id}`,
      kind: "worker",
      id: worker.id,
      label: "",
      sub: "",
      title: workerTitle(worker, nodeById, ticketById),
      color: "var(--violet)",
      off: false,
      ax: 0.32,
      ay: 0.46,
      anchorKey: `node:${worker.node_id}`,
    });
  }

  const links: Link[] = [];
  for (const edge of data.dispatches) {
    links.push({
      key: `dispatch:${edge.nodeId}|${edge.ticketId}`,
      kind: "dispatch",
      a: `node:${edge.nodeId}`,
      b: `ticket:${edge.ticketId}`,
    });
  }
  for (const worker of attached) {
    links.push({
      key: `attach:${worker.id}`,
      kind: "attach",
      a: `node:${worker.node_id}`,
      b: `worker:${worker.id}`,
    });
  }

  const pinned = placeOrphans(orphans, width, height, nodeById, ticketById);
  // 先放节点，Worker才能挂到已经存在的锚点上。绘制顺序在 toScene 里另排。
  bodies.sort((a, b) => initRank(a.kind) - initRank(b.kind) || a.key.localeCompare(b.key));
  const meshKeys: string[] = [];
  const byHost = new Map<string, string[]>();
  for (const body of bodies) {
    if (body.kind !== "worker") {
      meshKeys.push(body.key);
    } else if (body.anchorKey) {
      const list = byHost.get(body.anchorKey);
      if (list) list.push(body.key);
      else byHost.set(body.anchorKey, [body.key]);
    }
  }
  return {
    bodies,
    pinned: pinned.shown,
    links,
    meshKeys,
    workersByHost: [...byHost.values()],
    hiddenOrphans: pinned.hidden,
  };
}

function placeOrphans(
  workers: WorkerRecord[],
  width: number,
  height: number,
  nodeById: ReadonlyMap<string, NodeRecord>,
  ticketById: ReadonlyMap<string, Ticket>,
): { shown: Pinned[]; hidden: number } {
  const ordered = [...workers].sort((a, b) => a.id.localeCompare(b.id));
  const margin = 22;
  const minGap = 16;
  const usable = Math.max(minGap, width - margin * 2);
  const maxFit = Math.max(1, Math.floor(usable / minGap));
  const shown = ordered.slice(0, maxFit);
  const count = shown.length;
  const gap = count <= 1 ? 0 : Math.min(36, usable / (count - 1));
  const span = gap * Math.max(0, count - 1);
  const start = (width - span) / 2;
  const y = height - 18;
  return {
    shown: shown.map((worker, index) => ({
      key: `worker:${worker.id}`,
      id: worker.id,
      x: round1(start + gap * index),
      y,
      title: workerTitle(worker, nodeById, ticketById),
      color: "var(--violet)",
    })),
    hidden: Math.max(0, ordered.length - shown.length),
  };
}

function ensurePositions(bodies: Body[], width: number, pad: Pad): void {
  const live = new Set(bodies.map((body) => body.key));
  for (const key of pos.keys()) {
    if (!live.has(key)) pos.delete(key);
  }
  for (const body of bodies) {
    if (pos.has(body.key)) continue;
    if (body.kind === "worker" && body.anchorKey) {
      const host = pos.get(body.anchorKey);
      const theta = workerAngle(body.key);
      const x = host ? host.x + Math.cos(theta) * WORKER_REST : width * body.ax;
      const y = host ? host.y + Math.sin(theta) * WORKER_REST : MESH_H * body.ay;
      pos.set(body.key, { x, y, vx: 0, vy: 0 });
      continue;
    }
    const jx = (unit(body.key) - 0.5) * Math.min(160, width * 0.2);
    const jy = (unit(`${body.key}#`) - 0.5) * Math.min(100, MESH_H * 0.18);
    pos.set(body.key, {
      x: clamp(width * body.ax + jx, pad.x, width - pad.x),
      y: clamp(MESH_H * body.ay + jy, pad.top, pad.limitY),
      vx: 0,
      vy: 0,
    });
  }
}

function applyForces(built: Built, width: number, pad: Pad): number {
  repel(built.meshKeys, MESH_CUTOFF, MESH_REPULSE);
  for (const list of built.workersByHost) repel(list, 36, 180);

  for (const link of built.links) {
    if (link.kind === "attach") {
      pullToSlot(link);
      continue;
    }
    const a = pos.get(link.a);
    const b = pos.get(link.b);
    if (!a || !b) continue;
    spring(a, b, DISPATCH_REST, SPRING_K);
  }

  let energy = 0;
  for (const body of built.bodies) {
    const point = pos.get(body.key);
    if (!point) continue;
    if (body.kind !== "worker") {
      point.vx += (width * body.ax - point.x) * ANCHOR_X;
      point.vy += (MESH_H * body.ay - point.y) * ANCHOR_Y;
    }
    const damp = body.kind === "worker" ? WORKER_DAMP : DAMP;
    point.vx *= damp;
    point.vy *= damp;
    const speed = Math.hypot(point.vx, point.vy);
    if (speed > MAX_SPEED) {
      point.vx = (point.vx / speed) * MAX_SPEED;
      point.vy = (point.vy / speed) * MAX_SPEED;
    }
    const nextX = point.x + point.vx;
    const nextY = point.y + point.vy;
    if (nextX <= pad.x || nextX >= width - pad.x) point.vx = 0;
    if (nextY <= pad.top || nextY >= pad.limitY) point.vy = 0;
    point.x = clamp(nextX, pad.x, width - pad.x);
    point.y = clamp(nextY, pad.top, pad.limitY);
    energy += Math.abs(point.vx) + Math.abs(point.vy);
  }
  return energy;
}

function pullToSlot(link: Link): void {
  const host = pos.get(link.a);
  const worker = pos.get(link.b);
  if (!host || !worker) return;
  const theta = workerAngle(link.b);
  const targetX = host.x + Math.cos(theta) * WORKER_REST;
  const targetY = host.y + Math.sin(theta) * WORKER_REST;
  worker.vx += (targetX - worker.x) * SLOT_K;
  worker.vy += (targetY - worker.y) * SLOT_K;
}

function repel(keys: string[], cutoff: number, gain: number): void {
  const reach = cutoff * cutoff;
  for (let i = 0; i < keys.length; i += 1) {
    const a = pos.get(keys[i] ?? "");
    if (!a) continue;
    for (let j = i + 1; j < keys.length; j += 1) {
      const b = pos.get(keys[j] ?? "");
      if (!b) continue;
      let dx = a.x - b.x;
      let dy = a.y - b.y;
      let d2 = dx * dx + dy * dy;
      if (d2 < 0.01) {
        dx = 0.1;
        dy = 0;
        d2 = 0.01;
      }
      if (d2 >= reach) continue;
      const dist = Math.sqrt(d2);
      const force = gain / d2;
      const ux = (dx / dist) * force;
      const uy = (dy / dist) * force;
      a.vx += ux;
      a.vy += uy;
      b.vx -= ux;
      b.vy -= uy;
    }
  }
}

function spring(a: Point, b: Point, rest: number, k: number): void {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const dist = Math.hypot(dx, dy) || 1;
  const force = (dist - rest) * k;
  const ux = (dx / dist) * force;
  const uy = (dy / dist) * force;
  a.vx += ux;
  a.vy += uy;
  b.vx -= ux;
  b.vy -= uy;
}

function toScene(built: Built, width: number, height: number): Scene {
  const glyphs: Glyph[] = [];
  for (const body of built.bodies) {
    const point = pos.get(body.key);
    if (!point) continue;
    glyphs.push({
      key: body.key,
      kind: body.kind,
      id: body.id,
      x: round1(point.x),
      y: round1(point.y),
      label: body.label,
      sub: body.sub,
      title: body.title,
      color: body.color,
      off: body.off,
    });
  }
  for (const item of built.pinned) {
    glyphs.push({
      key: item.key,
      kind: "worker",
      id: item.id,
      x: item.x,
      y: item.y,
      label: "",
      sub: "",
      title: item.title,
      color: item.color,
      off: true,
    });
  }
  glyphs.sort((a, b) => kindRank(a.kind) - kindRank(b.kind) || a.key.localeCompare(b.key));

  const edges: Edge[] = [];
  for (const link of built.links) {
    if (link.kind === "attach") continue;
    const a = pos.get(link.a);
    const b = pos.get(link.b);
    if (!a || !b) continue;
    edges.push({
      key: link.key,
      kind: link.kind,
      d: curve(round1(a.x), round1(a.y), round1(b.x), round1(b.y), link.key),
    });
  }
  edges.sort((a, b) => a.key.localeCompare(b.key));
  return { w: width, h: height, glyphs, edges, hiddenOrphans: built.hiddenOrphans };
}

function publish(next: Scene): boolean {
  const visual = visualOf(next);
  if (visual === lastVisual) return true;
  lastVisual = visual;
  scene.value = next;
  return false;
}

function visualOf(next: Scene): string {
  const glyphs = next.glyphs.map((glyph) =>
    `${glyph.key}@${glyph.x},${glyph.y},${glyph.label},${glyph.sub},${glyph.color}`,
  );
  const edges = next.edges.map((edge) => edge.key);
  return `${next.w}x${next.h}#${next.hiddenOrphans}|${glyphs.join(";")}|${edges.join(";")}`;
}

function curve(x1: number, y1: number, x2: number, y2: number, key: string): string {
  const mx = (x1 + x2) / 2;
  const my = (y1 + y2) / 2;
  const dx = x2 - x1;
  const dy = y2 - y1;
  const len = Math.hypot(dx, dy) || 1;
  const bend = (unit(key) - 0.5) * 28;
  const cx = mx + (-dy / len) * bend;
  const cy = my + (dx / len) * bend;
  return `M${x1.toFixed(1)} ${y1.toFixed(1)} Q${cx.toFixed(1)} ${cy.toFixed(1)} ${x2.toFixed(1)} ${y2.toFixed(1)}`;
}

function buildSource(
  nodesIn: readonly NodeRecord[] | null | undefined,
  ticketsIn: readonly Ticket[] | null | undefined,
  dispatchesIn: readonly Dispatch[] | null | undefined,
  workersIn: readonly WorkerRecord[] | null | undefined,
): Source {
  const nodes = uniqueById(nodesIn);
  const ticketTotal = uniqueById(ticketsIn).length;
  const tickets = uniqueById(ticketsIn).slice(0, TICKET_CAP);
  const workers = uniqueById(workersIn);
  const nodeIds = new Set(nodes.map((node) => node.id));
  const ticketIds = new Set(tickets.map((ticket) => ticket.id));
  const seenDispatch = new Set<string>();
  const dispatches: Array<{ nodeId: string; ticketId: string }> = [];
  let hiddenDispatches = 0;
  for (const item of dispatchesIn ?? []) {
    if (!item.node_id || !item.ticket_id) continue;
    const key = `${item.node_id}|${item.ticket_id}`;
    if (seenDispatch.has(key)) continue;
    seenDispatch.add(key);
    if (!nodeIds.has(item.node_id) || !ticketIds.has(item.ticket_id)) {
      hiddenDispatches += 1;
      continue;
    }
    dispatches.push({ nodeId: item.node_id, ticketId: item.ticket_id });
  }
  return {
    nodes,
    tickets,
    workers,
    dispatches,
    hiddenDispatches,
    ticketTotal,
    empty: nodes.length === 0 && tickets.length === 0 && workers.length === 0,
  };
}

function signatureOf(data: Source): string {
  return [
    data.nodes.map((node) => node.id).sort().join(","),
    data.tickets.map((ticket) => ticket.id).sort().join(","),
    data.workers.map((worker) => `${worker.id}@${worker.node_id ?? ""}`).sort().join(","),
    data.dispatches.map((edge) => `${edge.nodeId}>${edge.ticketId}`).sort().join(","),
  ].join("#");
}

function labelsOf(data: Source): string {
  return [
    data.nodes.map((node) => `${node.id}|${node.name}|${node.host}|${node.status}`).join(","),
    data.tickets.map((ticket) => `${ticket.id}|${ticket.code}|${ticket.title}|${ticket.status}|${ticket.thread_id ?? ""}`).join(","),
    data.workers
      .map((worker) => `${worker.id}|${worker.state}|${worker.repo_target}|${worker.ticket_id ?? ""}`)
      .join(","),
  ].join(";");
}

function describeSelection(
  key: string | null,
  nodes: readonly NodeRecord[],
  tickets: readonly Ticket[],
  workers: readonly WorkerRecord[],
): { text: string; to: string } | null {
  if (!key) return null;
  const split = key.indexOf(":");
  const kind = key.slice(0, split);
  const id = key.slice(split + 1);
  if (kind === "node") {
    const node = nodes.find((item) => item.id === id);
    return node ? { text: nodeTitle(node), to: detailRoute("node", node.id) } : null;
  }
  if (kind === "worker") {
    const worker = workers.find((item) => item.id === id);
    if (!worker) return null;
    const nodeById = new Map(nodes.map((item) => [item.id, item]));
    const ticketById = new Map(tickets.map((item) => [item.id, item]));
    return { text: workerTitle(worker, nodeById, ticketById), to: detailRoute("worker", worker.id) };
  }
  return null;
}

function nodeTitle(node: NodeRecord): string {
  const name = node.name.trim() || node.id;
  const parts = [`节点 ${name}`, nodeTone(node.status).label];
  const host = node.host.trim();
  if (host) parts.push(host);
  if (name !== node.id) parts.push(node.id);
  return parts.join(" · ");
}

function ticketTitle(ticket: Ticket): string {
  const code = ticket.code.trim() || ticket.id;
  const parts = [`工单 ${code}`, ticketTone(ticket.status).label];
  const title = ticket.title.trim();
  if (title && title !== code) parts.push(title);
  return parts.join(" · ");
}

function workerTitle(
  worker: WorkerRecord,
  nodeById: ReadonlyMap<string, NodeRecord>,
  ticketById: ReadonlyMap<string, Ticket>,
): string {
  const node = worker.node_id ? nodeById.get(worker.node_id) : undefined;
  let where = "未关联节点";
  if (worker.node_id && node) where = `节点 ${node.name.trim() || node.id}`;
  else if (worker.node_id) where = "节点不在图中";
  const parts = [`Worker ${worker.id}`, where, workerStatusLabel(worker.state)];
  if (worker.repo_target) parts.push(worker.repo_target);
  if (worker.ticket_id) {
    const ticket = ticketById.get(worker.ticket_id);
    parts.push(ticket ? `工单 ${ticket.code.trim() || ticket.id}` : "工单未收入本图");
  }
  return parts.join(" · ");
}

function nodeTone(status: string): { label: string; color: string; off: boolean } {
  const value = status.trim().toLowerCase();
  if (value === "online") return { label: statusLabel("online"), color: "var(--accent)", off: false };
  if (value === "offline") return { label: statusLabel("offline"), color: "var(--bad)", off: true };
  return { label: statusLabel(value, "未知"), color: "var(--muted)", off: true };
}

function ticketTone(status: string): { label: string; color: string } {
  const value = status.trim().toLowerCase();
  const color =
    value === "review" || value === "revising"
      ? "var(--warn)"
      : value === "done"
        ? "var(--ok)"
        : value === "rejected"
          ? "var(--bad)"
          : value === "staged"
            ? "var(--info)"
            : "var(--muted)";
  switch (value) {
    case "review":
    case "revising":
    case "staged":
    case "running":
    case "done":
    case "rejected":
    case "assigned":
      return { label: ticketStatusLabel(value), color };
    case "pending":
      return { label: statusLabel(value), color };
    case "failed":
    case "error":
      return { label: statusLabel(value), color };
    default:
      return { label: statusLabel(value, "其他"), color };
  }
}

function uniqueById<T extends { id: string }>(rows: readonly T[] | null | undefined): T[] {
  const seen = new Set<string>();
  const out: T[] = [];
  for (const row of rows ?? []) {
    if (!row || typeof row.id !== "string" || row.id.length === 0 || seen.has(row.id)) continue;
    seen.add(row.id);
    out.push(row);
  }
  return out;
}

function workerAngle(key: string): number {
  // +y 向下。角度落在上半弧，躲开节点下方的文字。
  return Math.PI + unit(key) * Math.PI;
}

function initRank(kind: Kind): number {
  if (kind === "node") return 0;
  if (kind === "ticket") return 1;
  return 2;
}

function kindRank(kind: Kind): number {
  if (kind === "worker") return 0;
  if (kind === "ticket") return 1;
  return 2;
}

function clip(text: string, max: number): string {
  const chars = Array.from(text.trim());
  if (chars.length <= max) return chars.join("");
  return `${chars.slice(0, Math.max(1, max - 1)).join("")}…`;
}

function unit(text: string): number {
  let hash = 2166136261;
  for (let i = 0; i < text.length; i += 1) {
    hash ^= text.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return (hash >>> 0) / 4294967295;
}

function round1(value: number): number {
  return Math.round(value * 10) / 10;
}

function clamp(value: number, min: number, max: number): number {
  if (max < min) return (min + max) / 2;
  return Math.max(min, Math.min(max, value));
}
</script>

<template>
  <EmptyState v-if="empty" title="暂无拓扑数据" />
  <div v-else class="board">
    <div ref="mesh" class="mesh" :style="{ height: `${MESH_H}px` }">
      <div v-if="selection" class="info" role="status">
        <span class="info__text" :title="selection.text">{{ selection.text }}</span>
        <router-link :to="selection.to" class="info__link">打开详情 →</router-link>
      </div>
      <svg
        v-if="scene.w > 0"
        class="mesh__svg"
        :viewBox="`0 0 ${scene.w} ${scene.h}`"
        :width="scene.w"
        :height="scene.h"
        role="group"
        aria-label="拓扑图"
        @keydown.esc.prevent="clearSelection"
      >
        <rect class="backdrop" :width="scene.w" :height="scene.h" @click="clearSelection" />
        <path
          v-for="edge in scene.edges"
          :key="edge.key"
          class="edge edge--dispatch"
          :d="edge.d"
        />
        <g
          v-for="glyph in scene.glyphs"
          :key="glyph.key"
          class="glyph"
          :class="[
            `glyph--${glyph.kind}`,
            { 'is-off': glyph.off, 'is-selected': selectedKey === glyph.key },
          ]"
          :style="{ color: glyph.color }"
          :transform="`translate(${glyph.x} ${glyph.y})`"
          role="button"
          tabindex="0"
          :aria-label="glyph.title"
          @click.stop="pick(glyph)"
          @dblclick.stop="openDetail(glyph)"
          @keydown.enter.prevent.stop="pick(glyph)"
          @keydown.space.prevent.stop="pick(glyph)"
        >
          <title>{{ glyph.title }}</title>
          <circle v-if="glyph.kind === 'node'" class="mark" r="11" />
          <rect v-else-if="glyph.kind === 'ticket'" class="box" x="-8" y="-8" width="16" height="16" rx="3" />
          <template v-else>
            <circle class="hit" r="10" />
            <circle class="dot" r="4.2" />
          </template>
          <text
            v-if="glyph.kind === 'node' && glyph.label"
            class="on-mark"
            text-anchor="middle"
            dominant-baseline="central"
          >{{ Array.from(glyph.label)[0] }}</text>
          <circle v-if="selectedKey === glyph.key" class="ring" :r="glyph.kind === 'worker' ? 9 : 16" />
          <text v-if="glyph.label" class="nlabel" y="24" text-anchor="middle">{{ glyph.label }}</text>
          <text v-if="glyph.sub" class="nsub" y="36" text-anchor="middle">{{ glyph.sub }}</text>
        </g>
      </svg>
    </div>
    <div class="legend">
      <span class="legend__item">
        <svg class="legend__icon legend__icon--node" width="16" height="16" viewBox="-8 -8 16 16" aria-hidden="true">
          <circle class="mark" r="6" />
        </svg>
        节点 · 在线
      </span>
      <span class="legend__item">
        <svg class="legend__icon legend__icon--off" width="16" height="16" viewBox="-8 -8 16 16" aria-hidden="true">
          <circle class="mark" r="6" />
        </svg>
        离线
      </span>
      <span class="legend__item">
        <svg class="legend__icon legend__icon--ticket" width="16" height="16" viewBox="-8 -8 16 16" aria-hidden="true">
          <rect class="box" x="-6" y="-6" width="12" height="12" rx="2" />
        </svg>
        工单
      </span>
      <span class="legend__item">
        <svg class="legend__icon legend__icon--worker" width="16" height="16" viewBox="-8 -8 16 16" aria-hidden="true">
          <circle class="dot" r="4.2" />
        </svg>
        Worker
      </span>
      <span class="legend__item">
        <svg class="legend__icon legend__icon--line" width="28" height="8" viewBox="0 0 28 8" aria-hidden="true">
          <line class="edge edge--dispatch" x1="0" y1="4" x2="28" y2="4" />
        </svg>
        实线派单 · 节点到工单
      </span>
      <p class="legend__hint">点击工单打开详情，点击节点或 Worker 查看信息并可进入详情（双击直达）</p>
    </div>
    <p v-if="footnote" class="note">{{ footnote }}</p>
  </div>
</template>

<style scoped>
.board {
  width: 100%;
  max-width: 100%;
  min-width: 0;
  background: var(--bg-elevated);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-1);
}

.mesh {
  position: relative;
  width: 100%;
  max-width: 100%;
  min-width: 0;
  overflow: hidden;
  background: transparent;
}

.mesh__svg {
  display: block;
  width: 100%;
  max-width: 100%;
  height: 100%;
  overflow: hidden;
}

.backdrop {
  fill: transparent;
}

.edge {
  fill: none;
  stroke: var(--line-strong);
  stroke-width: 1;
  pointer-events: none;
}

.edge--dispatch {
  stroke: var(--line-strong);
}

.glyph {
  cursor: pointer;
  pointer-events: bounding-box;
}

.glyph:focus {
  outline: none;
}

.glyph:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.mark,
.box,
.dot {
  fill: currentColor;
  stroke: transparent;
  stroke-width: 2px;
}

.glyph:hover .mark,
.glyph:hover .box,
.glyph:hover .dot,
.glyph:focus-visible .mark,
.glyph:focus-visible .box,
.glyph:focus-visible .dot,
.glyph.is-selected .mark,
.glyph.is-selected .box,
.glyph.is-selected .dot {
  stroke: var(--accent);
}

.glyph--worker.is-off .dot {
  opacity: 0.55;
}

.hit,
.ring,
.on-mark,
.nlabel,
.nsub {
  pointer-events: none;
}

.hit {
  fill: transparent;
}

.ring {
  fill: none;
  stroke: none;
}

.on-mark {
  fill: var(--bg-elevated);
  font-family: var(--sans);
  font-size: 11px;
  font-weight: 600;
}

.nlabel,
.nsub {
  fill: var(--muted);
  font-family: var(--sans);
  font-size: 11px;
  text-anchor: middle;
}

.info {
  position: absolute;
  z-index: 1;
  top: 8px;
  right: 12px;
  left: 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin: 0;
  padding: 6px 8px 6px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: color-mix(in srgb, var(--bg-elevated) 92%, transparent);
  color: var(--text);
  font-size: 12px;
  letter-spacing: 0;
  pointer-events: none;
}

.info__text {
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.info__link {
  flex: 0 0 auto;
  padding: 4px 10px;
  border: 1px solid var(--line-strong);
  border-radius: 8px;
  background: var(--bg-elevated);
  color: var(--accent);
  font: 500 12px/1.4 var(--sans);
  text-decoration: none;
  pointer-events: auto;
}

.info__link:hover,
.info__link:focus-visible {
  border-color: var(--accent);
  color: var(--accent);
}

.info__link:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.legend,
.note {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 16px;
  max-width: 100%;
  min-width: 0;
  margin: 0;
  padding: 10px 14px;
  border-top: 1px solid var(--line);
  color: var(--muted);
  font-size: 12px;
}

.note {
  display: block;
  padding-top: 0;
  border-top: none;
  overflow-wrap: anywhere;
}

.legend__item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}

.legend__icon {
  display: block;
  flex: 0 0 auto;
  overflow: visible;
  color: var(--muted);
}

.legend__icon .mark,
.legend__icon .box,
.legend__icon .dot {
  stroke-width: 0;
}

.legend__icon--node {
  color: var(--accent);
}

.legend__icon--off {
  color: var(--bad);
}

.legend__icon--worker {
  color: var(--violet);
}

.legend__icon--line {
  color: var(--line-strong);
}

.legend__hint {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}
</style>
