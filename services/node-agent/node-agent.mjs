#!/usr/bin/env node
// Skein node agent: dials out to the control plane, registers the repo targets it serves,
// creates one isolated worker per dispatch, runs a coding agent, pushes a fix branch, and
// returns the evidence (branch, commits, diffstat, push result, verification).
//
// The node holds a node token, not the control-plane master token. The worker gets a strict
// environment allowlist; it never sees the node token.
import WebSocket from 'ws';
import { spawn, spawnSync, execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { hostname } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { TranscriptSync } from './transcript-sync.mjs';
import { PendingFrames } from './outbox.mjs';
import { buildSandboxArgs, sandboxSupported, unitName } from './sandbox.mjs';
import { workerEnvironment } from './worker-env.mjs';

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
const HEARTBEAT_MS = 15_000;
const TASK_TIMEOUT_MS = 20 * 60_000;
const VERIFY_TIMEOUT_MS = 10 * 60_000;

if (!CONTROLLER_URL || !NODE_TOKEN) {
  console.error('[node] CONTROLLER_URL (or SKEIN_CONTROL_URL) and NODE_TOKEN are required');
  process.exit(1);
}

const stateDir = env.NODE_STATE_DIR || join(dirname(fileURLToPath(import.meta.url)), '..', 'data');
mkdirSync(stateDir, { recursive: true });
const stateFile = join(stateDir, 'node-state.json');
let state = { workers: {} };
try {
  state = JSON.parse(readFileSync(stateFile, 'utf8'));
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
for (const workerId of steerQueues.keys()) {
  if (!state.workers[workerId]) steerQueues.delete(workerId);
}
const saveState = () => {
  state.steers = Object.fromEntries(steerQueues);
  writeFileSync(stateFile, JSON.stringify(state, null, 2));
};
const pendingFrames = new PendingFrames(join(stateDir, 'pending-frames.json'));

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

const busy = new Map(); // worker_id -> child process
const cancelled = new Set(); // ticket_id
let ws = null;
let backoff = 1000;
let heartbeat = null;

const WORKER_RULES = `You are a Skein worker. Work only in the current repository.
1. Create or check out the assigned fix branch; keep the base branch untouched.
2. Understand the ticket, make the smallest correct change, and run the repository's tests.
3. Commit your work on the fix branch with the ticket code in the message.
4. Do not push, deploy, merge, or change credentials. The control plane pushes the branch and opens the draft PR.
5. If you are blocked (missing credentials, broken environment), stop and say exactly what is blocking you; never invent a result.
6. Your final message is a short summary: what changed, how you tested it, and any remaining risk.`;

const SAFE_TOOLS =
  env.WORKER_ALLOWED_TOOLS ||
  [
    'Read', 'Glob', 'Grep', 'Edit', 'Write',
    'Bash(git:*)', 'Bash(ls:*)', 'Bash(cat:*)', 'Bash(head:*)', 'Bash(tail:*)',
    'Bash(grep:*)', 'Bash(find:*)', 'Bash(wc:*)', 'Bash(diff:*)', 'Bash(pwd)',
    'Bash(echo:*)', 'Bash(node --check:*)', 'Bash(npm test:*)', 'Bash(npm run test:*)',
    'Bash(npx vitest:*)', 'Bash(python3 -m pytest:*)',
  ].join(',');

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

function git(repo, ...args) {
  return execFileSync('git', ['-C', repo, ...args], {
    encoding: 'utf8',
    timeout: 60_000,
  }).trim();
}

function makeHome(workerId, repo) {
  const home = join(dirname(repo), `home-${workerId}`);
  mkdirSync(join(home, '.claude'), { recursive: true });
  mkdirSync(join(home, '.npm'), { recursive: true });
  return home;
}

function ensureWorktree(workerId, repo) {
  const worktree = join(dirname(repo), `wt-${workerId}`);
  if (!existsSync(worktree)) {
    execFileSync('git', ['-C', repo, 'worktree', 'add', '--detach', worktree], {
      encoding: 'utf8',
      timeout: 120_000,
    });
  }
  return worktree;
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
  removeWorktree(workerId, worker.repo);
  removeHome(workerId, worker.repo);
  delete state.workers[workerId];
  steerQueues.delete(workerId);
  saveState();
  console.log(`[node] worker ${workerId} released`);
}

function runAgent(worktree, prompt, { resume = null, workerId, home, onProgress = () => {} }) {
  return new Promise((resolve) => {
    const args = [
      '-p', prompt,
      '--output-format', 'stream-json',
      '--verbose',
      '--append-system-prompt', WORKER_RULES,
    ];
    if (sandboxed && WORKER_FULL_BYPASS) args.push('--dangerously-skip-permissions');
    else args.push('--permission-mode', 'acceptEdits', '--allowedTools', SAFE_TOOLS);
    if (resume) args.push('--resume', resume);

    let file = CLAUDE_BIN;
    let execArgs = args;
    if (SANDBOX_ENABLED) {
      execArgs = buildSandboxArgs({
        unit: unitName(`agent-${NODE_ID}`, workerId),
        workdir: worktree,
        home,
        command: CLAUDE_BIN,
        args,
      });
      file = 'systemd-run';
    }
    const child = spawn(file, execArgs, {
      cwd: worktree,
      env: { ...workerEnvironment(env), HOME: home },
      stdio: ['ignore', 'pipe', 'pipe'],
      detached: true,
    });
    busy.set(workerId, child);

    let buffer = '';
    let finalText = '';
    let sessionId = resume;
    let errored = null;
    let done = false;
    const timer = setTimeout(() => {
      killGroup(child, 'SIGTERM');
      errored = 'agent timed out';
    }, TASK_TIMEOUT_MS);
    let lastProgress = 0;

    const finish = (ok) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      busy.delete(workerId);
      resolve({ ok, summary: (finalText || errored || '').slice(0, 4000), sessionId });
    };

    const handleLine = (line) => {
      if (!line.trim()) return;
      let message;
      try {
        message = JSON.parse(line);
      } catch {
        return;
      }
      if (message.session_id) sessionId = message.session_id;
      if (message.type === 'assistant' && message.message?.content) {
        for (const content of message.message.content) {
          if (content.type === 'text' && content.text) finalText = content.text;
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
        errored = message.subtype !== 'success' ? message.result || message.subtype : null;
        if (message.result) finalText = message.result;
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

function runVerification(worktree, home) {
  if (!VERIFY_COMMAND) return null;
  const started = Date.now();
  const result = spawnSync('sh', ['-c', VERIFY_COMMAND], {
    cwd: worktree,
    env: { ...workerEnvironment(env), HOME: home },
    encoding: 'utf8',
    timeout: VERIFY_TIMEOUT_MS,
    maxBuffer: 8 * 1024 * 1024,
  });
  const output = `${result.stdout || ''}${result.stderr || ''}`.slice(-4000);
  const state = result.status === 0 ? 'passed' : result.error ? 'error' : 'failed';
  let headSha = '';
  try {
    headSha = git(worktree, 'rev-parse', 'HEAD');
  } catch {
    /* keep empty */
  }
  return {
    state,
    command: VERIFY_COMMAND,
    exit_code: result.status,
    log_tail: output,
    head_sha: headSha,
    started_at: started / 1000,
    finished_at: Date.now() / 1000,
  };
}

function pushBranch(worktree, branch) {
  try {
    git(worktree, 'push', '-u', 'origin', branch);
    return { pushed: true, push_error: '' };
  } catch (error) {
    return { pushed: false, push_error: String(error.message || error).slice(0, 500) };
  }
}

function collectResult(worker, ticket, base, branch) {
  let commits = '';
  let diffstat = '';
  let headSha = '';
  try {
    commits = git(worker.worktree, 'log', '--oneline', `${base}..HEAD`);
    diffstat = git(worker.worktree, 'diff', '--stat', `${base}..HEAD`);
    headSha = git(worker.worktree, 'rev-parse', 'HEAD');
  } catch {
    /* empty result */
  }
  const push = PUSH_BRANCH && commits ? pushBranch(worker.worktree, branch) : { pushed: false, push_error: '' };
  const verification = runVerification(worker.worktree, worker.home);
  worker.head_sha = headSha;
  worker.branch = branch;
  worker.ticket_id = ticket.id;
  saveState();
  return {
    ok: true,
    repo_target: worker.repo_target,
    branch,
    base_commit: base,
    commits,
    diffstat,
    pushed: push.pushed,
    push_error: push.push_error,
    session_id: worker.session_id,
    head_sha: headSha,
    verification,
  };
}

async function createWorker(message) {
  const { worker_id: workerId, dispatch_id: dispatchId, repo_target: repoTarget } = message;
  const repo = message.repo || REPO_MAP[repoTarget] || '';
  if (busy.size >= MAX_WORKERS) {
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
  const worktree = ensureWorktree(workerId, repo);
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
    turn: 0,
    state: 'idle',
  };
  saveState();
  console.log(`[node] worker ${workerId} created for ${repoTarget}`);
  send({ t: 'worker.created', worker_id: workerId, dispatch_id: dispatchId, session_id: '' });
}

async function runTask(message) {
  const { ticket, worker_id: workerId, dispatch_id: dispatchId } = message;
  const worker = state.workers[workerId];
  if (!worker) {
    send({ t: 'nack', ticket_id: ticket.id, worker_id: workerId, reason: 'worker does not exist' });
    return;
  }
  worker.dispatch_id = dispatchId;
  saveState();
  if (busy.has(workerId)) {
    send({ t: 'nack', ticket_id: ticket.id, worker_id: workerId, reason: 'worker is busy' });
    return;
  }
  const branch = `fix/${String(ticket.code || 'ticket').toLowerCase()}`;
  const base = git(worker.worktree, 'rev-parse', '--short', 'HEAD');
  send({ t: 'ack', ticket_id: ticket.id, worker_id: workerId });
  send({
    t: 'progress',
    ticket_id: ticket.id,
    worker_id: workerId,
    step: 'start',
    message: `base ${base}, branch ${branch}`,
    pct: 5,
  });
  const prompt = `Ticket ${ticket.code} (${ticket.source || 'unknown source'} / ${ticket.repo_target})
Title: ${ticket.title}
Summary: ${ticket.summary || ''}
Work branch: ${branch} (create it from the current HEAD; commit all changes there)
Complete this ticket.`;
  const result = await runAgent(worker.worktree, prompt, {
    resume: worker.session_id,
    workerId,
    home: worker.home,
    onProgress: (step, text) =>
      send({ t: 'progress', ticket_id: ticket.id, worker_id: workerId, step, message: text, pct: 50 }),
  });
  if (cancelled.has(ticket.id)) {
    cancelled.delete(ticket.id);
    return;
  }
  if (result.sessionId) worker.session_id = result.sessionId;
  worker.turn = (worker.turn || 0) + 1;
  saveState();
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
      },
    });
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
    maybeProcessSteers(workerId);
    return;
  }
  const collected = collectResult(worker, ticket, base, branch);
  collected.summary = result.summary;
  sendQueued(`result:${dispatchId}`, {
    t: 'result',
    dispatch_id: dispatchId,
    ticket_id: ticket.id,
    worker_id: workerId,
    result: collected,
  });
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
  maybeProcessSteers(workerId);
}

async function processSteers(workerId) {
  const queue = steerQueues.get(workerId) || [];
  if (!queue.length || busy.has(workerId)) return;
  const worker = state.workers[workerId];
  if (!worker) return;
  const batch = [...queue];
  const text = batch.map((item) => `- ${item.text}`).join('\n');
  const prompt = `Follow-up on ticket ${worker.ticket_id}:\n${text}\nStay on branch ${worker.branch}; commit and verify the change.`;
  const result = await runAgent(worker.worktree, prompt, {
    resume: worker.session_id,
    workerId,
    home: worker.home,
  });
  if (result.sessionId) worker.session_id = result.sessionId;
  worker.turn = (worker.turn || 0) + 1;
  const base = git(worker.worktree, 'rev-parse', '--short', 'HEAD~1');
  const collected = collectResult(worker, { id: worker.ticket_id }, base, worker.branch);
  collected.summary = result.summary;
  collected.ok = result.ok;
  for (const item of batch) {
    sendQueued(`steer:${item.trigger_id}`, {
      t: 'steer_applied',
      worker_id: workerId,
      trigger_id: item.trigger_id,
      result: collected,
    });
  }
  const remaining = (steerQueues.get(workerId) || []).filter(
    (item) => !batch.some((done) => done.trigger_id === item.trigger_id),
  );
  if (remaining.length) steerQueues.set(workerId, remaining);
  else steerQueues.delete(workerId);
  saveState();
}

function maybeProcessSteers(workerId) {
  if ((steerQueues.get(workerId) || []).length) void processSteers(workerId);
}

function releaseWorker(workerId, reason) {
  const child = busy.get(workerId);
  if (child) {
    killGroup(child, 'SIGTERM');
    setTimeout(() => killGroup(child, 'SIGKILL'), 10_000);
  }
  console.log(`[node] releasing ${workerId}: ${reason}`);
  cleanupWorker(workerId);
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
      capabilities: ['steer', 'reuse', 'verify'],
      max_workers: MAX_WORKERS,
      workers: Object.entries(state.workers).map(([id, worker]) => ({
        worker_id: id,
        session_id: worker.session_id,
        repo_target: worker.repo_target,
        busy:
          busy.has(id) ||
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
    if (message.t === 'node.registered') {
      console.log(`[node] ${NODE_ID} registered (${REPO_TARGETS.join(',') || 'no repo targets'})`);
      flushPending();
      for (const workerId of steerQueues.keys()) maybeProcessSteers(workerId);
    } else if (message.t === 'result.ack') {
      pendingFrames.ack(`result:${message.dispatch_id}`);
    } else if (message.t === 'steer.ack') {
      pendingFrames.ack(`steer:${message.trigger_id}`);
    } else if (message.t === 'worker.create') {
      createWorker(message).catch((error) =>
        send({ t: 'worker.create_failed', worker_id: message.worker_id, reason: error.message }),
      );
    } else if (message.t === 'dispatch') {
      runTask(message).catch((error) => {
        busy.delete(message.worker_id);
        sendQueued(`result:${message.dispatch_id || message.worker_id}`, {
          t: 'result',
          dispatch_id: message.dispatch_id || '',
          ticket_id: message.ticket.id,
          worker_id: message.worker_id,
          result: { ok: false, summary: `node error: ${error.message}` },
        });
      });
    } else if (message.t === 'worker.steer') {
      const queue = steerQueues.get(message.worker_id) || [];
      queue.push({ trigger_id: message.trigger_id, text: message.text });
      steerQueues.set(message.worker_id, queue);
      saveState();
      send({ t: 'steer_accepted', worker_id: message.worker_id, trigger_id: message.trigger_id });
      maybeProcessSteers(message.worker_id);
    } else if (message.t === 'worker.release') {
      releaseWorker(message.worker_id, message.reason || 'control plane');
      send({ t: 'worker.released', worker_id: message.worker_id });
    } else if (message.t === 'cancel') {
      cancelled.add(message.ticket_id);
      releaseWorker(message.worker_id, 'cancelled');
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

let shuttingDown = false;
function shutdown(signal) {
  if (shuttingDown) return;
  shuttingDown = true;
  const live = [...busy.values()];
  console.log(`[node] ${signal}: stopping ${live.length} worker(s)`);
  for (const child of live) killGroup(child, 'SIGTERM');
  const finish = () => {
    for (const child of live) killGroup(child, 'SIGKILL');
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

console.log(
  `[node] ${NODE_ID} -> ${CONTROLLER_URL} (repo targets ${REPO_TARGETS.join(',') || 'none'}, ` +
    `max workers ${MAX_WORKERS}, sandbox ${SANDBOX_ENABLED ? 'on' : 'off'})`,
);
connect();
