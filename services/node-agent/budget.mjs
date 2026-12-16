// Per-turn budget helpers: when a turn has used most of its time, stop the agent and
// resume the same session with a short wrap-up prompt inside the remaining time.

export function wrapUpWindowMs(budgetMs, enabled = false) {
  if (!enabled || !(budgetMs >= 3 * 60_000)) return 0;
  return Math.min(5 * 60_000, Math.max(60_000, Math.round(budgetMs * 0.25)));
}

export function wrapUpPrompt(ticketCode, branch, promptInvocation, windowMs) {
  const seconds = Math.max(1, Math.round(windowMs / 1000));
  return (
    `You are almost out of time on ticket ${ticketCode} (about ${seconds} seconds remain). ` +
    `Stop starting new work. Commit what you have on branch ${branch} now, run the verification ` +
    `command once if it is quick:\n${promptInvocation}\n` +
    'Then stop and give a short summary of what is done and what is not.'
  );
}

export async function runWithBudget(
  runAgent,
  worktree,
  prompt,
  {
    ticketCode,
    branch,
    promptInvocation,
    exec,
    wrapUp = false,
    onProgress = () => {},
    ...opts
  },
) {
  const taskTimeoutMs = exec.task_timeout_ms;
  const tokenBudget = exec.token_budget || 0;
  const wrapUpMs = wrapUpWindowMs(taskTimeoutMs, wrapUp);
  const first = await runAgent(worktree, prompt, {
    ...opts,
    onProgress,
    timeoutMs: wrapUpMs ? taskTimeoutMs - wrapUpMs : taskTimeoutMs,
    tokenBudget,
  });
  if (!wrapUpMs || !first.timedOut || !first.sessionId) return first;
  if (tokenBudget > 0 && first.tokens >= tokenBudget) return first;
  const remainingBudget = tokenBudget > 0 ? Math.max(0, tokenBudget - first.tokens) : 0;
  onProgress('wrapup', 'time budget nearly spent: asking the agent to wrap up and commit');
  const second = await runAgent(
    worktree,
    wrapUpPrompt(ticketCode, branch, promptInvocation, wrapUpMs),
    {
      ...opts,
      onProgress,
      resume: first.sessionId,
      timeoutMs: wrapUpMs,
      tokenBudget: remainingBudget,
    },
  );
  const tokens = first.tokens + second.tokens;
  if (second.timedOut) {
    return {
      ...second,
      tokens,
      summary: `agent timed out after ${Math.round(taskTimeoutMs / 1000)}s (including a wrap-up reminder)`,
    };
  }
  return { ...second, tokens };
}
