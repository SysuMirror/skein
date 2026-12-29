import type { AgentQuestion, AgentThread, AgentThreadDetail, ThreadWork } from "./coreApi";

export type HistoryThread = AgentThread;

// The user request and the reply can belong to the same event. Show each work once.
export function linkedWorks(thread: AgentThreadDetail | null) {
  const messageIds = new Map<string, string>();
  for (const message of thread?.messages ?? []) {
    if (message.event_id) messageIds.set(message.event_id, message.id);
  }
  const linked = new Map<string, ThreadWork[]>();
  for (const work of thread?.works ?? []) {
    const id = messageIds.get(work.origin_event_id);
    if (!id) continue;
    const tasks = linked.get(id) ?? [];
    tasks.push(work);
    linked.set(id, tasks);
  }
  return linked;
}

export function questionState(question: AgentQuestion | null, answers: string[], text: string) {
  const selection = question?.options.find(option => option.label === answers[0]);
  const needsNote = !!question?.report_id && selection?.decision === "request_changes";
  const complete = question?.report_id
    ? answers.length === 1 && !!selection?.decision && (!needsNote || !!text.trim())
    : !!question && (answers.length > 0 || !!text.trim());
  return { complete, needsNote };
}

export function filterHistory(threads: HistoryThread[], search: string, archived: boolean) {
  const needle = search.trim().toLowerCase();
  return threads.filter(t => {
    if (!archived && t.archived_at) return false;
    return !needle || [t.title, t.summary,
      ...(t.sessions ?? []).map(s => `${s.code} ${s.title}`),
    ].join(" ").toLowerCase().includes(needle);
  });
}
