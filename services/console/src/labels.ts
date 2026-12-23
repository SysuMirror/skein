/** 状态词表与色调：Super Agent 核心的全部显示文案集中在这里。 */

export type StatusTone = "ok" | "warn" | "bad" | "info" | "neutral";

export function statusTone(status: string): StatusTone {
  switch (status.trim().toLowerCase()) {
    case "done":
    case "active":
    case "approved":
    case "passed":
      return "ok";
    case "review":
    case "revising":
    case "pending":
    case "queued":
    case "waiting":
      return "warn";
    case "rejected":
    case "failed":
    case "violated":
      return "bad";
    case "running":
      return "info";
    default:
      return "neutral";
  }
}

export const WORK_STATUS_LABEL: Record<string, string> = {
  open: "待派",
  queued: "排队中",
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
  progress: "进展",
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
  trigger: "外部事件",
  report: "上报",
  submission: "提交",
  worker_failed: "员工失败",
  work_filed: "人工建项",
  notice: "系统提示",
  tick: "定时提醒",
};

export const EVENT_STATUS_LABEL: Record<string, string> = {
  pending: "排队",
  processing: "处理中",
  done: "已完成",
  ignored: "已忽略",
  failed: "失败",
};

export const SCOPE_LABEL: Record<string, string> = {
  global: "全局",
  session: "项目会话",
  work: "工作项",
};

export const ACTION_LABEL: Record<string, string> = {
  create_session: "新建项目会话",
  use_session: "路由到项目会话",
  attach_thread: "挂接对话",
  detach_thread: "解除挂接",
  create_work: "建项",
  file_work: "人工建项",
  dispatch_work: "派工",
  work_queued: "排队",
  work_promoted: "出队开工",
  decide_report: "决策上报",
  steer_worker: "指示员工",
  cancel_work: "取消工作",
  review: "验收",
  verify: "重新验证",
  gate_overrides: "越过门禁",
  remember: "记住",
  forget: "忘记",
  memory_updated: "更新记忆",
  worker_report: "员工上报",
  worker_submit: "员工提交",
  worker_failed: "员工失败",
  direct_through: "订阅直通",
  subscribe: "订阅直通",
  unsubscribe: "取消直通订阅",
  inbox_dropped: "清空排队",
  ignore: "忽略事件",
  intake_rate_limited: "入口限流",
  reminder: "到期提醒",
  summarize_thread: "对话摘要",
  summarize_session: "项目会话摘要",
  session_merged: "合并项目会话",
  session_split: "拆分项目会话",
  event_failed: "事件失败",
  event_retried: "重试事件",
  finding_resolved: "解决发现",
  finding_reopened: "重开发现",
  watchdog_model: "Watchdog 研判",
  thread_created: "新建对话",
  thread_updated: "更新对话",
  update_session: "更新项目会话",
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

export function scopeLabel(scope: string): string {
  return SCOPE_LABEL[scope] ?? scope;
}

export function workTone(status: string): StatusTone {
  switch (status) {
    case "active":
      return "info";
    case "queued":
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
    case "violated":
      return "超出范围";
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
  for (const key of ["work_code", "session_code", "work_status", "session_status", "session_title"]) {
    if (typeof result[key] === "string" && result[key]) parts.push(String(result[key]));
  }
  if (result.resumed === true) parts.push("重新启动员工");
  if (result.queued === true) parts.push("已排队");
  if (typeof result.state === "string" && result.state) parts.push(verificationLabel(result.state));
  if (result.memory_id) parts.push("记忆");
  if (Array.isArray(result.results)) parts.push(`${result.results.length} 条结果`);
  if (Array.isArray(result.memories)) parts.push(`${result.memories.length} 条记忆`);
  if (typeof result.count === "number") parts.push(`${result.count} 项`);
  return parts.join(" · ") || "成功";
}
