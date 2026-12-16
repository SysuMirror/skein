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

export function activeDispatches(dispatches: Dispatch[]): Dispatch[] {
  return dispatches.filter((item) =>
    ["pending", "created", "dispatched", "running"].includes(item.state),
  );
}

export function dedupeStuck(signals: Signal[]): Signal[] {
  const seen = new Set<string>();
  return signals
    .filter((item) =>
      [
        "dispatch_timeout",
        "dispatch_stalled",
        "dispatch_failed",
        "node_offline_with_work",
      ].includes(item.kind),
    )
    .filter((item) => {
      const key = `${item.ticket_id ?? ""}:${item.id}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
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

