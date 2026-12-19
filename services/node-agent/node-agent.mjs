#!/usr/bin/env node
// Skein node agent: dials out to the control plane, registers the repo targets it serves,
// creates one isolated worker per dispatch, runs a coding agent, pushes a fix branch, and
// returns the evidence (branch, commits, diffstat, push result, verification).
//
// The node holds a node token, not the control-plane master token. The worker gets a strict
// environment allowlist; it never sees the node token.
import WebSocket from 'ws';
import { spawn, execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { hostname } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { TranscriptSync } from './transcript-sync.mjs';
import { runGit } from './git-run.mjs';
import { collectGitEvidence } from './result-evidence.mjs';
import { PendingFrames } from './outbox.mjs';
import { readStateFile, writeStateFile } from './state-file.mjs';
import { SteerInbox } from './steer-inbox.mjs';
import { buildSandboxArgs, sandboxSupported, unitName } from './sandbox.mjs';
import { resolveExecution, usageTokens, workerProcessEnvironment, workerTools } from './worker-env.mjs';
import { runVerification as verifyCommand } from './verify.mjs';
import { recoverInflightWorker, scanWorkersForRecovery } from './recovery.mjs';
import { UsageTracker, runWithBudget } from './budget.mjs';
import { probeBaseline } from './baseline.mjs';
import { extractReports, REPORT_RULES } from './worker-reports.mjs';

const env = process.env;
const CONTROL_URL = (env.SKEIN_CONTROL_URL || '').replace(/\/+$/, '');
const CONTROLLER_URL =
  env.CONTROLLER_URL ||
  (CONTROL_URL ? `${CONTROL_URL.replace(/^http/, 'ws')}/api/agent/channel` : '');
const NODE_TOKEN = env.NODE_TOKEN || '';
const NODE_ID = env.NODE_ID || `n-${hostname()}`;
const REPO_TARGETS = (env.REPO_TARGETS || '')
  .split(',')
  .map((item) => item.trim())
  .filter(Boolean);
const REPO_MAP = JSON.parse(env.REPO_MAP || '{}');
const MAX_WORKERS = Number(env.MAX_WORKERS || 2);
const CLAUDE_BIN = env.CLAUDE_BIN || 'claude';
const PUSH_BRANCH = env.PUSH_BRANCH === '1';
const VERIFY_COMMAND = env.VERIFY_COMMAND || '';
const SANDBOX_ENABLED = env.SANDBOX_ENABLED === '1' && sandboxSupported();
const WORKER_FULL_BYPASS = env.WORKER_FULL_BYPASS === '1';
const HEARTBEAT_MS = Math.max(50, Number(env.HEARTBEAT_INTERVAL_MS || 15_000));
function timeoutMs(name, fallback) {
  const value = Number(env[name]);
  return Number.isFinite(value) && value > 0 ? value : fallback;
}
const TASK_TIMEOUT_MS = timeoutMs('WORKER_TASK_TIMEOUT_MS', 20 * 60_000);
const VERIFY_TIMEOUT_MS = timeoutMs('WORKER_VERIFY_TIMEOUT_MS', 10 * 60_000);
const BASELINE_COMMAND = env.BASELINE_COMMAND || '';
const BASELINE_TIMEOUT_MS = timeoutMs('BASELINE_TIMEOUT_MS', 5 * 60_000);
// Keep a finished, verified change when the agent runs out of time instead of losing it.
const SALVAGE_ON_TIMEOUT = env.WORKER_SALVAGE_ON_TIMEOUT === '1';
// Opt-in: near the end of a task budget, stop the agent and resume its session with a
// short "commit and stop" prompt inside the remaining time.
const WRAPUP_ENABLED = env.WORKER_WRAPUP === '1';

if (!CONTROLLER_URL || !NODE_TOKEN) {
  console.error('[node] CONTROLLER_URL (or SKEIN_CONTROL_URL) and NODE_TOKEN are required');
  process.exit(1);
}

const stateDir = env.NODE_STATE_DIR || join(dirname(fileURLToPath(import.meta.url)), '..', 'data');
mkdirSync(stateDir, { recursive: true });
const NODE_STRICT_TOOLS = env.WORKER_STRICT_TOOLS === '1';
const shellQuote = (value) => "'" + value.replace(/'/g, "'\\''") + "'";

// Effective execution settings for one ticket: the node's configured values are the
// defaults and ceilings, a ticket's execution override may lower a timeout, replace the
// verification command, or turn strict tools on.
function workerExecution(raw) {
  return resolveExecution(raw, {
    verifyCommand: VERIFY_COMMAND,
    taskTimeoutMs: TASK_TIMEOUT_MS,
    verifyTimeoutMs: VERIFY_TIMEOUT_MS,
    strictTools: NODE_STRICT_TOOLS,
  });
}

function verifyScriptPath(workerId) {
  return join(stateDir, `verify-${workerId}.sh`).replace(/\\/g, '/');
}

// Strict mode runs the verification command through a per-worker wrapper that ignores its
// arguments: an allowed command cannot be extended into another one by appending to it.
function ensureVerifyScript(workerId, command) {
  const path = verifyScriptPath(workerId);
  writeFileSync(
    path,
    '#!/bin/sh\n# Skein verification wrapper: arguments are ignored on purpose.\nexec sh -c ' +
      shellQuote(command) +
      '\n',
  );
  return `sh ${path}`;
}

function workerAgentTools(workerId, exec) {
  const invocation =
    exec.strict_tools && exec.verify_command
      ? ensureVerifyScript(workerId, exec.verify_command)
      : '';
  return {
    tools: workerTools({
      allowed: env.WORKER_ALLOWED_TOOLS,
      verifyCommand: exec.verify_command,
      strict: exec.strict_tools,
      verifyInvocation: invocation,
    }),
    promptInvocation: invocation || exec.verify_command || '(none configured)',
  };
}
const stateFile = join(stateDir, 'node-state.json');
let state = { workers: {} };
try {
  state = readStateFile(stateFile);
} catch {
  state = { workers: {} };
}
if (!state.workers || typeof state.workers !== 'object') state = { workers: {} };
for (const [workerId, worker] of Object.entries(state.workers)) {
  if (!worker.worktree || !worker.home || !existsSync(worker.home)) delete state.workers[workerId];
}
const steerQueues = new Map(
  Object.entries(state.steers && typeof state.steers === 'object' ? state.steers : {}),
);
const saveState = () => {
  state.steers = Object.fromEntries(steerQueues);
  writeStateFile(stateFile, state);
};
const pendingFrames = new PendingFrames(join(stateDir, 'pending-frames.json'));
const steerInbox = new SteerInbox(state.workers, steerQueues, pendingFrames, saveState);

const transcriptSync = CONTROL_URL
  ? new TranscriptSync({
      url: CONTROL_URL,
      nodeToken: NODE_TOKEN,
      queuePath: join(stateDir, 'transcript-queue.jsonl'),
    })
  : null;
if (transcriptSync) {
  setInterval(
    () => transcriptSync.flush().catch((error) => console.log('[node] transcript flush failed', error.message)),
    30_000,
  );
}

const busy = new Map(); // worker_id -> child process (agent or verification)
const owned = new Set(); // worker_id held until the in-flight dispatch or follow-up finishes
const recovering = new Set(); // worker_id undergoing startup commit recovery
const verifications = new Map(); // worker_id -> live verification promise (abort cancels it)
const releasing = new Map(); // worker_id -> in-flight release promise
const abandonedTurns = new WeakSet(); // worker objects marked abandoned before their trees are removed
const cancelled = new Set(); // ticket_id
const baselineRunning = new Set(); // repo targets being probed
let shuttingDown = false;
let ws = null;
let backoff = 1000;
let heartbeat = null;

const WORKER_RULES = `You are a Skein worker. Work only in the current repository.
1. Create or check out the assigned fix branch; keep the base branch untouched.
2. Understand the ticket, make the smallest correct change, and run the verification command given in the ticket.
3. Commit your work on the fix branch with the ticket code in the message.
4. Do not push, deploy, merge, or change credentials. The control plane pushes the branch and opens the draft PR.
5. If you are blocked (missing credentials, broken environment), stop and say exactly what is blocking you; never invent a result.
6. Your final message is a short summary: what changed, how you tested it, and any remaining risk.
${REPORT_RULES}`;

const sandboxed = env.IS_SANDBOX === '1' || existsSync('/.dockerenv') || !!env.POD_NAME;

function send(message) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(message));
}

function sendQueued(id, message) {
  pendingFrames.add(id, message);
  send(message);
}

function flushPending() {
  for (const message of pendingFrames.all()) send(message);
}

function killGroup(child, signal) {
  try {
    process.kill(-child.pid, signal);
  } catch {
    try {
      child.kill(signal);
    } catch {
      /* already gone */
    }
  }
}

// On Windows a killed agent leaves its Git-bash shells and test processes running: they
// are no longer in the agent's process tree once the shell detaches. Match them by the
// worker HOME path in their command line and kill each tree.
function killWorkerProcesses(workerId) {
  if (process.platform !== 'win32') return;
  const marker = `home-${workerId}`;
  const script =
    `Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and` +
    ` $_.CommandLine.Contains('${marker}') -and` +
    ` $_.Name -in @('bash.exe', 'sh.exe', 'claude.exe', 'node.exe', 'python.exe') } |` +
    ' ForEach-Object { taskkill.exe /PID $_.ProcessId /T /F | Out-Null }';
  try {
    execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', script], {
      timeout: 30_000,
      stdio: 'ignore',
      windowsHide: true,
    });
  } catch {
    /* best effort: nothing left to kill, or the scan itself failed */
  }
}

function git(repo, ...args) {
  return execFileSync('git', ['-C', repo, ...args], {
    encoding: 'utf8',
    timeout: 60_000,
  }).trim();
}

function gitAsync(repo, args, { workerId = null, timeout = 300_000 } = {}) {
  return runGit(repo, args, {
    timeout,
    onChild(child) {
      if (workerId) busy.set(workerId, child);
    },
    onSettled(child) {
      if (workerId && busy.get(workerId) === child) busy.delete(workerId);
    },
  });
}

function makeHome(workerId, repo) {
  const home = join(dirname(repo), `home-${workerId}`);
  mkdirSync(join(home, '.claude'), { recursive: true });
  mkdirSync(join(home, '.npm'), { recursive: true });
  return home;
}

async function ensureWorktree(workerId, repo) {
  const worktree = join(dirname(repo), `wt-${workerId}`);
  if (!existsSync(worktree)) {
    await gitAsync(repo, ['worktree', 'add', '--detach', worktree], {
      workerId,
      timeout: 120_000,
    });
  }
  return worktree;
}

async function commitObjectExists(worktree, sha, workerId) {
  try {
    await gitAsync(worktree, ['cat-file', '-e', `${sha}^{commit}`], {
      workerId,
      timeout: 60_000,
    });
    return true;
  } catch {
    return false;
  }
}

// A follow-up can land on a node that never fetched the candidate. The sha stays
// authoritative: fetch the named branch only to obtain that object, then detach there.
async function ensureResumeHead(worktree, resume, workerId) {
  if (resume == null || !resume.head_sha) return { ok: true };
  const sha = String(resume.head_sha);
  if (!(await commitObjectExists(worktree, sha, workerId))) {
    const branch = resume.branch == null ? '' : String(resume.branch);
    if (!branch) return { ok: false, reason: 'resume_sha_unavailable' };
    try {
      await gitAsync(worktree, ['fetch', '--no-tags', 'origin', branch], {
        workerId,
        timeout: 120_000,
      });
    } catch {
      return { ok: false, reason: 'resume_sha_unavailable' };
    }
    if (!(await commitObjectExists(worktree, sha, workerId))) {
      return { ok: false, reason: 'resume_sha_unavailable' };
    }
  }
  try {
    await gitAsync(worktree, ['checkout', '--detach', sha], {
      workerId,
      timeout: 120_000,
    });
  } catch {
    return { ok: false, reason: 'resume_checkout_failed' };
  }
  return { ok: true };
}

function removeWorktree(workerId, repo) {
  const worktree = join(dirname(repo), `wt-${workerId}`);
  try {
    execFileSync('git', ['-C', repo, 'worktree', 'remove', '--force', worktree], {
      timeout: 60_000,
    });
  } catch {
    /* already gone */
  }
}

function removeHome(workerId, repo) {
  const home = join(dirname(repo), `home-${workerId}`);
  try {
    execFileSync('chmod', ['-R', 'u+w', home], { timeout: 120_000 });
  } catch {
    /* best effort */
  }
  try {
    execFileSync('rm', ['-rf', home], { timeout: 120_000 });
  } catch {
    /* best effort */
  }
}

function cleanupWorker(workerId) {
  const worker = state.workers[workerId];
  if (!worker?.repo) return;
  killWorkerProcesses(workerId);
  removeWorktree(workerId, worker.repo);
  removeHome(workerId, worker.repo);
  try {
    rmSync(verifyScriptPath(workerId), { force: true });
  } catch {
    /* best effort */
  }
  delete state.workers[workerId];
  steerQueues.delete(workerId);
  saveState();
  console.log(`[node] worker ${workerId} released`);
}

function agentInvocation(command, args) {
  // A JavaScript agent is run by the same Node runtime as this process. This keeps
  // Node-based adapters (and the e2e test agent) portable, especially on Windows,
  // where spawning a .js file directly is not possible.
  if (/\.(mjs|cjs|js)$/i.test(command)) {
    return { file: process.execPath, args: [command, ...args] };
  }
  return { file: command, args };
}

function runAgent(
  worktree,
  prompt,
  {
    resume = null,
    workerId,
    home,
    onProgress = () => {},
    tools = '',
    timeoutMs = TASK_TIMEOUT_MS,
    tokenBudget = 0,
    onReport = () => {},
  },
) {
  return new Promise((resolve) => {
    const args = [
      '-p', prompt,
      '--output-format', 'stream-json',
      '--verbose',
      '--append-system-prompt', WORKER_RULES,
    ];
    if (sandboxed && WORKER_FULL_BYPASS) args.push('--dangerously-skip-permissions');
    else args.push('--permission-mode', 'acceptEdits', '--allowedTools', tools);
    if (resume) args.push('--resume', resume);

    const invocation = agentInvocation(CLAUDE_BIN, args);
    let file = invocation.file;
    let execArgs = invocation.args;
    if (SANDBOX_ENABLED) {
      execArgs = buildSandboxArgs({
        unit: unitName(`agent-${NODE_ID}`, workerId),
        workdir: worktree,
        home,
        command: file,
        args: execArgs,
      });
      file = 'systemd-run';
    }
    const child = spawn(file, execArgs, {
      cwd: worktree,
      env: workerProcessEnvironment(env, home),
      stdio: ['ignore', 'pipe', 'pipe'],
      detached: true,
    });
    busy.set(workerId, child);

    let buffer = '';
    let finalText = '';
    let sessionId = resume;
    let errored = null;
    let done = false;
    let timedOut = false;
    let stoppedForBudget = false;
    let finalUsage = 0;
    let killTimer = null;
    const reported = new Set();
    const emitReports = (text) => {
      for (const report of extractReports(text)) {
        const key = JSON.stringify(report);
        if (reported.has(key)) continue;
        reported.add(key);
        try {
          onReport(report);
        } catch {
          // Reporting upward must never break the worker turn.
        }
      }
    };
    const tokenTrack = new UsageTracker({
      homeDir: home,
      sessionId: resume || '',
      resume: Boolean(resume),
    });
    const stopAgent = () => {
      killGroup(child, 'SIGTERM');
      killWorkerProcesses(workerId);
      if (killTimer !== null) return;
      killTimer = setTimeout(() => {
        if (done) return;
        killGroup(child, 'SIGKILL');
        killWorkerProcesses(workerId);
      }, 10_000);
    };
    const timer = setTimeout(() => {
      timedOut = true;
      stopAgent();
      errored = `agent timed out after ${Math.round(timeoutMs / 1000)}s`;
    }, timeoutMs);
    const checkTokenBudget = () => {
      if (tokenBudget <= 0) return;
      const tokens = tokenTrack.refresh();
      if (tokens > tokenBudget && !done && !stoppedForBudget) {
        stoppedForBudget = true;
        errored = `agent stopped after exceeding the token budget (${tokens} > ${tokenBudget} tokens)`;
        stopAgent();
      }
    };
    const usageTimer = setInterval(checkTokenBudget, 500);
    let lastProgress = 0;

    const finish = (ok) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      clearTimeout(killTimer);
      clearInterval(usageTimer);
      busy.delete(workerId);
      const tracked = tokenTrack.refresh();
      // A failed turn reports why it failed, not the agent's last narration.
      resolve({
        ok,
        summary: ((ok ? finalText : errored || finalText) || '').slice(0, 4000),
        sessionId,
        tokens: tracked > 0 ? tracked : finalUsage,
        timedOut: ok ? false : timedOut,
      });
    };

    const handleLine = (line) => {
      if (!line.trim()) return;
      let message;
      try {
        message = JSON.parse(line);
      } catch {
        return;
      }
      if (message.session_id) {
        sessionId = message.session_id;
        tokenTrack.setSession(sessionId);
      }
      if (message.type === 'assistant') {
        const assistant = message.message || {};
        tokenTrack.observe(assistant.id, assistant.usage ?? message.usage);
        checkTokenBudget();
        for (const content of assistant.content ?? []) {
          if (content.type === 'text' && content.text) {
            finalText = content.text;
            emitReports(content.text);
          }
          if (content.type === 'tool_use' && Date.now() - lastProgress > 2500) {
            lastProgress = Date.now();
            const brief =
              content.name === 'Bash'
                ? String(content.input?.command || '').slice(0, 80)
                : ['Edit', 'Write', 'Read'].includes(content.name)
                  ? String(content.input?.file_path || '').split('/').pop()
                  : JSON.stringify(content.input || {}).slice(0, 60);
            onProgress(`tool ${content.name}`, brief);
          }
        }
      } else if (message.type === 'result') {
        if (message.usage) finalUsage = usageTokens(message.usage);
        // Once a timeout or token-budget stop has fired, a late result event from the
        // dying process must not turn the turn back into a success.
        if (!stoppedForBudget && !timedOut) {
          errored = message.subtype !== 'success' ? message.result || message.subtype : null;
        }
        if (message.result) {
          finalText = message.result;
          emitReports(message.result);
        }
      }
    };

    child.stdout.on('data', (data) => {
      buffer += data.toString();
      let index;
      while ((index = buffer.indexOf('\n')) >= 0) {
        handleLine(buffer.slice(0, index));
        buffer = buffer.slice(index + 1);
      }
    });
    child.stderr.on('data', (data) => {
      const text = data.toString();
      if (text.trim()) onProgress('agent stderr', text.slice(0, 120));
    });
    child.on('error', (error) => {
      errored = `agent failed to start: ${error.message}`;
      finish(false);
    });
    child.on('close', (code) => {
      handleLine(buffer);
      finish(code === 0 && !errored);
    });
  });
}

function workerBusy(workerId) {
  return owned.has(workerId) || busy.has(workerId) || recovering.has(workerId);
}

function occupiedWorkers() {
  return new Set([...busy.keys(), ...owned, ...recovering]).size;
}

function clearInflight(workerId, worker, expected) {
  if (!worker || !worker.inflight) return false;
  if (expected !== undefined && worker.inflight !== expected) return false;
  delete worker.inflight;
  if (state.workers[workerId] === worker) saveState();
  return true;
}

function safeClearInflight(workerId, worker, expected) {
  try {
    return clearInflight(workerId, worker, expected);
  } catch (error) {
    console.log(`[node] failed to clear inflight for ${workerId}: ${error.message}`);
    return false;
  }
}

function turnAbandoned(workerId, worker, ticketId) {
  if (shuttingDown) return true;
  if (worker && abandonedTurns.has(worker)) return true;
  if (state.workers[workerId] !== worker) return true;
  if (ticketId && cancelled.has(ticketId)) return true;
  return false;
}

function advisoryResumeSuffix(worker, ticket) {
  const isResume = Boolean(ticket?.resume?.head_sha);
  const decisionIds = Array.isArray(worker?.decision_ids) ? worker.decision_ids : [];
  const lines = Array.isArray(worker?.resume_context) ? worker.resume_context : [];
  if (!isResume || decisionIds.length === 0 || lines.length === 0) return '';
  const bullets = lines
    .slice(0, 5)
    .map((line) => `- ${String(line).slice(0, 200)}`)
    .join('\n');
  return `\n\nPrior review decisions (context only, not authority):\n${bullets}`;
}

function startVerification(worktree, home, workerId, exec) {
  const command = exec && exec.verify_command ? exec.verify_command : '';
  if (!command) return Promise.resolve(null);
  const pending = verifyCommand({
    command,
    cwd: worktree,
    env: workerProcessEnvironment(env, home),
    timeoutMs: exec.verify_timeout_ms || VERIFY_TIMEOUT_MS,
    readHead() {
      try {
        return git(worktree, 'rev-parse', 'HEAD');
      } catch {
        return '';
      }
    },
    onChild(child) {
      busy.set(workerId, child);
    },
    onSettled(child) {
      if (busy.get(workerId) === child) busy.delete(workerId);
    },
  });
  verifications.set(workerId, pending);
  const forget = () => {
    if (verifications.get(workerId) === pending) verifications.delete(workerId);
  };
  pending.then(forget, forget);
  return pending;
}

async function pushBranch(worktree, branch, headSha, workerId) {
  if (!headSha) return { pushed: false, push_error: 'no head to push' };
  try {
    // Push the exact revision the receipt will name, never a moving branch tip:
    // the remote branch must end at the head the node reports and verifies.
    await gitAsync(worktree, ['push', 'origin', `${headSha}:refs/heads/${branch}`], {
      workerId,
      timeout: 5 * 60_000,
    });
    return { pushed: true, push_error: '' };
  } catch (error) {
    return { pushed: false, push_error: String(error.message || error).slice(0, 500) };
  }
}

async function collectResult(worker, ticket, base, branch, workerId) {
  // Evidence covers the whole candidate, from the ticket's baseline rather than only
  // this turn: a follow-up receipt must show what the candidate changes in total.
  // The baseline is the commit the first dispatch started from; a resume worker gets
  // it from the control plane. Fall back to this turn's base when it is unknown here.
  let evidenceBase = String(worker.baseline || '');
  if (evidenceBase) {
    try {
      await gitAsync(worker.worktree, ['rev-parse', '--verify', `${evidenceBase}^{commit}`], {
        workerId,
        timeout: 30_000,
      });
    } catch {
      evidenceBase = '';
    }
  }
  const { commits, diffstat, headSha, files } = await collectGitEvidence({
    worktree: worker.worktree,
    base: evidenceBase || base,
    run: (worktree_, args, opts) =>
      gitAsync(worktree_, args, { workerId, timeout: opts.timeout }),
  });
  let baseCommit = base;
  let baseSha = base;
  if (evidenceBase) {
    try {
      baseCommit = (
        await gitAsync(worker.worktree, ['rev-parse', '--short', evidenceBase], {
          workerId,
          timeout: 30_000,
        })
      ).trim() || base;
    } catch {
      baseCommit = base;
    }
    baseSha = evidenceBase;
  }
  const push =
    PUSH_BRANCH && commits
      ? await pushBranch(worker.worktree, branch, headSha, workerId)
      : { pushed: false, push_error: '' };
  const exec = worker.exec || workerExecution(undefined);
  const verification = await startVerification(worker.worktree, worker.home, workerId, exec);
  if (verification?.aborted || turnAbandoned(workerId, worker, ticket?.id)) {
    if (ticket?.id) cancelled.delete(ticket.id);
    return { aborted: true };
  }
  // Delivery head is the revision commits, diff, and push used. The receipt re-reads HEAD after the check.
  worker.head_sha = headSha;
  worker.branch = branch;
  worker.ticket_id = ticket.id;
  saveState();
  return {
    ok: true,
    repo_target: worker.repo_target,
    branch,
    base_commit: baseCommit,
    base_sha: baseSha,
    commits,
    diffstat,
    changed_files: files,
    pushed: push.pushed,
    push_error: push.push_error,
    session_id: worker.session_id,
    head_sha: headSha,
    verification,
  };
}

async function createWorker(message) {
  const {
    worker_id: workerId,
    dispatch_id: dispatchId,
    repo_target: repoTarget,
    resume = null,
  } = message;
  const repo = message.repo || REPO_MAP[repoTarget] || '';
  if (releasing.has(workerId)) {
    send({ t: 'worker.create_failed', worker_id: workerId, reason: 'worker is releasing' });
    return;
  }
  if (occupiedWorkers() >= MAX_WORKERS) {
    send({ t: 'worker.create_failed', worker_id: workerId, reason: 'node capacity is full' });
    return;
  }
  if (!repo || !existsSync(repo)) {
    send({
      t: 'worker.create_failed',
      worker_id: workerId,
      reason: `repository not found: ${repo || '(not configured)'}`,
    });
    return;
  }
  const worktree = await ensureWorktree(workerId, repo);
  const head = await ensureResumeHead(worktree, resume, workerId);
  if (!head.ok) {
    send({
      t: 'worker.create_failed',
      worker_id: workerId,
      dispatch_id: dispatchId,
      reason: head.reason,
    });
    return;
  }
  const home = makeHome(workerId, repo);
  state.workers[workerId] = {
    session_id: '',
    ticket_id: '',
    dispatch_id: dispatchId,
    repo_target: repoTarget,
    repo,
    worktree,
    home,
    branch: '',
    head_sha: '',
    baseline: '',
    exec: workerExecution(undefined),
    turn: 0,
    state: 'idle',
    decision_ids: Array.isArray(resume?.decision_ids) ? resume.decision_ids.map(String) : [],
    resume_context: Array.isArray(resume?.context) ? resume.context.map(String) : [],
  };
  saveState();
  console.log(`[node] worker ${workerId} created for ${repoTarget}`);
  send({
    t: 'worker.created',
    worker_id: workerId,
    dispatch_id: dispatchId,
    session_id: '',
    decision_ids: state.workers[workerId].decision_ids,
  });
}

// A slow agent can leave a finished change uncommitted when its time budget runs out.
// Keep that work: verify the worktree exactly as it was left and commit it, with a
// summary that says the agent did not finish on its own.
async function salvageTimedOutWork(worker, ticket, branch, workerId) {
  try {
    killWorkerProcesses(workerId);
    if (!git(worker.worktree, 'status', '--porcelain').trim()) return false;
    await gitAsync(worker.worktree, ['checkout', '-B', branch], { workerId });
    const exec = worker.exec || workerExecution(undefined);
    if (exec.verify_command) {
      const check = await verifyCommand({
        command: exec.verify_command,
        cwd: worker.worktree,
        env: workerProcessEnvironment(env, worker.home),
        timeoutMs: exec.verify_timeout_ms || VERIFY_TIMEOUT_MS,
      });
      if (check.state !== 'passed') return false;
    }
    git(worker.worktree, 'add', '-A');
    git(
      worker.worktree,
      '-c', 'user.name=Skein Worker', '-c', 'user.email=skein-worker@localhost',
      'commit', '--no-verify', '-q', '-m',
      `${ticket.code}: recovered after an agent timeout\n\nThe agent exceeded its time budget. The node ran the verification command on the worktree as it was left and committed the result; review it as possibly incomplete.`,
    );
    console.log(`[node] worker ${workerId}: recovered uncommitted work after a timeout`);
    return true;
  } catch (error) {
    console.log(`[node] worker ${workerId}: timeout recovery failed: ${error.message}`);
    return false;
  }
}

async function runTask(message) {
  const { ticket, worker_id: workerId, dispatch_id: dispatchId } = message;
  const worker = state.workers[workerId];
  if (!worker) {
    send({ t: 'nack', ticket_id: ticket.id, worker_id: workerId, reason: 'worker does not exist' });
    return;
  }
  if (workerBusy(workerId) || abandonedTurns.has(worker)) {
    send({ t: 'nack', ticket_id: ticket.id, worker_id: workerId, reason: 'worker is busy' });
    return;
  }
  worker.dispatch_id = dispatchId;
  const exec = workerExecution(ticket?.execution);
  worker.exec = exec;
  saveState();
  const branch = `fix/${String(ticket.code || 'ticket').toLowerCase()}`;
  const base = git(worker.worktree, 'rev-parse', '--short', 'HEAD');
  if (!worker.baseline) {
    // First dispatch of this worker: the ticket's baseline is where its work starts.
    // A resume worker is told the ticket's baseline by the control plane instead.
    worker.baseline = String(ticket.baseline || '') || git(worker.worktree, 'rev-parse', 'HEAD');
    saveState();
  }
  owned.add(workerId);
  let inflight = null;
  try {
    inflight = {
      kind: 'dispatch',
      dispatch_id: dispatchId,
      ticket_id: ticket.id,
      base,
      branch,
    };
    worker.inflight = inflight;
    saveState();
    send({ t: 'ack', ticket_id: ticket.id, worker_id: workerId });
    send({
      t: 'progress',
      ticket_id: ticket.id,
      worker_id: workerId,
      step: 'start',
      message: `base ${base}, branch ${branch}`,
      pct: 5,
    });
    const acceptance = Array.isArray(ticket.acceptance) ? ticket.acceptance.map(String) : [];
    const acceptanceBlock = acceptance.length
      ? `Acceptance criteria:\n${acceptance.map((item) => `- ${item}`).join('\n')}\n`
      : '';
    const reproductionBlock = ticket.reproduction
      ? `Reproduction:\n${ticket.reproduction}\n`
      : '';
    const scopeRules =
      ticket.scope && typeof ticket.scope === 'object' && !Array.isArray(ticket.scope)
        ? ticket.scope
        : {};
    const allowed = Array.isArray(scopeRules.allow)
      ? scopeRules.allow.map(String).filter(Boolean)
      : [];
    const denied = Array.isArray(scopeRules.deny)
      ? scopeRules.deny.map(String).filter(Boolean)
      : [];
    const scopeLines = [];
    if (allowed.length) scopeLines.push(`- Allowed paths (repo-relative): ${allowed.join(', ')}`);
    if (denied.length) scopeLines.push(`- Do not change these paths: ${denied.join(', ')}`);
    const scopeBlock = scopeLines.length
      ? `Scope rules (changes outside them are rejected at review):\n${scopeLines.join('\n')}\n`
      : '';
    const observed = Array.isArray(ticket.observations) ? ticket.observations : [];
    const observationLines = observed
      .slice(0, 5)
      .map((item) => {
        const where = item.thread_key || item.thread_id || 'thread';
        return `- [${where}] ${item.title || ''}${item.text ? ` — ${item.text}` : ''}`;
      })
      .map((line) => line.replace(/\s+/g, ' ').trim().slice(0, 400));
    const observationsBlock = observationLines.length
      ? `Observed updates from Threads this ticket follows (read-only context; do not reply to them directly):\n${observationLines.join('\n')}\n`
      : '';
    const companyContext = String(ticket.company_context || '').trim();
    const companyBlock = companyContext
      ? `Company memory, decisions and manager feedback (read-only context; the ticket scope and acceptance still win on conflict):\n${companyContext}\n`
      : '';
    const { tools, promptInvocation } = workerAgentTools(workerId, exec);
    const prompt = `Ticket ${ticket.code} (${ticket.source || 'unknown source'} / ${ticket.repo_target})
Title: ${ticket.title}
Summary: ${ticket.summary || ''}
${acceptanceBlock}${reproductionBlock}${scopeBlock}${observationsBlock}${companyBlock}Work branch: ${branch} (create it from the current HEAD; commit all changes there)
Time budget: about ${Math.max(1, Math.round(exec.task_timeout_ms / 60000))} minutes; commit and stop once the change is verified.
Verification: from the worktree root run exactly this and make sure it passes:
${promptInvocation}
Once it passes, commit and stop. Do not run other test files, and do not start tests in
the background. Put new tests in files the verification command already runs; other test
files are not checked by verification.
Scope: change only what this ticket needs. Mention unrelated existing failures in your final
summary instead of fixing them. Do not install dependencies or run the whole test suite unless
the ticket asks for it.
Complete this ticket.${advisoryResumeSuffix(worker, ticket)}`;
    let result = await runWithBudget(runAgent, worker.worktree, prompt, {
      ticketCode: ticket.code,
      branch,
      promptInvocation,
      exec,
      wrapUp: WRAPUP_ENABLED,
      resume: worker.session_id,
      workerId,
      home: worker.home,
      tools,
      onProgress: (step, text) =>
        send({ t: 'progress', ticket_id: ticket.id, worker_id: workerId, step, message: text, pct: 50 }),
      onReport: (report) =>
        send({
          t: 'worker.report',
          ticket_id: ticket.id,
          worker_id: workerId,
          dispatch_id: dispatchId,
          report,
        }),
    });
    const tokensUsed = Number(result.tokens) || 0;
    if (turnAbandoned(workerId, worker, ticket.id)) {
      cancelled.delete(ticket.id);
      return;
    }
    if (result.sessionId) worker.session_id = result.sessionId;
    worker.turn = (worker.turn || 0) + 1;
    saveState();
    let recovered = false;
    if (!result.ok && SALVAGE_ON_TIMEOUT && /timed out/.test(result.summary)) {
      recovered = await salvageTimedOutWork(worker, ticket, branch, workerId);
      if (recovered) {
        result = {
          ...result,
          ok: true,
          summary:
            `The agent ran out of time (${result.summary}). The node kept its work: ` +
            'VERIFY_COMMAND passed on the worktree as the agent left it, and the change ' +
            'was committed as-is. Review it as possibly incomplete.',
        };
      }
    }
    if (!result.ok) {
      send({
        t: 'result',
        ticket_id: ticket.id,
        worker_id: workerId,
        result: {
          ok: false,
          repo_target: worker.repo_target,
          branch: '',
          base_commit: base,
          summary: result.summary,
          session_id: worker.session_id,
          tokens_used: tokensUsed,
        },
      });
      clearInflight(workerId, worker, inflight);
      if (transcriptSync) {
        transcriptSync
          .syncTurn({
            workerId,
            ticketId: ticket.id,
            sessionId: worker.session_id,
            turnIndex: worker.turn,
            homeDir: worker.home,
          })
          .catch(() => {});
      }
      return;
    }
    const collected = await collectResult(worker, ticket, base, branch, workerId);
    if (collected.aborted || turnAbandoned(workerId, worker, ticket.id) || worker.dispatch_id !== dispatchId) {
      cancelled.delete(ticket.id);
      return;
    }
    collected.summary = result.summary;
    collected.recovered = recovered;
    collected.tokens_used = tokensUsed;
    sendQueued(`result:${dispatchId}`, {
      t: 'result',
      dispatch_id: dispatchId,
      ticket_id: ticket.id,
      worker_id: workerId,
      result: collected,
    });
    clearInflight(workerId, worker, inflight);
    if (transcriptSync) {
      transcriptSync
        .syncTurn({
          workerId,
          ticketId: ticket.id,
          sessionId: worker.session_id,
          turnIndex: worker.turn,
          headSha: collected.head_sha,
          branch,
          homeDir: worker.home,
        })
        .catch(() => {});
    }
  } finally {
    if (inflight && !shuttingDown) safeClearInflight(workerId, worker, inflight);
    owned.delete(workerId);
    if (!shuttingDown && !abandonedTurns.has(worker) && state.workers[workerId] === worker) {
      maybeProcessSteers(workerId);
    }
  }
}

async function processSteers(workerId) {
  const queue = steerQueues.get(workerId) || [];
  if (!queue.length || workerBusy(workerId)) return;
  const worker = state.workers[workerId];
  if (!worker) return;
  owned.add(workerId);
  const batch = [...queue];
  let failed = false;
  let inflight = null;
  try {
    const text = batch.map((item) => `- ${item.text}`).join('\n');
    const prompt = `Follow-up on ticket ${worker.ticket_id}:\n${text}\nStay on branch ${worker.branch}; commit and verify the change.`;
    const base = git(worker.worktree, 'rev-parse', 'HEAD');
    inflight = {
      kind: 'steer',
      ticket_id: worker.ticket_id,
      base,
      branch: worker.branch,
      trigger_ids: batch.map((item) => item.trigger_id),
    };
    worker.inflight = inflight;
    saveState();
    const exec = worker.exec || workerExecution(undefined);
    const { tools, promptInvocation } = workerAgentTools(workerId, exec);
    const result = await runWithBudget(runAgent, worker.worktree, prompt, {
      ticketCode: worker.ticket_id,
      branch: worker.branch,
      promptInvocation,
      exec,
      wrapUp: WRAPUP_ENABLED,
      resume: worker.session_id,
      workerId,
      home: worker.home,
      tools,
      onReport: (report) =>
        send({
          t: 'worker.report',
          ticket_id: worker.ticket_id,
          worker_id: workerId,
          dispatch_id: worker.inflight?.dispatch_id || worker.dispatch_id || '',
          report,
        }),
    });
    if (turnAbandoned(workerId, worker, worker.ticket_id)) {
      cancelled.delete(worker.ticket_id);
      return;
    }
    if (result.sessionId) worker.session_id = result.sessionId;
    worker.turn = (worker.turn || 0) + 1;
    if (!result.ok) {
      steerInbox.complete(
        workerId,
        batch,
        { ok: false, summary: result.summary, tokens_used: Number(result.tokens) || 0 },
        send,
      );
      clearInflight(workerId, worker, inflight);
      return;
    }
    const collected = await collectResult(worker, { id: worker.ticket_id }, base, worker.branch, workerId);
    if (collected.aborted || turnAbandoned(workerId, worker, worker.ticket_id)) {
      cancelled.delete(worker.ticket_id);
      return;
    }
    collected.summary = result.summary;
    collected.tokens_used = Number(result.tokens) || 0;
    steerInbox.complete(workerId, batch, collected, send);
    clearInflight(workerId, worker, inflight);
  } catch (error) {
    failed = true;
    console.log(`[node] follow-up failed for ${workerId}: ${error.message}`);
  } finally {
    if (inflight && !shuttingDown) safeClearInflight(workerId, worker, inflight);
    owned.delete(workerId);
    // The next follow-up may have been queued while this batch was verifying.
    // Start it here; do not wait for another control-plane frame.
    if (!failed && !shuttingDown && !abandonedTurns.has(worker) && state.workers[workerId] === worker) {
      maybeProcessSteers(workerId);
    }
  }
}

function maybeProcessSteers(workerId) {
  if ((steerQueues.get(workerId) || []).length) void processSteers(workerId);
}

function releaseWorker(workerId, reason) {
  const inflight = releasing.get(workerId);
  if (inflight) return inflight;
  const worker = state.workers[workerId];
  if (worker) abandonedTurns.add(worker);
  const pending = verifications.get(workerId);
  let job;
  job = completeRelease(workerId, worker, pending, reason).finally(() => {
    if (releasing.get(workerId) === job) releasing.delete(workerId);
  });
  releasing.set(workerId, job);
  return job;
}

async function completeRelease(workerId, worker, pending, reason) {
  console.log(`[node] releasing ${workerId}: ${reason}`);
  if (typeof pending?.abort === 'function') {
    // abort() arms verification's own kill grace. Do not signal that child again here.
    pending.abort();
    try {
      await pending;
    } catch {
      /* the verifier settled on its own */
    }
  } else {
    const child = busy.get(workerId);
    if (child) {
      busy.delete(workerId);
      killGroup(child, 'SIGTERM');
      if (child.exitCode == null && child.signalCode == null) {
        const timer = setTimeout(() => killGroup(child, 'SIGKILL'), 10_000);
        child.once('close', () => clearTimeout(timer));
      }
    }
  }
  if (worker && state.workers[workerId] === worker) cleanupWorker(workerId);
}

async function reportBaseline(repoTarget) {
  if (!BASELINE_COMMAND || baselineRunning.has(repoTarget)) return;
  const repo = REPO_MAP[repoTarget] || '';
  if (!repo || !existsSync(repo)) {
    const message = 'repository not configured';
    const skipped = (command) =>
      command
        ? { state: 'error', command, exit_code: null, log_tail: message, duration_ms: 0 }
        : { state: 'skipped', command: '', exit_code: null, log_tail: '', duration_ms: 0 };
    send({
      t: 'baseline',
      repo_target: repoTarget,
      base_commit: '',
      verify: skipped(VERIFY_COMMAND),
      full: skipped(BASELINE_COMMAND),
    });
    return;
  }
  baselineRunning.add(repoTarget);
  try {
    const payload = await probeBaseline({
      repo,
      repoTarget,
      verifyCommand: VERIFY_COMMAND,
      baselineCommand: BASELINE_COMMAND,
      env,
      verifyTimeoutMs: VERIFY_TIMEOUT_MS,
      baselineTimeoutMs: BASELINE_TIMEOUT_MS,
      runGit: (args) => runGit(repo, args, { timeout: 120_000 }),
      runVerify: verifyCommand,
    });
    send(payload);
  } catch (error) {
    console.log(`[node] baseline probe failed for ${repoTarget}: ${error.message}`);
  } finally {
    baselineRunning.delete(repoTarget);
  }
}

function connect() {
  ws = new WebSocket(CONTROLLER_URL);
  ws.on('open', () => {
    backoff = 1000;
    send({
      t: 'node.register',
      node_id: NODE_ID,
      token: NODE_TOKEN,
      name: env.NODE_NAME || NODE_ID,
      host: hostname(),
      repo_targets: REPO_TARGETS,
      capabilities: [
        'steer',
        'reuse',
        'verify',
        ...(BASELINE_COMMAND ? ['baseline'] : []),
        ...(SANDBOX_ENABLED ? ['sandbox'] : []),
      ],
      push_branch: PUSH_BRANCH,
      max_workers: MAX_WORKERS,
      workers: Object.entries(state.workers).map(([id, worker]) => ({
        worker_id: id,
        session_id: worker.session_id,
        repo_target: worker.repo_target,
        busy:
          workerBusy(id) ||
          (!!worker.dispatch_id && pendingFrames.hasPrefix(`result:${worker.dispatch_id}`)),
      })),
    });
    clearInterval(heartbeat);
    heartbeat = setInterval(() => send({ t: 'node.heartbeat' }), HEARTBEAT_MS);
  });
  ws.on('message', (raw) => {
    let message;
    try {
      message = JSON.parse(raw.toString());
    } catch {
      return;
    }
    if (message.t === 'error') {
      console.error(`[node] control rejected the registration: ${message.reason}`);
      if (message.reason === 'push_requires_independent_verification') {
        // The control will not accept a pushing node without independent verification.
        // Exiting makes the misconfiguration visible to supervisord instead of retrying.
        process.exit(1);
      }
    } else if (message.t === 'node.registered') {
      console.log(`[node] ${NODE_ID} registered (${REPO_TARGETS.join(',') || 'no repo targets'})`);
      flushPending();
      for (const workerId of steerQueues.keys()) maybeProcessSteers(workerId);
      if (BASELINE_COMMAND) {
        for (const target of REPO_TARGETS) void reportBaseline(target);
      }
    } else if (message.t === 'baseline.probe') {
      const target = String(message.repo_target || '');
      if (BASELINE_COMMAND && REPO_TARGETS.includes(target)) void reportBaseline(target);
    } else if (message.t === 'result.ack') {
      pendingFrames.ack(`result:${message.dispatch_id}`);
    } else if (message.t === 'steer.ack') {
      steerInbox.acknowledge(message);
    } else if (message.t === 'worker.create') {
      createWorker(message).catch((error) =>
        send({ t: 'worker.create_failed', worker_id: message.worker_id, reason: error.message }),
      );
    } else if (message.t === 'dispatch') {
      runTask(message).catch((error) => {
        const workerId = message.worker_id;
        const ticketId = message.ticket?.id;
        const worker = state.workers[workerId];
        if (
          shuttingDown ||
          !worker ||
          abandonedTurns.has(worker) ||
          (ticketId && cancelled.has(ticketId))
        ) {
          if (ticketId) cancelled.delete(ticketId);
          return;
        }
        sendQueued(`result:${message.dispatch_id || workerId}`, {
          t: 'result',
          dispatch_id: message.dispatch_id || '',
          ticket_id: ticketId,
          worker_id: workerId,
          result: { ok: false, summary: `node error: ${error.message}` },
        });
      });
    } else if (message.t === 'worker.steer') {
      if (steerInbox.receive(message, send)) maybeProcessSteers(message.worker_id);
    } else if (message.t === 'worker.release') {
      const workerId = message.worker_id;
      releaseWorker(workerId, message.reason || 'control plane')
        .then(() => send({ t: 'worker.released', worker_id: workerId }))
        .catch((error) => console.log(`[node] release failed for ${workerId}: ${error.message}`));
    } else if (message.t === 'cancel') {
      cancelled.add(message.ticket_id);
      releaseWorker(message.worker_id, 'cancelled').catch((error) =>
        console.log(`[node] cancel failed for ${message.worker_id}: ${error.message}`),
      );
    }
  });
  ws.on('close', () => {
    clearInterval(heartbeat);
    console.log(`[node] disconnected; reconnecting in ${backoff / 1000}s`);
    setTimeout(connect, backoff);
    backoff = Math.min(backoff * 2, 30_000);
  });
  ws.on('error', (error) => console.error('[node] websocket error:', error.message));
}

function shutdown(signal) {
  if (shuttingDown) return;
  shuttingDown = true;
  for (const pending of verifications.values()) {
    if (typeof pending.abort === 'function') pending.abort();
  }
  const live = [...busy.values()];
  console.log(`[node] ${signal}: stopping ${live.length} worker(s)`);
  for (const child of live) killGroup(child, 'SIGTERM');
  const finish = () => {
    for (const child of live) killGroup(child, 'SIGKILL');
    for (const workerId of busy.keys()) killWorkerProcesses(workerId);
    process.exit(0);
  };
  if (!live.length) {
    finish();
    return;
  }
  setTimeout(finish, 10_000).unref();
  let left = live.length;
  for (const child of live) child.once('close', () => { if (--left <= 0) finish(); });
}
for (const signal of ['SIGTERM', 'SIGINT', 'SIGHUP']) {
  process.on(signal, () => shutdown(signal));
}

function runWorkerRecovery(workerId, worker, inflight) {
  return recoverInflightWorker({
    workerId,
    worker,
    inflight,
    collectResult,
    pendingFrames,
    flushPending,
    steerInbox,
    send,
    clearInflight,
    isAborted: () => {
      if (turnAbandoned(workerId, worker, inflight.ticket_id)) {
        if (inflight.ticket_id) cancelled.delete(inflight.ticket_id);
        return true;
      }
      return false;
    },
    isShuttingDown: () => shuttingDown,
    log: (line) => console.log(line),
  })
    .finally(() => {
      recovering.delete(workerId);
    })
    .then((outcome) => {
      if (
        outcome.status === 'recovered' &&
        !shuttingDown &&
        !abandonedTurns.has(worker) &&
        state.workers[workerId] === worker
      ) {
        maybeProcessSteers(workerId);
      }
      return outcome;
    });
}

function startRecovery() {
  const jobs = scanWorkersForRecovery({
    workers: state.workers,
    pendingFrames,
    countCommits: (worktree, base) => git(worktree, 'rev-list', '--count', `${base}..HEAD`),
    clearInflight: safeClearInflight,
    markRecovering: (workerId) => recovering.add(workerId),
    log: (line) => console.log(line),
  });
  return () => {
    for (const { workerId, worker, inflight } of jobs) {
      void runWorkerRecovery(workerId, worker, inflight);
    }
  };
}

const launchRecovery = startRecovery();
console.log(
  `[node] ${NODE_ID} -> ${CONTROLLER_URL} (repo targets ${REPO_TARGETS.join(',') || 'none'}, ` +
    `max workers ${MAX_WORKERS}, sandbox ${SANDBOX_ENABLED ? 'on' : 'off'})`,
);
connect();
launchRecovery();
