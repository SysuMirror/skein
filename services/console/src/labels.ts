/** 状态词表与色调：Super Agent 核心的全部显示文案集中在这里。 */

export type StatusTone = "ok" | "warn" | "bad" | "info" | "neutral";

export function statusTone(status: string): StatusTone {
  const value = status.trim().toLowerCase();
  if (["ok", "online", "done", "succeeded", "success", "active", "approved", "passed"].includes(value)) {
    return "ok";
  }
  if (
    ["warn", "warning", "review", "revising", "pending", "running", "timeout", "queued"].includes(
      value,
    )
  ) {
    return "warn";
  }
  if (["bad", "offline", "rejected", "failed", "error", "unauthorized"].includes(value)) {
    return "bad";
  }
  if (value === "info") return "info";
  return "neutral";
}

export const WORK_STATUS_LABEL: Record<string, string> = {
  open: "待派",
  active: "进行中",
  waiting: "等决定",
  review: "待验收",
  done: "已完成",
  cancelled: "已取消",
};

export const SESSION_STATUS_LABEL: Record<string, string> = {
  active: "进行中",
  waiting: "等决定",
  submitted: "已提交",
  released: "已结束",
  failed: "失败",
};

export const REPORT_KIND_LABEL: Record<string, string> = {
  plan: "方案",
  concern: "顾虑",
  proposal: "提议",
  blocker: "阻塞",
};

export const REPORT_STATUS_LABEL: Record<string, string> = {
  open: "待决定",
  approved: "已批准",
  rejected: "已拒绝",
  revising: "待修订",
};

export const SUBMISSION_STATUS_LABEL: Record<string, string> = {
  pending: "待验收",
  revising: "待修订",
  approved: "已通过",
  rejected: "已驳回",
};

export const EVENT_TYPE_LABEL: Record<string, string> = {
  message: "消息",
  report: "上报",
  submission: "提交",
  worker_failed: "员工失败",
  work_filed: "人工建单",
  notice: "系统提示",
};

export const EVENT_STATUS_LABEL: Record<string, string> = {
  pending: "排队",
  processing: "处理中",
  done: "已完成",
  ignored: "已忽略",
  failed: "失败",
};

export const ACTION_LABEL: Record<string, string> = {
  create_work: "建单",
  file_work: "人工建单",
  dispatch_work: "派工",
  decide_report: "决策上报",
  steer_worker: "指示员工",
  cancel_work: "取消工作",
  review: "验收",
  verify: "重新验证",
  remember: "记住",
  forget: "忘记",
  worker_report: "员工上报",
  worker_submit: "员工提交",
  worker_failed: "员工失败",
  event_failed: "事件失败",
  retry_event: "重试事件",
  reply: "回复",
  search: "检索",
  inspect: "查看",
  recall: "回忆",
};

export function workStatusLabel(status: string): string {
  return WORK_STATUS_LABEL[status] ?? status;
}

export function sessionStatusLabel(status: string): string {
  return SESSION_STATUS_LABEL[status] ?? status;
}

export function reportKindLabel(kind: string): string {
  return REPORT_KIND_LABEL[kind] ?? kind;
}

export function reportStatusLabel(status: string): string {
  return REPORT_STATUS_LABEL[status] ?? status;
}

export function submissionStatusLabel(status: string): string {
  return SUBMISSION_STATUS_LABEL[status] ?? status;
}

export function eventTypeLabel(type: string): string {
  return EVENT_TYPE_LABEL[type] ?? type;
}

export function eventStatusLabel(status: string): string {
  return EVENT_STATUS_LABEL[status] ?? status;
}

export function actionLabel(action: string): string {
  return ACTION_LABEL[action] ?? action;
}

export function workTone(status: string): StatusTone {
  switch (status) {
    case "active":
      return "info";
    case "waiting":
    case "review":
      return "warn";
    case "done":
      return "ok";
    default:
      return "neutral";
  }
}

export function verificationLabel(state: string): string {
  switch (state) {
    case "passed":
      return "检查通过";
    case "failed":
      return "检查失败";
    case "skipped":
      return "未配置检查";
    case "missing":
      return "无检查";
    default:
      return statusLabel(state);
  }
}

export function statusLabel(status: string, fallback = "未知状态"): string {
  for (const group of [
    WORK_STATUS_LABEL,
    SESSION_STATUS_LABEL,
    REPORT_STATUS_LABEL,
    SUBMISSION_STATUS_LABEL,
    EVENT_STATUS_LABEL,
  ]) {
    if (status in group) return group[status];
  }
  return fallback;
}

export function decisionResultLabel(decision: { result: Record<string, unknown> }): string {
  const result = decision.result ?? {};
  if (result.ok === false) return String(result.error ?? "失败");
  const parts: string[] = [];
  for (const key of ["work_code", "work_status", "session_status"]) {
    if (typeof result[key] === "string" && result[key]) parts.push(String(result[key]));
  }
  if (result.resumed === true) parts.push("重新启动员工");
  if (typeof result.state === "string" && result.state) parts.push(verificationLabel(result.state));
  if (result.memory_id) parts.push("记忆");
  if (Array.isArray(result.results)) parts.push(`${result.results.length} 条结果`);
  if (Array.isArray(result.memories)) parts.push(`${result.memories.length} 条记忆`);
  return parts.join(" · ") || "成功";
}
