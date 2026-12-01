import type { Dispatch, Signal, Ticket, Topology, TriggerRecord } from "./api";

export interface HomeEvent {
  id: string;
  at: number;
  kind: "feedback" | "dispatch" | "review";
  state: string;
  ticketId?: string;
  ticketCode?: string;
  source?: string;
  nodeId?: string;
  repoTarget?: string;
  text: string;
}

export interface DeliveryBucket {
  start: number;
  count: number;
}

export function startOfDay(now = Date.now() / 1000): number {
  const date = new Date(now * 1000);
  date.setHours(0, 0, 0, 0);
  return date.getTime() / 1000;
}

export function activeDispatches(dispatches: Dispatch[]): Dispatch[] {
  return dispatches.filter((item) =>
    ["pending", "created", "dispatched", "running"].includes(item.state),
  );
}

export function dedupeStuck(signals: Signal[]): Signal[] {
  const seen = new Set<string>();
  return signals
    .filter((item) =>
      ["dispatch_timeout", "dispatch_failed", "node_offline_with_work"].includes(item.kind),
    )
    .filter((item) => {
      const key = `${item.ticket_id ?? ""}:${item.id}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
}

export function runningTickets(tickets: Ticket[]): Ticket[] {
  return tickets
    .filter((ticket) => ticket.status === "assigned" || ticket.status === "running")
    .sort((a, b) => b.updated_at - a.updated_at);
}

export function deliveryBuckets(
  dispatches: Dispatch[],
  now = Date.now() / 1000,
  hours = 12,
  bucketHours = 2,
): DeliveryBucket[] {
  const bucketSeconds = bucketHours * 3600;
  const start = Math.floor((now - hours * 3600) / bucketSeconds) * bucketSeconds;
  const buckets: DeliveryBucket[] = [];
  for (let index = 0; index < hours / bucketHours; index += 1) {
    buckets.push({ start: start + index * bucketSeconds, count: 0 });
  }
  for (const dispatch of dispatches) {
    if (dispatch.state !== "done") continue;
    if (dispatch.updated_at < buckets[0].start) continue;
    const index = Math.min(
      buckets.length - 1,
      Math.floor((dispatch.updated_at - buckets[0].start) / bucketSeconds),
    );
    if (index >= 0) buckets[index].count += 1;
  }
  return buckets;
}

export function buildActivity(
  tickets: Ticket[],
  triggers: TriggerRecord[],
  topology: Topology | null,
  limit = 8,
): HomeEvent[] {
  const byId = new Map(tickets.map((ticket) => [ticket.id, ticket]));
  const events: HomeEvent[] = [];

  for (const trigger of triggers) {
    const ticket = trigger.ticket_id ? byId.get(trigger.ticket_id) : undefined;
    events.push({
      id: `trigger-${trigger.id}`,
      at: trigger.created_at,
      kind: "feedback",
      state: trigger.state,
      ticketId: trigger.ticket_id ?? undefined,
      ticketCode: ticket?.code,
      source: trigger.source,
      text: ticket?.title || trigger.text || "一条新反馈",
    });
  }

  const seenDispatch = new Set<string>();
  for (const dispatch of topology?.dispatches ?? []) {
    if (seenDispatch.has(dispatch.ticket_id)) continue;
    seenDispatch.add(dispatch.ticket_id);
    const ticket = byId.get(dispatch.ticket_id);
    events.push({
      id: `dispatch-${dispatch.id}`,
      at: dispatch.updated_at,
      kind: "dispatch",
      state: dispatch.state,
      ticketId: dispatch.ticket_id,
      ticketCode: ticket?.code,
      nodeId: dispatch.node_id,
      repoTarget: dispatch.repo_target,
      text: ticket?.title || `派给 ${dispatch.repo_target || "仓库"}`,
    });
  }

  for (const ticket of tickets) {
    if (ticket.status !== "done" && ticket.status !== "rejected") continue;
    events.push({
      id: `ticket-${ticket.id}-${ticket.status}`,
      at: ticket.updated_at,
      kind: "review",
      state: ticket.status,
      ticketId: ticket.id,
      ticketCode: ticket.code,
      source: ticket.source,
      text: ticket.title,
    });
  }

  return events.sort((a, b) => b.at - a.at).slice(0, limit);
}

export function countToday(
  tickets: Ticket[],
  triggers: TriggerRecord[],
  now = Date.now() / 1000,
): { accepted: number; rejected: number; feedback: number } {
  const since = startOfDay(now);
  let accepted = 0;
  let rejected = 0;
  for (const ticket of tickets) {
    if (ticket.updated_at < since) continue;
    if (ticket.status === "done") accepted += 1;
    else if (ticket.status === "rejected") rejected += 1;
  }
  return {
    accepted,
    rejected,
    feedback: triggers.filter((trigger) => trigger.created_at >= since).length,
  };
}
