import type { AgentSubmission, AgentVerification, Delivery } from "./coreApi";

/** Only an opened preview of this exact submission counts, including after a resubmit. */
export function previewVerified(
  delivery: Delivery | null | undefined,
  submission: Pick<AgentSubmission, "id" | "head_sha"> | null | undefined,
): boolean {
  return !!submission?.id && !!submission.head_sha && delivery?.state === "ready"
    && delivery.submission_id === submission.id && delivery.head_sha === submission.head_sha
    && delivery.preview_opened_submission === submission.id && delivery.preview_opened_sha === submission.head_sha
    && !!delivery.preview_opened_at;
}

/** Display the same evidence throughout the review, including after a verification rerun. */
export function reviewStatus(verification?: AgentVerification, scope?: string, pending = 0) {
  const latest = verification?.rerun?.state ? verification.rerun : verification;
  const audit = latest?.acceptance;
  const gaps = audit?.items.filter(item => item.state !== "met") ?? [];
  const testState = latest?.exit_code || latest?.checks?.some(check => check.state === "failed")
    ? "failed" : audit?.tests_state ?? latest?.state ?? "missing";
  const blocker = () => {
    if (pending > 0) return {
      title: `还有 ${pending} 条补充指令未送达`,
      hint: "请退回修改，让原执行者一并处理补充要求。",
    };
    if (scope === "violated") return {
      title: "改动超出允许范围",
      hint: "请核对越界文件，退回修改或修正规则并新建任务。",
    };
    if (latest?.state !== "failed") return null;
    if (latest.uncovered?.length) return {
      title: "部分文件未被验证覆盖",
      hint: "请在测试检查中核对未覆盖的文件和验证规则。",
    };
    if (testState === "failed") return {
      title: "测试检查未通过",
      hint: "请核对验证日志，修复后重新验证。",
    };
    if (audit?.independent?.some(suite => suite.state !== "passed")) return {
      title: "独立测试未通过",
      hint: "请核对用例和运行结果。",
    };
    if (audit?.quality?.state === "failed") {
      const issue = audit.quality.checks.find(check => check.verdict === "block");
      return {
        title: issue ? `代码审查未通过：${issue.reason}` : "代码审查有待确认的问题",
        hint: "请核对代码审查依据，必要时退回修改。",
      };
    }
    // acceptance.state also covers independent examples and code quality. Only the
    // individual requirement verdicts can establish a requirement gap.
    if (gaps.length) return {
      title: `需求复核有 ${gaps.length} 项待核对`,
      hint: gaps[0].evidence || "请核对需求证据，必要时退回修改。",
    };
    return {
      title: audit?.reason || "自动验收未通过",
      hint: "请核对「提交验收」中的检查结果。",
    };
  };
  return { latest, gaps, testState, blocker: blocker() };
}
