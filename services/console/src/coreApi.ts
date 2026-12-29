import { controlPath, request } from "./api";

/** The Super Agent core's HTTP surface: conversations, project sessions, works and memory. */

export interface AgentState {
  running: boolean;
  driver: string;
  model: string;
  pending_events: number;
  failed_events: number;
  workers: number;
  queued_works: number;
  max_concurrent: number;
  open_reports: number;
  open_findings: number;
}

export interface AgentScope {
  allow?: string[];
  deny?: string[];
}

export interface AgentWork {
  id: string;
  code: string;
  session_id: string;
  thread_id: string;
  title: string;
  summary: string;
  status: string;
  acceptance: string[];
  scope: AgentScope;
  plan_first: boolean;
  plan_approval?: "human" | "router" | string;
  project?: string;
  project_title?: string;
  repository?: string;
  created_at: number;
  updated_at: number;
}

export interface AgentSession {
  created_at: number;
  id: string;
  work_id?: string;
  status: string;
  branch: string;
  head_sha?: string;
  summary?: string;
  updated_at: number;
}

export interface AgentReport {
  id: string;
  work_id: string;
  session_id: string;
  kind: string;
  summary: string;
  proposal: Record<string, unknown>;
  scope_warning?: string;
  status: string;
  decision?: string;
  decision_note: string;
  decided_by: string;
  decided_at: number | null;
  created_at: number;
  work_code?: string;
}

export interface VerificationCheck {
  name: string;
  state: string;
  command: string;
  log_tail: string;
}

export interface CodeReview {
  state: "passed" | "failed";
  policies: string[];
  checks: {
    area: "standards" | "correctness" | "maintainability" | "tests" | "duplication";
    verdict: "pass" | "advice" | "block" | "uncertain";
    reason: string;
    fix?: string;
    rule?: string;
    path?: string;
    line?: number;
    removed?: boolean;
    excerpt?: string;
  }[];
}

export interface AcceptanceReport {
  independent?: {
    name: string;
    state: "passed" | "failed" | "uncertain";
    reason?: string;
    source?: "reference" | "model";
    corrected?: string[];
    additional?: number;
    skipped?: number;
    disputed?: string[];
    invalid?: number;
    cases: { name: string; state: string; input: unknown; expected: unknown; actual: unknown }[];
  }[];
  quality?: CodeReview;
  reviewer?: string;
  state: "passed" | "failed";
  reason?: string;
  repairs: number;
  tests_state: string;
  items: {
    id: number;
    criterion: string;
    state: "met" | "missing" | "uncertain";
    evidence: string;
    excerpt: string;
  }[];
}

export interface AgentVerification {
  acceptance?: AcceptanceReport;
  checks?: VerificationCheck[];
  uncovered?: string[];
  state?: string;
  command?: string;
  exit_code?: number | null;
  log_tail?: string;
  rerun?: {
    acceptance?: AcceptanceReport;
    checks?: VerificationCheck[];
    uncovered?: string[];
    state?: string;
    command?: string;
    exit_code?: number | null;
    log_tail?: string;
    actor?: string;
    at?: number;
  };
}

export interface AgentScopeCheck {
  state?: string;
  violations?: string[];
}

export interface AgentSubmission {
  id: string;
  work_id?: string;
  session_id?: string;
  branch: string;
  head_sha: string;
  base_sha?: string;
  changed_files: string[];
  verification: AgentVerification & Record<string, unknown>;
  scope_check?: AgentScopeCheck;
  architecture?: Record<string, unknown>;
  summary: string;
  status: string;
  reviewed_by: string;
  review_note: string;
  review_override?: boolean;
  reviewed_at: number | null;
  created_at?: number;
}

export interface AgentDecision {
  id: string;
  actor: string;
  action: string;
  args: Record<string, unknown>;
  result: Record<string, unknown>;
  work_id?: string;
  event_id?: string;
  session_id?: string;
  report_id?: string;
  created_at: number;
}

export interface AgentEvent {
  id: string;
  source: string;
  external_id?: string;
  type: string;
  thread_id: string;
  actor: string;
  text: string;
  payload: Record<string, unknown>;
  status: string;
  attempts?: number;
  created_at: number;
}

export interface AgentThreadSessionRef {
  id: string;
  code: string;
  title: string;
}

export interface AgentThread {
  id: string;
  channel: string;
  external_key: string;
  title: string;
  summary: string;
  archived_at: number | null;
  created_at: number;
  updated_at: number;
  last_message_at: number;
  message_count?: number;
  pending_events?: number;
  sessions?: AgentThreadSessionRef[];
}

export type RequestMode = "auto" | "investigate" | "plan";

export interface AgentMessage {
  id: string;
  thread_id: string;
  role: string;
  author: string;
  content: string;
  channel?: string;
  feedback?: {
    project: string;
    project_title: string;
    kind: "post" | "comment" | "reply";
    item_id: string;
    post_id: string;
    summary: string;
  };
  event_id?: string;
  created_at: number;
}

export interface AgentThreadSubscription {
  id: string;
  session_id: string;
  work_id: string;
  work_code: string;
  session_status: string;
}

export interface ThreadWork extends Pick<AgentWork, "id" | "code" | "title" | "status" | "session_id"> {
  preview?: Pick<Delivery, "state" | "head_sha" | "submission_id" | "expires_at" | "reason">;
  project?: string;
  repository?: string;
  project_title: string;
  project_code: string;
  origin_event_id: string;
  runs: Pick<AgentSession, "id" | "status" | "updated_at">[];
}

export interface AgentQuestionOption {
  decision?: "approve" | "request_changes" | "reject";
  label: string;
  description: string;
  recommended: boolean;
}

export interface AgentQuestion {
  report_id?: string;
  work_id?: string;
  work_code?: string;
  work_title?: string;
  project?: string;
  repository?: string;
  id: string;
  thread_id: string;
  event_id: string;
  header: string;
  question: string;
  options: AgentQuestionOption[];
  multi_select: boolean;
  allow_text: boolean;
  created_at: number;
}

export interface AgentThreadDetail extends AgentThread {
  works?: ThreadWork[];
  messages: AgentMessage[];
  subscriptions?: AgentThreadSubscription[];
  questions?: AgentQuestion[];
}

export interface AgentProjectSession {
  id: string;
  code: string;
  title: string;
  goal: string;
  summary: string;
  status: string;
  created_at: number;
  updated_at: number;
  last_active_at: number;
  works_count?: number;
  threads_count?: number;
}

export interface AgentProjectSessionDetail {
  session: AgentProjectSession;
  works: AgentWork[];
  threads: AgentThread[];
  memories: AgentMemory[];
}

export interface AgentMemory {
  id: string;
  scope: string;
  scope_id: string;
  content: string;
  tags: string[];
  source?: string;
  created_by?: string;
  pinned: boolean;
  updated_at: number;
}

export interface AgentTodoItem {
  kind: string;
  id: string;
  title: string;
  header?: string;
  work_id?: string;
  work_code?: string;
  report_kind?: string;
  event_type?: string;
  thread_id?: string;
  project_session?: { id: string; code: string; title: string };
  verification_state?: string;
  scope_state?: string;
  blocked?: boolean;
  pending_followups?: number;
  severity?: string;
  age_seconds?: number;
  created_at?: number;
}

export interface AgentTodoList {
  todos: AgentTodoItem[];
  counts: Record<string, number>;
}

export interface AgentFinding {
  id: string;
  key: string;
  severity: string;
  status: string;
  summary: string;
  detail: Record<string, unknown>;
  created_at: number;
  updated_at: number;
  resolved_at: number | null;
}

export interface AgentWorkOverlap {
  kind?: "intent" | "unverified";
  reason?: string;
  files?: string[];
  id: string;
  code: string;
  title: string;
  status: string;
  updated_at: number;
}

export interface Delivery {
  state: string;
  head_sha: string;
  submission_id: string;
  expires_at?: number;
  preview_only?: boolean;
  pr_url?: string;
  embedded?: boolean;
  reason?: string;
  preview_opened_at?: number;
  preview_opened_by?: string;
  preview_opened_sha?: string;
  preview_opened_submission?: string;
}

export interface AgentWorkDetail {
  delivery?: Delivery | null;
  delivery_error?: string;
  submission_target?: {
    submission_id: string; project: string; repository: string;
    delivery_required: boolean; delivery_command: string[];
  } | null;
  followups?: {
    total?: number;
    pending?: number;
    latest?: string;
    delivered_at?: number | null;
    created_at?: number;
  };
  work: AgentWork;
  project_session: AgentProjectSession | null;
  thread: AgentThread | null;
  sessions: AgentSession[];
  reports: AgentReport[];
  submissions?: AgentSubmission[];
  events?: AgentEvent[];
  latest_submission: AgentSubmission | null;
  decisions: AgentDecision[];
  overlaps?: AgentWorkOverlap[];
}

export interface ArchitectureNodeDiff {
  id: string;
  status: "added" | "modified";
  before_label?: string;
  after_label?: string;
}

export interface ArchitectureLine {
  type: "context" | "add" | "del";
  text: string;
  old_line?: number;
  new_line?: number;
}

export interface ArchitectureAnnotationChange {
  id: string;
  author: string;
  kind: string;
  status: string;
  targets: string[];
  message: string;
}

export interface ArchitectureDiagramDiff {
  path: string;
  kind: string;
  layer: string;
  file_status: "added" | "modified" | "deleted" | "unchanged";
  base_ref?: string;
  nodes: ArchitectureNodeDiff[];
  removed_nodes: { id: string; label: string }[];
  lines: ArchitectureLine[];
  added_lines: number;
  removed_lines: number;
  annotation_changes: {
    added: ArchitectureAnnotationChange[];
    resolved: ArchitectureAnnotationChange[];
    removed: ArchitectureAnnotationChange[];
  };
  /** Diagram body after the change (annotations stripped); empty for deletions. */
  after?: string;
}

export interface ArchitectureSummary {
  modeled: boolean;
  diagrams: number;
  added_lines: number;
  removed_lines: number;
  annotations_added: number;
  annotations_resolved: number;
  annotations_removed: number;
}

export interface WorkArchitecture {
  work: { id: string; code: string; title: string; status: string };
  modeled: boolean;
  architecture_status: string;
  base_revision?: string;
  after_revision?: string;
  diagrams: ArchitectureDiagramDiff[];
  history: {
    submission_id: string;
    status: string;
    head_sha: string;
    created_at: number;
    summary: ArchitectureSummary;
  }[];
  summary: ArchitectureSummary;
}

export interface ArchitectureWorkItem {
  work: { id: string; code: string; title: string; status: string };
  modeled: boolean;
  diagrams: number;
  added_lines: number;
  removed_lines: number;
  annotations_added: number;
  annotations_resolved: number;
  base_revision?: string;
  after_revision?: string;
  paths?: { path: string; kind: string; layer: string; file_status: string }[];
  submissions: number;
  updated_at: number;
}

export interface AgentActionAck {
  ok?: boolean;
  work_id: string;
  work_code: string;
  work_status: string;
  session_id: string;
  session_status?: string;
  queued?: boolean;
  overlap_with?: string[];
  coordination_note?: string;
}

function withQuery(path: string, params: Record<string, string | number | boolean | undefined>): string {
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

export function fetchAgentTodos(): Promise<AgentTodoList> {
  return request<AgentTodoList>("/internal/agent/todos");
}

export function fetchAgentWorks(params?: {
  status?: string;
  session?: string;
  limit?: number;
}): Promise<{ works: AgentWork[] }> {
  return request<{ works: AgentWork[] }>(
    withQuery("/internal/agent/works", {
      status: params?.status,
      session: params?.session,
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
  plan_approval?: "human" | "router";
  thread_key?: string;
  session?: string;
  project?: string;
}): Promise<AgentWork> {
  return request<AgentWork>("/internal/agent/works", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function correctAgentWork(
  ref: string,
  payload: {
    title?: string;
    summary?: string;
    acceptance?: string[];
    scope?: AgentScope;
    plan_first?: boolean;
    plan_approval?: "human" | "router";
  },
): Promise<{ work: AgentWork; code: string; superseded: string; carried: Record<string, unknown> }> {
  return request(`/internal/agent/works/${encodeURIComponent(ref)}/correct`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function dispatchAgentWork(ref: string): Promise<AgentActionAck> {
  return request<AgentActionAck>(`/internal/agent/works/${encodeURIComponent(ref)}/dispatch`, {
    method: "POST",
  });
}

export function steerAgentWork(
  ref: string,
  text: string,
): Promise<AgentActionAck & { text: string; queued: boolean }> {
  return request<AgentActionAck & { text: string; queued: boolean }>(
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

export function rerunAgentVerification(ref: string): Promise<{ submission: AgentSubmission }> {
  return request<{ submission: AgentSubmission }>(
    `/internal/agent/works/${encodeURIComponent(ref)}/verify`,
    { method: "POST" },
  );
}

export function previewPath(ref: string, version: Delivery) {
  const parts = [ref, "preview", version.submission_id, version.head_sha].map(encodeURIComponent);
  return controlPath("/internal/agent/works/" + parts.join("/"));
}

export function deliverAgentWork(ref: string, action: "preview" | "release", version: Delivery) {
  const { submission_id, head_sha } = version;
  return request<Delivery>(`/internal/agent/works/${encodeURIComponent(ref)}/delivery/${action}`, {
    method: "POST",
    body: JSON.stringify({ submission_id, head_sha }),
  });
}

export function reviewAgentWork(
  ref: string,
  decision: "approve" | "reject" | "request_changes",
  note = "",
  override = false,
  version?: Pick<Delivery, "submission_id" | "head_sha"> | null,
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
    body: JSON.stringify({
      decision, note, override, submission_id: version?.submission_id, head_sha: version?.head_sha,
    }),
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

export function retryAgentEvent(eventId: string): Promise<{ event: AgentEvent }> {
  return request<{ event: AgentEvent }>(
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

// ---------------- architecture model ----------------

export function fetchWorkArchitecture(ref: string): Promise<WorkArchitecture> {
  return request<WorkArchitecture>(
    `/internal/agent/works/${encodeURIComponent(ref)}/architecture`,
  );
}

export function fetchArchitectureWorks(
  limit = 100,
  project?: string,
): Promise<{ works: ArchitectureWorkItem[] }> {
  return request<{ works: ArchitectureWorkItem[] }>(
    withQuery("/internal/agent/architecture/works", { limit, project }),
  );
}

// ---------------- conversations ----------------

export function fetchAgentThreads(
  limit = 50,
  includeArchived = false,
): Promise<{ threads: AgentThread[] }> {
  return request<{ threads: AgentThread[] }>(
    withQuery("/internal/agent/threads", { limit, include_archived: includeArchived || undefined }),
  );
}

export function createAgentThread(title = ""): Promise<{ thread: AgentThread }> {
  return request<{ thread: AgentThread }>("/internal/agent/threads", {
    method: "POST",
    body: JSON.stringify({ title }),
  });
}

export function fetchAgentThread(threadId: string): Promise<AgentThreadDetail> {
  return request<AgentThreadDetail>(`/internal/agent/threads/${encodeURIComponent(threadId)}`);
}

export function updateAgentThread(
  threadId: string,
  payload: { title?: string; archived?: boolean },
): Promise<{ thread: AgentThread }> {
  return request<{ thread: AgentThread }>(`/internal/agent/threads/${encodeURIComponent(threadId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function postAgentMessage(
  threadId: string,
  text: string,
  toRouter = false,
  targetProject = "",
  mode: RequestMode = "auto",
  feedbackEventId?: string,
): Promise<{ event_id: string; message_id: string; event: AgentEvent }> {
  return request(`/internal/agent/threads/${encodeURIComponent(threadId)}/messages`, {
    method: "POST",
    body: JSON.stringify({
      text, to_router: toRouter, target_project: targetProject || undefined,
      mode: mode === "auto" ? undefined : mode, feedback_event_id: feedbackEventId,
    }),
  });
}

export function answerAgentQuestion(
  questionId: string,
  payload: { answers: string[]; text?: string; thread_id?: string },
): Promise<{ question_id: string; thread_id: string; answer: string; event_id: string; message_id: string }> {
  return request(`/internal/agent/questions/${encodeURIComponent(questionId)}/answer`, {
    method: "POST",
    body: JSON.stringify({
      answers: payload.answers, text: payload.text ?? "", thread_id: payload.thread_id ?? "",
    }),
  });
}

// ---------------- project sessions ----------------

export function fetchAgentSessions(params?: {
  status?: string;
  thread?: string;
  limit?: number;
}): Promise<{ sessions: AgentProjectSession[] }> {
  return request<{ sessions: AgentProjectSession[] }>(
    withQuery("/internal/agent/sessions", {
      status: params?.status,
      thread: params?.thread,
      limit: params?.limit ?? 100,
    }),
  );
}

export function fetchAgentSession(ref: string): Promise<AgentProjectSessionDetail> {
  return request<AgentProjectSessionDetail>(`/internal/agent/sessions/${encodeURIComponent(ref)}`);
}

export function attachSessionThread(
  ref: string,
  threadId: string,
): Promise<{ session: AgentProjectSession }> {
  return request<{ session: AgentProjectSession }>(
    `/internal/agent/sessions/${encodeURIComponent(ref)}/threads`,
    { method: "POST", body: JSON.stringify({ thread_id: threadId }) },
  );
}

export function detachSessionThread(ref: string, threadId: string): Promise<{ ok: boolean }> {
  return request<{ ok: boolean }>(
    `/internal/agent/sessions/${encodeURIComponent(ref)}/threads/${encodeURIComponent(threadId)}`,
    { method: "DELETE" },
  );
}

// ---------------- memory ----------------

export function fetchAgentMemories(params?: {
  query?: string;
  scope?: string;
  scope_id?: string;
  limit?: number;
  pinned?: boolean;
}): Promise<{ memories: AgentMemory[] }> {
  return request<{ memories: AgentMemory[] }>(
    withQuery("/internal/agent/memories", {
      query: params?.query,
      scope: params?.scope,
      scope_id: params?.scope_id,
      limit: params?.limit ?? 100,
      pinned: params?.pinned,
    }),
  );
}

export function rememberAgentMemory(payload: {
  content: string;
  scope: "global" | "session" | "work";
  scope_id?: string;
  tags?: string[];
  pinned?: boolean;
}): Promise<{ memory: AgentMemory }> {
  return request<{ memory: AgentMemory }>("/internal/agent/memories", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateAgentMemory(
  id: string,
  payload: { content?: string; tags?: string[]; pinned?: boolean },
): Promise<{ memory: AgentMemory }> {
  return request<{ memory: AgentMemory }>(`/internal/agent/memories/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function forgetAgentMemory(id: string): Promise<{ ok: boolean; id: string }> {
  return request<{ ok: boolean; id: string }>(`/internal/agent/memories/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

// ---------------- watchdog ----------------

export function fetchWatchdogFindings(params?: {
  status?: string;
  limit?: number;
}): Promise<{ findings: AgentFinding[] }> {
  return request<{ findings: AgentFinding[] }>(
    withQuery("/internal/agent/watchdog/findings", {
      status: params?.status,
      limit: params?.limit ?? 50,
    }),
  );
}

export function resolveWatchdogFinding(
  id: string,
  resolved = true,
): Promise<{ finding: AgentFinding }> {
  return request<{ finding: AgentFinding }>(
    withQuery(`/internal/agent/watchdog/findings/${encodeURIComponent(id)}`, {
      resolved: resolved ? undefined : false,
    }),
    { method: "PATCH" },
  );
}
