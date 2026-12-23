import type { AgentWorkDetail } from "./coreApi";
import {
  actionLabel, decisionResultLabel, eventTypeLabel, reportKindLabel, reportStatusLabel,
  submissionStatusLabel, verificationLabel, type StatusTone,
} from "./labels.ts";

interface Step {
  key: string;
  at: number;
  run?: string;
  title: string;
  body?: string;
  tone?: StatusTone;
  raw: unknown;
}

// Only worker IDs are valid here. A project's session_id never identifies a run.
export function buildTrace(detail: AgentWorkDetail) {
  const runs = [...detail.sessions].reverse();
  const ids = new Set(runs.map(run => run.id));
  const owner = (...refs: unknown[]) => refs.find((ref): ref is string => typeof ref === "string" && ids.has(ref));
  const steps: Step[] = [];
  const reports = new Map(detail.reports.map(report => [report.id, report]));
  const changes = new Map((detail.submissions ?? []).map(sub => [sub.id, sub]));
  if (detail.latest_submission) changes.set(detail.latest_submission.id, detail.latest_submission);
  const failures = new Set<string>();

  for (const run of runs) {
    steps.push({ key: "start:" + run.id, at: run.created_at, run: run.id, title: "开始执行", raw: run });
  }
  for (const event of detail.events ?? []) {
    const data = event.payload ?? {};
    const failed = event.type === "worker_failed" || event.status === "failed";
    if (!failed && ((event.type === "report" && reports.has(String(data.report_id))) ||
        (event.type === "submission" && changes.has(String(data.submission_id))))) continue;
    if (event.type === "worker_failed") failures.add(event.id);
    steps.push({
      key: "event:" + event.id, at: event.created_at,
      run: owner(data.worker_session_id, data.session_id, event.actor),
      title: eventTypeLabel(event.type) + (event.status === "failed" ? "处理失败" : ""),
      body: String(data.error || event.text), tone: failed ? "bad" : "neutral", raw: event,
    });
  }
  for (const report of reports.values()) {
    const run = owner(report.session_id);
    const kind = reportKindLabel(report.kind);
    steps.push({
      key: "report:" + report.id, at: report.created_at, run,
      title: "提交" + kind, body: report.summary, raw: report,
      tone: report.kind === "blocker" ? "warn" : "info",
    });
    if (report.decided_at) steps.push({
      key: "decision:" + report.id, at: report.decided_at, run,
      title: kind + reportStatusLabel(report.status), body: report.decision_note, raw: report,
      tone: report.status === "approved" ? "ok" : "warn",
    });
  }
  for (const sub of changes.values()) {
    const run = owner(sub.session_id);
    const check = sub.verification?.state ?? "missing";
    const rerun = sub.verification?.rerun;
    const exceeded = sub.scope_check?.state === "violated";
    steps.push({
      key: "change:" + sub.id, at: sub.created_at ?? 0, run, raw: sub,
      title: "提交改动 · " + verificationLabel(check) + (exceeded ? " · 超出范围" : ""),
      tone: check === "failed" || exceeded ? "bad" : "info", body: sub.summary,
    });
    if (rerun?.at) steps.push({
      key: "verify:" + sub.id, at: rerun.at, run, raw: rerun,
      title: "复验 · " + verificationLabel(rerun.state ?? "missing"), tone: rerun.state === "passed" ? "ok" : "bad",
    });
    if (sub.reviewed_at) steps.push({
      key: "review:" + sub.id, at: sub.reviewed_at, run, raw: sub,
      title: "验收" + submissionStatusLabel(sub.status), body: sub.review_note,
      tone: sub.status === "approved" ? "ok" : "warn",
    });
  }
  for (const d of detail.decisions) {
    if (d.action === "worker_failed" && failures.has(d.event_id ?? "")) continue;
    const report = reports.get(String(d.report_id || d.result.report_id));
    const change = changes.get(String(d.result.submission_id || d.args.submission_id));
    const run = owner(d.result.worker_session_id, d.session_id, d.result.session_id, d.args.session_id,
      report?.session_id, change?.session_id);
    const failed = d.result.ok === false;
    if (!failed && (
      (d.action === "worker_report" && report) || (d.action === "worker_submit" && change) ||
      (d.action === "decide_report" && report?.decided_at) || (d.action === "review" && change?.reviewed_at) ||
      (d.action === "verify" && change?.verification?.rerun?.at) || (d.action === "dispatch_work" && run)
    )) continue;
    const result = decisionResultLabel(d);
    steps.push({
      key: "action:" + d.id, at: d.created_at, run, raw: d, tone: failed ? "bad" : "neutral",
      title: actionLabel(d.action) + (failed && !actionLabel(d.action).endsWith("失败") ? "失败" : ""),
      body: failed ? result : String(d.args.note || d.args.text || (result === "成功" ? "" : result)),
    });
  }
  return { runs, steps: steps.sort((a, b) => b.at - a.at || a.key.localeCompare(b.key)) };
}
