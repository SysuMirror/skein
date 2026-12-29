import type { AgentThread } from "./coreApi";

export type HistoryThread = AgentThread;

export function filterHistory(threads: HistoryThread[], search: string, archived: boolean) {
  const needle = search.trim().toLowerCase();
  return threads.filter(t => {
    if (!archived && t.archived_at) return false;
    return !needle || [t.title, t.summary,
      ...(t.sessions ?? []).map(s => `${s.code} ${s.title}`),
    ].join(" ").toLowerCase().includes(needle);
  });
}
