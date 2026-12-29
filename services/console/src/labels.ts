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
  open: "待分配",
  queued: "排队中",
  active: "进行中",
  waiting: "待确认",
  review: "待验收",
  done: "已完成",
  cancelled: "已取消",
};

export const SESSION_STATUS_LABEL: Record<string, string> = {
  active: "进行中",
  waiting: "待确认",
  submitted: "已提交",
  released: "已结束",
  failed: "失败",
};

export const REPORT_KIND_LABEL: Record<string, string> = {
  plan: "方案",
  progress: "进展",
  concern: "风险",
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
  worker_failed: "执行失败",
  work_filed: "人工创建任务",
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
  session: "项目",
  work: "任务",
};

export const ACTION_LABEL: Record<string, string> = {
  action_failed: "操作失败",
  create_session: "新建项目",
  use_session: "选择项目",
  attach_thread: "关联对话",
  detach_thread: "解除关联",
  create_work: "创建任务",
  file_work: "人工创建任务",
  dispatch_work: "分配任务",
  compare_goals: "核对同仓任务要求",
  require_plan_choice: "要求人工审批方案",
  work_queued: "排队",
  work_promoted: "开始执行排队任务",
  decide_report: "处理报告",
  steer_worker: "补充说明",
  cancel_work: "取消任务",
  review: "验收",
  verify: "重新验证",
  gate_overrides: "越过门禁",
  remember: "记住",
  forget: "忘记",
  memory_updated: "更新记忆",
  worker_report: "汇报进展",
  delivery: "交付进度",
  preview_open: "进入验收",
  worker_submit: "提交改动",
  acceptance_repair: "验收员要求原执行者返工",
  case_plan: "验收员设计独立用例",
  acceptance_review: "验收员完成复核",
  submission_deferred: "收到补充要求，暂缓提交",
  followups_dispatched: "原执行者继续处理补充要求",
  worker_failed: "执行失败",
  direct_through: "直接发送",
  subscribe: "订阅执行会话",
  unsubscribe: "取消订阅",
  inbox_dropped: "清空排队",
  ignore: "忽略事件",
  intake_rate_limited: "入口限流",
  reminder: "到期提醒",
  summarize_thread: "对话摘要",
  summarize_session: "项目摘要",
  session_merged: "合并项目",
  session_split: "拆分项目",
  event_failed: "事件失败",
  event_retried: "重试事件",
  finding_resolved: "解决异常",
  finding_reopened: "重新打开异常",
  watchdog_model: "异常分析",
  thread_created: "新建对话",
  thread_updated: "更新对话",
  update_session: "更新项目",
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
  return ACTION_LABEL[action] ?? "其他操作";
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

export const deliveryLabels: Record<string, string> = {
  waiting: "等待自动验收通过", preparing: "部署预览中", ready: "可体验",
  preview_failed: "预览未就绪", integrating: "合入中", integrate_failed: "待核对合入结果",
  integrated: "已合入集成分支", releasing: "发布中", release_failed: "发布未确认，请核对最新版本",
  expired: "预览已回收", expiring: "预览回收中", expire_failed: "回收待重试",
  released: "已发布", closing: "回收中", close_failed: "回收失败，请重试原操作",
  closed: "预览已回收", conflict: "合并冲突", stale: "基线已更新",
};

export function actionErrorLabel(error: string): string {
  switch (error.replace(/^(?:ConflictError|ValueError): /, "")) {
    case "plan_out_of_scope": return "方案包含任务范围外的文件，无法批准。请退回修改或驳回方案。";
    case "target_project_mismatch": return "任务与所选项目不符。请核对目标仓库后再发送。";
    case "work_thread_mismatch": return "此任务属于其他对话，请回到来源对话处理。";
    case "event_required": return "无法确定指令来自哪条消息，请在来源对话中重新发送。";
    case "plan_choice_required":
    case "human_plan_approval_required": return "方案需要本人确认，请在审批卡或任务页选择处理方式。";
    default: return error;
  }
}

export function decisionResultLabel(decision: { action?: string; result: Record<string, unknown> }): string {
  const result = decision.result ?? {};
  if (result.ok === false) return actionErrorLabel(String(result.error ?? "失败"));
  const parts: string[] = [];
  if (decision.action === "compare_goals" && result.checks && typeof result.checks === "object") {
    const checks = Object.values(result.checks);
    const conflicts = checks.filter(check => check?.kind === "intent").length;
    const compatible = checks.filter(check => check?.kind === "compatible").length;
    const unknown = checks.length - conflicts - compatible;
    if (conflicts) parts.push(`${conflicts} 项可能冲突`);
    if (unknown) parts.push(`${unknown} 项待核实`);
    if (compatible) parts.push(`${compatible} 项相容`);
  }
  if (typeof result.session_title === "string") parts.push(result.session_title);
  if (typeof result.work_status === "string" && result.work_status) parts.push(workStatusLabel(result.work_status));
  else if (typeof result.session_status === "string" && result.session_status) parts.push(sessionStatusLabel(result.session_status));
  if (result.resumed === true) parts.push("恢复执行");
  if (result.queued === true) parts.push("已排队");
  if (typeof result.state === "string" && result.state) parts.push(deliveryLabels[result.state] ?? verificationLabel(result.state));
  if (result.memory_id) parts.push("记忆");
  if (Array.isArray(result.results)) parts.push(`${result.results.length} 条结果`);
  if (Array.isArray(result.memories)) parts.push(`${result.memories.length} 条记忆`);
  if (typeof result.count === "number") parts.push(`${result.count} 项`);
  return parts.join(" · ") || "成功";
}

export function actorLabel(actor: string): string {
  if (actor === "router") return "调度助手";
  if (actor === "reviewer") return "验收员";
  if (!actor || actor === "system") return "系统";
  if (actor === "worker" || actor.startsWith("ws_")) return "执行端";
  return actor;
}

export function runIcon(status: string) {
  switch (status) {
    case "failed":
    case "waiting":
    case "submitted":
    case "released":
    case "active":
      return status;
    default:
      return "run";
  }
}
