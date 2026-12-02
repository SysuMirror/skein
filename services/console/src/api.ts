import { useConsoleStore } from "./store";

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export interface Ticket {
  id: string;
  code: string;
  thread_id: string;
  title: string;
  summary: string;
  source: string;
  external_id: string;
  requester: string;
  status: string;
  public_status: string;
  created_at: number;
  updated_at: number;
}

export interface TriggerRecord {
  id: string;
  source: string;
  external_id: string;
  connector_id: string;
  thread_id: string;
  actor: string;
  text: string;
  mentioned: number;
  state: string;
  reason: string;
  ticket_id: string | null;
  worker_id: string | null;
  created_at: number;
  updated_at: number;
}

/** @deprecated use TriggerRecord */
export type ControlEvent = TriggerRecord;

export interface Dispatch {
  id: string;
  ticket_id: string;
  node_id: string;
  worker_id: string;
  repo_target: string;
  state: string;
  attempt: number;
  detail: string;
  progress: unknown;
  result: unknown;
  session_id: string;
  head_sha: string;
  pushed: boolean;
  push_error: string;
  pr_url: string;
  pr_base: string;
  created_at: number;
  updated_at: number;
}

export interface WorkerRecord {
  id: string;
  node_id: string;
  repo_target: string;
  ticket_id: string | null;
  thread_id: string | null;
  agent_session_id: string;
  branch: string;
  head_sha: string;
  state: string;
  last_seen: number;
  created_at: number;
  updated_at: number;
}

export interface VerificationRecord {
  id: string;
  ticket_id: string;
  dispatch_id: string;
  head_sha: string;
  state: string;
  command: string;
  exit_code: number | null;
  log_tail: string;
  started_at: number | null;
  finished_at: number | null;
  created_at: number;
}

export interface Receipt {
  ticket_id: string;
  dispatch_id: string;
  state: string;
  reported_by?: string;
  command: string;
  exit_code: number | null;
  log_tail: string;
  head_sha: string;
  branch: string;
  base_commit: string;
  commits: string;
  diffstat: string;
  pushed: boolean;
  push_error: string;
  recovered?: boolean;
  pr_url: string;
  pr_base: string;
}

export interface ThreadRecord {
  id: string;
  source: string;
  thread_key: string;
  created_at: number;
  updated_at: number;
}

/** The exact delivery a reviewer is looking at: dispatch and head come from one selection. */
export interface ReviewCandidate {
  ticket_id: string;
  dispatch_id: string;
  head_sha: string;
}

/** The write subscription currently held for this ticket, if any. */
export interface ReviewSubscription {
  worker_id: string;
  ticket_id: string;
  thread_id: string;
  mode: string;
  state: string;
  worker_state: string;
}

/** Server-side review policy and candidate for this ticket at read time. */
export interface ReviewPolicy {
  require_verification: boolean;
  pending_followup: boolean;
  verification_state: string;
  candidate: ReviewCandidate | null;
  subscription: ReviewSubscription | null;
}

export interface TicketDetailResponse {
  ticket: Ticket;
  thread: ThreadRecord | null;
  triggers: TriggerRecord[];
  dispatches: Dispatch[];
  workers: WorkerRecord[];
  verifications: VerificationRecord[];
  receipt: Receipt | null;
  review: ReviewPolicy;
}

export interface Signal {
  kind: string;
  id: string;
  ticket_id?: string;
  node_id?: string;
  age_s?: number;
  detail?: string | null;
}

export interface NodeRecord {
  id: string;
  name: string;
  host: string;
  repo_targets: string[];
  capabilities: string[];
  status: string;
  max_workers: number;
  last_seen: number;
}

export interface Summary {
  triggers: { total: number; by_state: Record<string, number> };
  threads: number;
  tickets: { total: number; by_status: Record<string, number> };
  workers: { by_state: Record<string, number> };
  verifications: { by_state: Record<string, number> };
  router: { turns: number };
  outbox: { by_state: Record<string, number> };
}

export interface WorkerTurn {
  turn_index: number;
  sha256: string;
  bytes: number;
  head_sha: string | null;
  branch: string | null;
  created_at: number;
  text?: string;
}

export interface WorkerDetailResponse {
  worker: WorkerRecord;
  dispatch: Dispatch | null;
  turns: WorkerTurn[];
}

export interface ThreadDetailResponse {
  thread: ThreadRecord;
  triggers: TriggerRecord[];
  tickets: Ticket[];
}

export interface Topology {
  nodes: NodeRecord[];
  tickets: Ticket[];
  dispatches: Dispatch[];
  workers: WorkerRecord[];
}

export interface TicketList {
  tickets: Ticket[];
}

export interface TriggerList {
  triggers: TriggerRecord[];
}

export interface SignalList {
  signals: Signal[];
}

export interface NodeList {
  nodes: NodeRecord[];
}

export interface WorkerList {
  workers: WorkerRecord[];
}

export interface VerificationList {
  verifications: VerificationRecord[];
}

async function detailOf(response: Response): Promise<string> {
  const fallback = `HTTP ${response.status}`;
  try {
    const body: unknown = await response.json();
    if (body && typeof body === "object" && "detail" in body) {
      const detail = (body as { detail: unknown }).detail;
      if (typeof detail === "string" && detail.trim()) return detail;
      if (detail && typeof detail === "object" && "message" in detail) {
        const message = (detail as { message: unknown }).message;
        if (typeof message === "string" && message.trim()) return message;
      }
    }
  } catch {
    return fallback;
  }
  return fallback;
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Content-Type", "application/json");

  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers,
      cache: "no-store",
      credentials: "same-origin",
    });
  } catch {
    throw new ApiError(0, "网络错误：无法连接控制面");
  }

  if (response.status === 401) {
    useConsoleStore().clearConnection();
    throw new ApiError(401, "会话已失效，请重新登录");
  }

  if (!response.ok) {
    throw new ApiError(response.status, await detailOf(response));
  }

  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

function withQuery(path: string, query: URLSearchParams): string {
  const text = query.toString();
  return text ? `${path}?${text}` : path;
}

export function fetchSummary(): Promise<Summary> {
  return request<Summary>("/internal/summary");
}

export function fetchTickets(params?: { status?: string; limit?: number }): Promise<TicketList> {
  const query = new URLSearchParams();
  if (params?.status) query.set("status", params.status);
  if (params?.limit != null) query.set("limit", String(params.limit));
  return request<TicketList>(withQuery("/internal/tickets", query));
}

export function fetchTicket(id: string): Promise<TicketDetailResponse> {
  return request<TicketDetailResponse>(`/internal/tickets/${encodeURIComponent(id)}`);
}

export function fetchTriggers(params?: {
  state?: string;
  source?: string;
  limit?: number;
}): Promise<TriggerList> {
  const query = new URLSearchParams();
  if (params?.state) query.set("state", params.state);
  if (params?.source) query.set("source", params.source);
  if (params?.limit != null) query.set("limit", String(params.limit));
  return request<TriggerList>(withQuery("/internal/triggers", query));
}

export function createManualTicket(payload: {
  title: string;
  text?: string;
}): Promise<{ created: boolean; trigger_id: string; state: string; ticket_id: string; direct: boolean }> {
  return request("/internal/tickets", { method: "POST", body: JSON.stringify(payload) });
}

export function createTrigger(payload: {
  source: string;
  external_id: string;
  thread_key?: string;
  title: string;
  text: string;
  mentioned?: boolean;
  actor?: string;
}): Promise<{ created: boolean; trigger_id: string; state: string; ticket_id: string; direct: boolean }> {
  return request("/internal/triggers", { method: "POST", body: JSON.stringify(payload) });
}

export function fetchSignals(): Promise<SignalList> {
  return request<SignalList>("/internal/signals");
}

export function fetchNodes(): Promise<NodeList> {
  return request<NodeList>("/internal/nodes");
}

export function fetchWorkers(params?: {
  state?: string;
  ticket_id?: string;
  limit?: number;
}): Promise<WorkerList> {
  const query = new URLSearchParams();
  if (params?.state) query.set("state", params.state);
  if (params?.ticket_id) query.set("ticket_id", params.ticket_id);
  if (params?.limit != null) query.set("limit", String(params.limit));
  return request<WorkerList>(withQuery("/internal/workers", query));
}

export function fetchWorker(id: string): Promise<WorkerDetailResponse> {
  return request<WorkerDetailResponse>(`/internal/workers/${encodeURIComponent(id)}`);
}

export function fetchVerifications(ticketId = "", limit = 200): Promise<VerificationList> {
  const query = new URLSearchParams();
  if (ticketId) query.set("ticket_id", ticketId);
  query.set("limit", String(limit));
  return request<VerificationList>(withQuery("/internal/verifications", query));
}

export function fetchThread(id: string): Promise<ThreadDetailResponse> {
  return request<ThreadDetailResponse>(`/internal/threads/${encodeURIComponent(id)}`);
}

export function fetchTopology(): Promise<Topology> {
  return request<Topology>("/internal/topology");
}

export function dispatchTicket(id: string, repoTarget: string): Promise<{ ok: boolean; reason?: string }> {
  return request(`/internal/tickets/${encodeURIComponent(id)}/dispatch?repo_target=${encodeURIComponent(repoTarget)}`, {
    method: "POST",
  });
}

export function cancelTicket(id: string): Promise<{ cancelled: boolean }> {
  return request(`/internal/tickets/${encodeURIComponent(id)}/cancel`, { method: "POST" });
}

export interface ReviewCandidateInput {
  dispatchId: string;
  headSha: string;
}

export function reviewTicket(
  id: string,
  decision: "approve" | "reject",
  candidate: ReviewCandidateInput,
): Promise<{ ticket_id: string; status: string }> {
  // Send both fields even when empty: an explicit empty candidate asserts that there was
  // no candidate at confirmation time, while an omitted field means an older client.
  const body = {
    decision,
    dispatch_id: candidate.dispatchId,
    head_sha: candidate.headSha,
  };
  return request(`/internal/tickets/${encodeURIComponent(id)}/review`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export interface SessionUser {
  sub: string;
  name: string;
  email: string;
  picture: string;
  groups?: string[];
  admin?: boolean;
  role?: string | null;
}

export interface SessionInfo {
  provider: string;
  login_url: string;
  logout_url: string;
  user?: SessionUser;
  permissions?: string[];
}

export async function probeSession(): Promise<SessionInfo> {
  return request<SessionInfo>("/api/session");
}

export async function logoutRequest(): Promise<{ ok: boolean; logout_url?: string }> {
  return request<{ ok: boolean; logout_url?: string }>("/api/session/logout", {
    method: "POST",
  });
}

export interface ConnectorRecord {
  id: string;
  name: string;
  purpose: string;
  source: string;
  callback_url: string;
  callback_secret_set: boolean;
  created_via: string;
  created_by: string;
  created_at: number;
  last_used_at: number | null;
  revoked_at: number | null;
  rotated_at: number | null;
}

export interface IssuedConnector {
  connector: ConnectorRecord;
  key?: string;
  callback_secret?: string;
}

export function fetchConnectors(): Promise<{ connectors: ConnectorRecord[] }> {
  return request<{ connectors: ConnectorRecord[] }>("/internal/connectors");
}

export function issueConnector(payload: {
  name: string;
  purpose?: string;
  source?: string;
  callback_url?: string;
}): Promise<IssuedConnector> {
  return request<IssuedConnector>("/internal/connectors", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function rotateConnector(id: string): Promise<IssuedConnector> {
  return request<IssuedConnector>(`/internal/connectors/${encodeURIComponent(id)}/rotate`, {
    method: "POST",
  });
}

export function revokeConnector(id: string): Promise<{ connector: ConnectorRecord }> {
  return request<{ connector: ConnectorRecord }>(`/internal/connectors/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

export function updateConnector(
  id: string,
  payload: { purpose?: string; callback_url?: string; new_callback_secret?: boolean },
): Promise<IssuedConnector> {
  return request<IssuedConnector>(`/internal/connectors/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export interface LLMCallRecord {
  id: string;
  session_id: string;
  actor: string;
  source: string;
  model: string;
  prompt: string;
  response: string;
  prompt_tokens: number;
  completion_tokens: number;
  latency_ms: number;
  status: string;
  error: string;
  created_at: number;
}

export interface LLMSessionRecord {
  session_id: string;
  actor: string;
  source: string;
  calls: number;
  tokens: number;
  first_at: number;
  last_at: number;
  model: string;
  last_status: string;
}

export function fetchLLMSessions(limit = 100): Promise<{ sessions: LLMSessionRecord[] }> {
  return request<{ sessions: LLMSessionRecord[] }>(`/internal/llm/sessions?limit=${limit}`);
}

export function fetchLLMCalls(
  sessionId: string,
  limit = 200,
): Promise<{ calls: LLMCallRecord[] }> {
  return request<{ calls: LLMCallRecord[] }>(
    withQuery(
      "/internal/llm/calls",
      new URLSearchParams({ session_id: sessionId, limit: String(limit) }),
    ),
  );
}

export interface RouterMessageRecord {
  role: string;
  content: string;
  created_at?: number;
}

export interface RouterThread {
  session_id: string;
  messages: RouterMessageRecord[];
}

export interface RouterChatResp {
  session_id: string;
  reply: string;
  actions: unknown[];
  tools: string[];
}

export function fetchRouterThread(sessionId = "primary"): Promise<RouterThread> {
  return request<RouterThread>(`/internal/router/thread/${encodeURIComponent(sessionId)}`);
}

export function sendRouterMessage(message: string, sessionId = "primary"): Promise<RouterChatResp> {
  return request<RouterChatResp>("/internal/router/chat", {
    method: "POST",
    body: JSON.stringify({ session_id: sessionId, message }),
  });
}

export interface RouterBlocked {
  source?: string;
  reason?: string;
  at?: number;
}

export interface RouterState {
  mode: string;
  paused: boolean;
  max_per_source_per_day: number;
  max_active: number;
  active_dispatches: number;
  blocked?: RouterBlocked | null;
}

export function fetchRouterState(): Promise<RouterState> {
  return request<RouterState>("/internal/router/state");
}

export function setRouterPaused(paused: boolean): Promise<RouterState> {
  return request<RouterState>("/internal/router/state", {
    method: "POST",
    body: JSON.stringify({ paused }),
  });
}
