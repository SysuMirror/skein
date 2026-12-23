import { request } from "./api";

/**
 * The Super Agent core's HTTP surface (`/internal/agent/*`): the control plane's only
 * core.
 */

export interface AgentState {
  running: boolean;
  driver: string;
  model: string;
  pending_events: number;
  failed_events: number;
  workers: number;
  open_reports: number;
  works: Record<string, number>;
}

export interface AgentScope {
  allow?: string[];
  deny?: string[];
}

export interface AgentWork {
  id: string;
  code: string;
  thread_id: string;
  title: string;
  summary: string;
  status: string;
  acceptance: string[];
  scope: AgentScope;
  plan_first: boolean;
  created_at: number;
  updated_at: number;
}

export interface AgentSession {
  id: string;
  work_id: string;
  status: string;
  branch: string;
  head_sha: string;
  summary: string;
  created_at: number;
  updated_at: number;
}

export interface AgentReport {
  id: string;
  work_id: string;
  session_id: string;
  kind: string;
  summary: string;
  proposal: Record<string, unknown>;
  needs_decision: boolean;
  status: string;
  decision: string;
  decision_note: string;
  decided_by: string;
  decided_at: number | null;
  created_at: number;
  updated_at: number;
  work_code?: string;
}

export interface AgentVerification {
  state?: string;
  command?: string;
  exit_code?: number | null;
  log_tail?: string;
  rerun?: {
    state?: string;
    command?: string;
    exit_code?: number | null;
    log_tail?: string;
    by?: string;
    at?: number;
  };
}

export interface AgentSubmission {
  id: string;
  work_id: string;
  session_id: string;
  branch: string;
  head_sha: string;
  changed_files: string[];
  verification: AgentVerification & Record<string, unknown>;
  summary: string;
  status: string;
  reviewed_by: string;
  review_note: string;
  reviewed_at: number | null;
  created_at: number;
  updated_at: number;
}

export interface AgentDecision {
  id: string;
  event_id: string;
  work_id: string;
  session_id: string;
  report_id: string;
  actor: string;
  action: string;
  args: Record<string, unknown>;
  result: Record<string, unknown>;
  created_at: number;
}

export interface AgentEvent {
  id: string;
  source: string;
  type: string;
  thread_id: string;
  actor: string;
  text: string;
  payload: Record<string, unknown>;
  status: string;
  created_at: number;
  updated_at: number;
}

export interface AgentThread {
  id: string;
  channel: string;
  external_key: string;
  title: string;
  created_at: number;
  updated_at: number;
}

export interface AgentMessage {
  id: string;
  thread_id: string;
  role: string;
  content: string;
  channel: string;
  event_id: string;
  created_at: number;
}

export interface AgentMemory {
  id: string;
  scope: string;
  scope_id: string;
  content: string;
  tags: string[];
  created_at: number;
  updated_at: number;
}

export interface AgentWorkDetail {
  work: AgentWork;
  sessions: AgentSession[];
  reports: AgentReport[];
  latest_submission: AgentSubmission | null;
  decisions: AgentDecision[];
}

export interface AgentChatResult {
  reply: string;
  event: AgentEvent;
  thread_id: string;
}

export interface AgentActionAck {
  ok?: boolean;
  work_id: string;
  work_code: string;
  work_status: string;
  session_id: string;
  session_status?: string;
}

function withQuery(path: string, params: Record<string, string | number | undefined>): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") query.set(key, String(value));
  }
  const text = query.toString();
  return text ? `${path}?${text}` : path;
}

export function fetchAgentState(): Promise<AgentState> {
  return request<AgentState>("/internal/agent/state");
}

export function fetchAgentWorks(params?: {
  status?: string;
  limit?: number;
}): Promise<{ works: AgentWork[] }> {
  return request<{ works: AgentWork[] }>(
    withQuery("/internal/agent/works", {
      status: params?.status,
      limit: params?.limit ?? 100,
    }),
  );
}

export function fetchAgentWork(ref: string): Promise<AgentWorkDetail> {
  return request<AgentWorkDetail>(`/internal/agent/works/${encodeURIComponent(ref)}`);
}

export function fileAgentWork(payload: {
  title: string;
  summary?: string;
  acceptance?: string[];
  scope?: AgentScope;
  plan_first?: boolean;
  thread_key?: string;
}): Promise<AgentWork> {
  return request<AgentWork>("/internal/agent/works", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function dispatchAgentWork(ref: string): Promise<AgentActionAck> {
  return request<AgentActionAck>(`/internal/agent/works/${encodeURIComponent(ref)}/dispatch`, {
    method: "POST",
  });
}

export function steerAgentWork(ref: string, text: string): Promise<AgentActionAck & { text: string }> {
  return request<AgentActionAck & { text: string }>(
    `/internal/agent/works/${encodeURIComponent(ref)}/steer`,
    { method: "POST", body: JSON.stringify({ text }) },
  );
}

export function cancelAgentWork(ref: string, note = ""): Promise<AgentActionAck> {
  return request<AgentActionAck>(`/internal/agent/works/${encodeURIComponent(ref)}/cancel`, {
    method: "POST",
    body: JSON.stringify({ note }),
  });
}

export function rerunAgentVerification(ref: string): Promise<{
  ok: boolean;
  work_id: string;
  work_code: string;
  work_status: string;
  submission: AgentSubmission;
  verification: NonNullable<AgentVerification["rerun"]>;
}> {
  return request(`/internal/agent/works/${encodeURIComponent(ref)}/verify`, {
    method: "POST",
  });
}

export function reviewAgentWork(
  ref: string,
  decision: "approve" | "reject" | "request_changes",
  note = "",
): Promise<{
  ok: boolean;
  work_id: string;
  work_code: string;
  work_status: string;
  submission: AgentSubmission;
  resumed?: boolean;
}> {
  return request(`/internal/agent/works/${encodeURIComponent(ref)}/review`, {
    method: "POST",
    body: JSON.stringify({ decision, note }),
  });
}

export function fetchAgentReports(): Promise<{ reports: AgentReport[] }> {
  return request<{ reports: AgentReport[] }>("/internal/agent/reports");
}

export function decideAgentReport(
  reportId: string,
  decision: "approve" | "reject" | "request_changes",
  note = "",
): Promise<{
  ok: boolean;
  report: AgentReport;
  work_id: string;
  work_code: string;
  work_status: string;
  session_id: string;
  session_status: string;
  resumed: boolean;
}> {
  return request(`/internal/agent/reports/${encodeURIComponent(reportId)}/decision`, {
    method: "POST",
    body: JSON.stringify({ decision, note }),
  });
}

export function fetchAgentEvents(limit = 50): Promise<{ events: AgentEvent[] }> {
  return request<{ events: AgentEvent[] }>(withQuery("/internal/agent/events", { limit }));
}

export function retryAgentEvent(eventId: string): Promise<{ ok: boolean; event: AgentEvent }> {
  return request<{ ok: boolean; event: AgentEvent }>(
    `/internal/agent/events/${encodeURIComponent(eventId)}/retry`,
    { method: "POST" },
  );
}

export function fetchAgentDecisions(params?: {
  work?: string;
  limit?: number;
}): Promise<{ decisions: AgentDecision[] }> {
  return request<{ decisions: AgentDecision[] }>(
    withQuery("/internal/agent/decisions", {
      work: params?.work,
      limit: params?.limit ?? 80,
    }),
  );
}

export function fetchAgentThreads(limit = 50): Promise<{ threads: AgentThread[] }> {
  return request<{ threads: AgentThread[] }>(withQuery("/internal/agent/threads", { limit }));
}

export function fetchAgentThreadMessages(
  threadId: string,
  limit = 200,
): Promise<{ messages: AgentMessage[] }> {
  return request<{ messages: AgentMessage[] }>(
    withQuery(`/internal/agent/threads/${encodeURIComponent(threadId)}/messages`, { limit }),
  );
}

export function sendAgentChat(message: string, threadKey = "primary"): Promise<AgentChatResult> {
  return request<AgentChatResult>("/internal/agent/chat", {
    method: "POST",
    body: JSON.stringify({ message, thread_key: threadKey }),
  });
}

export function fetchAgentMemories(params?: {
  query?: string;
  scope?: string;
  limit?: number;
}): Promise<{ memories: AgentMemory[] }> {
  return request<{ memories: AgentMemory[] }>(
    withQuery("/internal/agent/memories", {
      query: params?.query,
      scope: params?.scope,
      limit: params?.limit ?? 50,
    }),
  );
}

export function rememberAgentMemory(payload: {
  content: string;
  scope: "global" | "thread" | "work";
  scope_id?: string;
  tags?: string[];
}): Promise<{ memory: AgentMemory }> {
  return request<{ memory: AgentMemory }>("/internal/agent/memories", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function forgetAgentMemory(id: string): Promise<{ ok: boolean; id: string }> {
  return request<{ ok: boolean; id: string }>(
    `/internal/agent/memories/${encodeURIComponent(id)}`,
    { method: "DELETE" },
  );
}
