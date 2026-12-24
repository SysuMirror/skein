import type { ProjectInfo } from "./api";
import type { AgentThread } from "./coreApi";

export type HistoryThread = AgentThread & { project: ProjectInfo };

// A dynamic catalog may coexist with a separate, unnamed default agent.
export function chatProjects(projects: ProjectInfo[]): ProjectInfo[] {
  if (projects.some(p => p.default)) return projects;
  return [{ id: "", title: "通用对话", default: true }, ...projects];
}

export async function collectHistory(
  projects: ProjectInfo[],
  load: (project: string) => Promise<{ threads: AgentThread[] }>,
) {
  const results = await Promise.allSettled(projects.map(p => load(p.id)));
  const threads: HistoryThread[] = [];
  const missing: ProjectInfo[] = [];
  for (const [index, result] of results.entries()) {
    const project = projects[index];
    if (result.status === "rejected") {
      missing.push(project);
    } else {
      for (const thread of result.value.threads) threads.push({ ...thread, project });
    }
  }
  if (results.length && missing.length === projects.length && results[0].status === "rejected") {
    throw results[0].reason;
  }
  threads.sort((a, b) => b.last_message_at - a.last_message_at || b.created_at - a.created_at);
  return { threads, missing };
}

export function filterHistory(threads: HistoryThread[], search: string, scope: string, archived: boolean) {
  const needle = search.trim().toLowerCase();
  return threads.filter(t => {
    if (scope !== "*" && t.project.id !== scope) return false;
    if (!archived && t.archived_at) return false;
    return !needle || [t.project.title, t.title, t.summary,
      ...(t.sessions ?? []).map(s => `${s.code} ${s.title}`),
    ].join(" ").toLowerCase().includes(needle);
  });
}

export function chatDestination(from: string, project: string, id: string) {
  const url = new URL(from);
  if (project) url.searchParams.set("project", project);
  else url.searchParams.delete("project");
  url.hash = "/chat/" + encodeURIComponent(id);
  return url.href;
}
