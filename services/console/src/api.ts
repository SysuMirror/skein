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
  acceptance?: string[];
  scope?: { allow?: string[]; deny?: string[] };
  execution?: Record<string, unknown> | string | null;
  current_candidate_id?: string | null;
  service_id?: string;
  reproduction?: string;
  parent_ticket_id?: string;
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
  payload?: Record<string, unknown> | null;
  event_type?: string;
  audience?: string;
  source_url?: string;
  channel_message_id?: string;
  verified_by?: string;
  work_kind?: string;
  work_id?: string;
  outcome?: string;
  outcome_note?: string;
  created_at: number;
  updated_at: number;
}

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
  pr_error: string;
  pr_retry_count: number;
  pr_next_attempt_at: number;
  resume_head_sha: string;
  resume_branch: string;
  resume_decision_id: string;
  resume_trigger_id: string;
  resume_context?: unknown;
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

export interface ControlVerificationRecord extends VerificationRecord {
  repo_target: string;
  node_state: string;
  reason: string;
  mismatch: number;
}

export interface ReceiptScope {
  restricted: boolean;
  ok: boolean;
  violations: string[];
  unverified: boolean;
  files: number;
}

export interface Receipt {
  ticket_id: string;
  dispatch_id: string;
  candidate_id?: string;
  candidate_state?: string;
  state: string;
  reported_by?: string;
  control_state?: string;
  control_reported_by?: string;
  command: string;
  exit_code: number | null;
  log_tail: string;
  head_sha: string;
  branch: string;
  base_commit: string;
  commits: string;
  diffstat: string;
  changed_files?: string[];
  tokens_used?: number;
  scope?: ReceiptScope;
  pushed: boolean;
  push_error: string;
  recovered?: boolean;
  pr_url: string;
  pr_base: string;
  pr_error?: string;
  pr_retry_count?: number;
  pr_next_attempt_at?: number;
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
  candidate_id: string;
  dispatch_id: string;
  head_sha: string;
}

/** Server-side review policy and candidate for this ticket at read time. */
export interface ReviewPolicy {
  require_verification: boolean;
  require_control_verification: boolean;
  pending_followup: boolean;
  verification_state: string;
  control_verification_state: string;
  candidate: ReviewCandidate | null;
}

export interface ThreadContextTicket {
  id: string;
  code: string;
  title: string;
  status: string;
  created_at: number;
  updated_at: number;
}

/** The dossier: the thread's own story beyond this ticket's slice. */
export interface ThreadContext {
  tickets: ThreadContextTicket[];
  triggers: TriggerRecord[];
}

export interface RepoBaseline {
  repo_target: string;
  node_id: string;
  base_commit: string;
  verify_state: string;
  verify_command: string;
  verify_exit_code: number | null;
  verify_log_tail: string;
  verify_duration_ms: number;
  full_state: string;
  full_command: string;
  full_exit_code: number | null;
  full_log_tail: string;
  full_duration_ms: number;
  probed_at: number;
}

export interface TicketSplitRef {
  id: string;
  code: string;
  title: string;
  status: string;
  updated_at?: number;
}

export interface TicketSplit {
  parent: TicketSplitRef | null;
  children: TicketSplitRef[];
}

export interface TicketDetailResponse {
  ticket: Ticket;
  thread: ThreadRecord | null;
  triggers: TriggerRecord[];
  links: ThreadLink[];
  bindings: TicketBinding[];
  decisions: AuthorizationDecision[];
  thread_context: ThreadContext;
  dispatches: Dispatch[];
  workers: WorkerRecord[];
  verifications: VerificationRecord[];
  control_verifications: ControlVerificationRecord[];
  receipt: Receipt | null;
  review: ReviewPolicy;
  split?: TicketSplit;
  repo_baselines?: RepoBaseline[];
}

export interface ThreadLink {
  id: string;
  thread_id: string;
  source: string;
  repo: string;
  kind: string;
  number: number;
  url: string;
  audience: string;
  created_at: number;
  updated_at: number;
}

export interface TicketBinding {
  thread_id: string;
  work_kind: string;
  work_id: string;
  mode: string;
  state: string;
  worker_id: string;
  created_at: number;
  released_at: number | null;
}

export interface AuthorizationDecision {
  id: string;
  work_kind: string;
  work_id: string;
  kind: string;
  decision: string;
  actor: string;
  actor_kind: string;
  head_sha: string;
  reason: string;
  version: number;
  created_at: number;
  source_trigger_id?: string | null;
}

export interface InboxCardReview {
  ticket_id: string;
  code: string;
  title: string;
  head_sha: string;
  verification_state: string;
  control_verification_state: string;
  pr_url: string;
  updated_at: number;
}

export interface InboxCardChanges {
  ticket_id: string;
  code: string;
  title: string;
  head_sha: string;
  requested_by: string;
  reason: string;
  active: boolean;
  updated_at: number;
}

export interface InboxCardDecision {
  id: string;
  action: string;
  scope: string;
  reason: string;
  ticket_id: string;
  ticket_code?: string;
  session_id: string;
  args?: Record<string, unknown>;
  created_at: number;
}

export interface InboxCardBlocked {
  kind: "router_blocked" | "resume_unavailable";
  reason: string;
  source?: string;
  trigger_id?: string;
  ticket_id?: string;
  at: number;
}

export interface InboxCardDisclosure {
  id: string;
  kind: string;
  dedup_key: string;
  last_error: string;
  attempts: number;
  created_at: number;
  updated_at: number;
}

export interface InboxGroup<T> {
  count: number;
  cards: T[];
}

export interface Inbox {
  review: InboxGroup<InboxCardReview>;
  changes: InboxGroup<InboxCardChanges>;
  decision: InboxGroup<InboxCardDecision>;
  blocked: InboxGroup<InboxCardBlocked>;
  disclosure: InboxGroup<InboxCardDisclosure>;
}

export function fetchInbox(): Promise<Inbox> {
  return request<Inbox>("/internal/inbox");
}

export function probeRepoBaseline(
  repoTarget: string,
): Promise<{ ok: boolean; reason?: string; node_id?: string }> {
  return request(`/internal/repos/${encodeURIComponent(repoTarget)}/probe`, {
    method: "POST",
  });
}

export function followupVerdict(
  ticketId: string,
  triggerId: string,
  decision: "accepted" | "rejected",
  note = "",
): Promise<{ ticket_id: string; trigger_id: string; decision: string }> {
  return request(
    `/internal/tickets/${encodeURIComponent(ticketId)}/followups/${encodeURIComponent(triggerId)}/verdict`,
    { method: "POST", body: JSON.stringify({ decision, note }) },
  );
}

export function followupTicket(
  ticketId: string,
  payload: { text: string; client_id: string },
): Promise<{
  created: boolean;
  trigger_id: string;
  state: string;
  reason: string;
  ticket_id: string;
  direct: boolean;
}> {
  return request(`/internal/tickets/${encodeURIComponent(ticketId)}/followup`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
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
  router: { turns: number; pending_decisions: number };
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
  links: ThreadLink[];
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

export function fetchThread(id: string): Promise<ThreadDetailResponse> {
  return request<ThreadDetailResponse>(`/internal/threads/${encodeURIComponent(id)}`);
}

export function fetchTopology(): Promise<Topology> {
  return request<Topology>("/internal/topology");
}

export function cancelTicket(id: string): Promise<{ cancelled: boolean }> {
  return request(`/internal/tickets/${encodeURIComponent(id)}/cancel`, { method: "POST" });
}

export interface ReviewCandidateInput {
  candidateId: string;
  dispatchId: string;
  headSha: string;
}

export interface ReviewFollowupResult {
  ticket_id?: string;
  state?: string;
  reason?: string;
  direct?: boolean;
  retryable?: boolean;
}

export function reviewTicket(
  id: string,
  decision: "approve" | "reject" | "request_changes",
  candidate: ReviewCandidateInput,
  comment = "",
): Promise<{ ticket_id: string; status: string; followup?: ReviewFollowupResult }> {
  // Send every field even when empty: an explicit empty candidate asserts that there was
  // no candidate at confirmation time, while an omitted field means an older client.
  const body: Record<string, string> = {
    decision,
    candidate_id: candidate.candidateId,
    dispatch_id: candidate.dispatchId,
    head_sha: candidate.headSha,
  };
  if (decision === "request_changes") body.comment = comment;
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

export interface SessionFeatures {
  pr_review: boolean;
}

export interface SessionInfo {
  provider: string;
  login_url: string;
  logout_url: string;
  user?: SessionUser;
  permissions?: string[];
  features?: Partial<SessionFeatures>;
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

export interface RouterSessionRecord {
  id: string;
  summary: string;
  created_at: number;
  updated_at: number;
  first_user: string;
  message_count: number;
}

export function fetchRouterSessions(
  limit = 30,
): Promise<{ sessions: RouterSessionRecord[] }> {
  return request(`/internal/router/sessions?limit=${limit}`);
}

export interface RouterChatResp {
  session_id: string;
  reply: string;
  actions: unknown[];
  tools: string[];
  decisions?: unknown[];
  replayed?: boolean;
  turn_state?: string;
  busy?: boolean;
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
  effective_mode?: string;
  degraded_reason?: string;
  last_model_error?: string;
  pending_decisions?: number;
  recorded_triggers?: number;
  max_batch?: number;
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
