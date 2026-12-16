// Per-turn budget helpers: when a turn has used most of its time, stop the agent and
// resume the same session with a short wrap-up prompt inside the remaining time.
import { closeSync, openSync, readSync, statSync } from 'node:fs';

import { findTranscript } from './transcript-sync.mjs';
import { usageTokens } from './worker-env.mjs';

// Token usage for one agent turn. The stream-json assistant events carry only the
// streaming message_start usage (partial input, no output) and repeat it per content
// block; the transcript written by the CLI has the completed usage per API message. The
// tracker merges both by message id (keeping the larger reading) and adds up messages,
// so a budget sees the real spend instead of a per-block undercount.
export class UsageTracker {
  constructor({ homeDir = null, sessionId = '', resume = false } = {}) {
    this.homeDir = homeDir;
    this.sessionId = String(sessionId || '');
    this.resume = Boolean(resume);
    this.path = null;
    this.offset = 0;
    this.leftover = Buffer.alloc(0);
    this.anonymous = 0;
    this.messageTokens = new Map();
    if (this.resume) this._resolve(true);
  }

  setSession(sessionId) {
    if (!this.sessionId && sessionId) this.sessionId = String(sessionId);
  }

  _resolve(captureEnd) {
    if (this.path || !this.homeDir || !this.sessionId) return;
    const found = findTranscript(this.homeDir, this.sessionId);
    if (!found) return;
    this.path = found;
    if (captureEnd) {
      try {
        this.offset = statSync(found).size;
      } catch {
        this.offset = 0;
      }
    }
  }

  observe(id, usage) {
    const tokens = usageTokens(usage);
    if (tokens <= 0) return;
    const key = id ? String(id) : '';
    if (!key) {
      this.anonymous += tokens;
      return;
    }
    const previous = this.messageTokens.get(key) || 0;
    if (tokens > previous) this.messageTokens.set(key, tokens);
  }

  _ingest(line) {
    if (!line.trim()) return;
    let record;
    try {
      record = JSON.parse(line);
    } catch {
      return;
    }
    if (record.type !== 'assistant') return;
    const message = record.message || {};
    this.observe(message.id, message.usage);
  }

  refresh() {
    if (!this.path) this._resolve(this.resume);
    if (!this.path) return this.total();
    let size;
    try {
      size = statSync(this.path).size;
    } catch {
      return this.total();
    }
    if (size <= this.offset) return this.total();
    let chunk;
    try {
      const fd = openSync(this.path, 'r');
      const length = size - this.offset;
      chunk = Buffer.alloc(length);
      const read = readSync(fd, chunk, 0, length, this.offset);
      closeSync(fd);
      chunk = chunk.subarray(0, read);
      this.offset += read;
    } catch {
      return this.total();
    }
    const data = this.leftover.length ? Buffer.concat([this.leftover, chunk]) : chunk;
    let start = 0;
    let newline;
    while ((newline = data.indexOf(0x0a, start)) >= 0) {
      this._ingest(data.subarray(start, newline).toString('utf8'));
      start = newline + 1;
    }
    this.leftover = data.subarray(start);
    return this.total();
  }

  total() {
    let sum = this.anonymous;
    for (const tokens of this.messageTokens.values()) sum += tokens;
    return sum;
  }
}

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
