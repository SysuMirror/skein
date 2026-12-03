/** 节点心跳超过该秒数且状态非 offline 时，判定为心跳过期 / 疑似离线（与后端 repair 阈值一致）。 */
export const NODE_STALE_S = 60;

export type StatusTone = "ok" | "warn" | "bad" | "info" | "neutral";

export function statusTone(status: string): StatusTone {
  const value = status.trim().toLowerCase();
  if (
    ["ok", "online", "done", "succeeded", "success", "active", "approved", "passed"].includes(
      value,
    )
  ) {
    return "ok";
  }
  if (["warn", "warning", "review", "revising", "pending", "staged", "running", "assigned"].includes(value)) {
    return "warn";
  }
  if (["bad", "offline", "rejected", "failed", "error", "unauthorized"].includes(value)) {
    return "bad";
  }
  if (value === "info") return "info";
  return "neutral";
}

export const TICKET_STATUS_LABEL: Record<string, string> = {
  staged: "待派",
  assigned: "已派到机器",
  running: "正在做",
  review: "待验收",
  revising: "正在修改",
  done: "已验收",
  rejected: "已驳回",
};

export const STATUS_LABEL: Record<string, string> = {
  ...TICKET_STATUS_LABEL,
  pending: "排队",
  created: "已创建",
  dispatched: "已派发",
  failed: "失败",
  cancelled: "已取消",
  canceled: "已取消",
  passed: "检查通过",
  error: "检查异常",
  missing: "无检查",
  succeeded: "已完成",
  success: "成功",
  ok: "正常",
  active: "活跃",
  approved: "已通过",
  warning: "警告",
  warn: "警告",
  unauthorized: "未授权",
  idle: "空闲",
  busy: "正在做",
  creating: "创建中",
  released: "已结束",
  online: "在线",
  offline: "离线",
  queued: "排队",
  routed: "已建单",
  delivering: "已交给执行",
  recorded: "已记录",
  ignored: "已忽略",
};

export const TRIGGER_STATUS_LABEL: Record<string, string> = {
  queued: "排队",
  routed: "已建单",
  delivering: "已交给执行",
  recorded: "已记录",
  ignored: "已忽略",
  done: "完成",
  failed: "失败",
};

export const DISPATCH_STATUS_LABEL: Record<string, string> = {
  pending: "待发送",
  created: "已建会话",
  dispatched: "已派发",
  running: "执行中",
  done: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

export const WORKER_STATUS_LABEL: Record<string, string> = {
  creating: "创建中",
  idle: "空闲",
  busy: "正在做",
  done: "已完成",
  released: "已结束",
  failed: "失败",
};

const SOURCE_LABEL: Record<string, string> = {
  manual: "手动",
  chat: "聊天",
  forum: "论坛",
  webhook: "Webhook",
  monitoring: "监控",
  watchdog: "自动巡检",
  demo: "演示",
};

export function statusLabel(status: string, fallback = "未知状态"): string {
  return STATUS_LABEL[status] ?? fallback;
}

export function ticketStatusLabel(status: string): string {
  return TICKET_STATUS_LABEL[status] ?? "未知状态";
}

export function triggerStatusLabel(state: string): string {
  return TRIGGER_STATUS_LABEL[state] ?? statusLabel(state);
}

export function dispatchStatusLabel(state: string): string {
  return DISPATCH_STATUS_LABEL[state] ?? statusLabel(state);
}

export function workerStatusLabel(state: string): string {
  return WORKER_STATUS_LABEL[state] ?? statusLabel(state);
}

export function sourceLabel(source: string): string {
  return SOURCE_LABEL[source] ?? source ?? "未知来源";
}

export function verificationLabel(state: string): string {
  switch (state) {
    case "passed":
      return "检查通过";
    case "failed":
      return "检查失败";
    case "error":
      return "检查异常";
    case "missing":
      return "无检查";
    default:
      return statusLabel(state);
  }
}

export function signalLabel(kind: string): string {
  switch (kind) {
    case "dispatch_timeout":
      return "派工超时";
    case "dispatch_failed":
      return "派工失败";
    case "node_offline_with_work":
      return "机器离线，仍有工作在途";
    default:
      return kind || "未知信号";
  }
}
