import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { WebSocketServer } from 'ws';

import { PendingFrames } from '../outbox.mjs';
import { writeStateFile } from '../state-file.mjs';

const AGENT_PATH = join(dirname(fileURLToPath(import.meta.url)), '..', 'node-agent.mjs');

function quoteSh(value) {
  return `'${String(value).replace(/'/g, `'\\''`)}'`;
}

function nodeCommand(source) {
  const executable = process.execPath.replace(/\\/g, '/');
  return `${quoteSh(executable)} -e ${quoteSh(source)}`;
}

function git(cwd, ...args) {
  return execFileSync('git', ['-C', cwd, ...args], {
    encoding: 'utf8',
    timeout: 30_000,
  }).trim();
}

function makeWorkspace(t, workerId) {
  const dir = mkdtempSync(join(tmpdir(), 'skein-interrupted-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const repo = join(dir, 'repo');
  mkdirSync(repo, { recursive: true });
  git(repo, 'init');
  git(repo, 'config', 'user.email', 'test@example.invalid');
  git(repo, 'config', 'user.name', 'Skein Test');
  writeFileSync(join(repo, 'app.txt'), 'v1\n');
  git(repo, 'add', 'app.txt');
  git(repo, 'commit', '-m', 'initial');

  const worktree = join(dir, `wt-${workerId}`);
  git(repo, 'worktree', 'add', '--detach', worktree);
  const home = join(dir, `home-${workerId}`);
  mkdirSync(join(home, '.claude'), { recursive: true });
  mkdirSync(join(home, '.npm'), { recursive: true });
  const stateDir = join(dir, 'state');
  mkdirSync(stateDir, { recursive: true });

  const base = git(worktree, 'rev-parse', '--short', 'HEAD');
  return { dir, repo, worktree, home, stateDir, base };
}

function commitChange(worktree, branch, filename, content, message) {
  git(worktree, 'checkout', '-B', branch);
  writeFileSync(join(worktree, filename), content);
  git(worktree, 'add', filename);
  git(worktree, 'commit', '-m', message);
  return git(worktree, 'rev-parse', 'HEAD');
}

function startFakeControlPlane(t) {
  return new Promise((resolve, reject) => {
    const wss = new WebSocketServer({ host: '127.0.0.1', port: 0 });
    const frames = [];
    const waiters = [];
    let socket = null;

    const notify = () => {
      for (let i = waiters.length - 1; i >= 0; i -= 1) {
        const waiter = waiters[i];
        const match = frames.find(waiter.predicate);
        if (match) {
          clearTimeout(waiter.timer);
          waiters.splice(i, 1);
          waiter.resolve(match);
        }
      }
    };

    wss.on('connection', (ws) => {
      socket = ws;
      ws.on('message', (raw) => {
        const msg = JSON.parse(raw.toString());
        frames.push(msg);
        notify();
      });
    });

    t.after(async () => {
      if (socket) socket.terminate();
      await new Promise((done) => wss.close(() => done()));
    });

    wss.on('error', reject);
    wss.on('listening', () => {
      const { port } = wss.address();
      resolve({
        url: `ws://127.0.0.1:${port}/api/agent/channel`,
        frames,
        send(message) {
          assert.ok(socket, 'expected connected node socket');
          socket.send(JSON.stringify(message));
        },
        waitFor(predicate, timeoutMs = 8000) {
          const existing = frames.find(predicate);
          if (existing) return Promise.resolve(existing);
          return new Promise((res, rej) => {
            const timer = setTimeout(() => {
              rej(new Error(`timed out waiting for frame; saw: ${JSON.stringify(frames)}`));
            }, timeoutMs);
            waiters.push({ predicate, resolve: res, timer });
          });
        },
      });
    });
  });
}

function spawnNodeAgent(t, { url, stateDir, verifyCommand = '', agentMarker, pushBranch = '0', extraEnv = {} }) {
  const child = spawn(process.execPath, [AGENT_PATH], {
    env: {
      ...process.env,
      CONTROLLER_URL: url,
      NODE_TOKEN: 'test-node-token',
      NODE_ID: 'n-test',
      REPO_TARGETS: 'demo',
      NODE_STATE_DIR: stateDir,
      PUSH_BRANCH: pushBranch,
      VERIFY_COMMAND: verifyCommand,
      SANDBOX_ENABLED: '0',
      CLAUDE_BIN: agentMarker || join(stateDir, 'missing-claude-bin'),
      ...extraEnv,
    },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let logs = '';
  child.stdout.on('data', (chunk) => {
    logs += chunk.toString();
  });
  child.stderr.on('data', (chunk) => {
    logs += chunk.toString();
  });

  t.after(async () => {
    if (child.exitCode === null && child.signalCode === null) {
      child.kill();
      await new Promise((done) => {
        const timer = setTimeout(done, 2000);
        child.once('close', () => {
          clearTimeout(timer);
          done();
        });
      });
    }
  });

  return { child, logs: () => logs };
}

async function waitUntil(check, timeoutMs = 5000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (check()) return;
    await new Promise((r) => setTimeout(r, 25));
  }
  assert.fail('condition not satisfied before timeout');
}

test('interrupted dispatch with commit recovers without re-running agent', async (t) => {
  const ws = makeWorkspace(t, 'w1');
  const headSha = commitChange(ws.worktree, 'fix/t-1', 'fix.txt', 'patched\n', 'T-1 fix');
  const statePath = join(ws.stateDir, 'node-state.json');
  writeStateFile(statePath, {
    workers: {
      w1: {
        session_id: 's-1',
        ticket_id: 't-1',
        dispatch_id: 'd-1',
        repo_target: 'demo',
        repo: ws.repo,
        worktree: ws.worktree,
        home: ws.home,
        branch: '',
        head_sha: '',
        turn: 0,
        state: 'idle',
        inflight: {
          kind: 'dispatch',
          dispatch_id: 'd-1',
          ticket_id: 't-1',
          base: ws.base,
          branch: 'fix/t-1',
        },
      },
    },
    steers: {},
  });

  const server = await startFakeControlPlane(t);
  spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir });

  const reg = await server.waitFor((f) => f.t === 'node.register');
  const reported = reg.workers.find((w) => w.worker_id === 'w1');
  assert.ok(reported);
  assert.equal(reported.busy, true);

  server.send({ t: 'node.registered', node_id: 'n-test' });
  const resultFrame = await server.waitFor((f) => f.t === 'result' && f.dispatch_id === 'd-1');
  assert.equal(resultFrame.ticket_id, 't-1');
  assert.equal(resultFrame.worker_id, 'w1');
  assert.equal(resultFrame.result.ok, true);
  assert.equal(resultFrame.result.recovered, true);
  assert.equal(resultFrame.result.branch, 'fix/t-1');
  assert.equal(resultFrame.result.base_commit, ws.base);
  assert.equal(resultFrame.result.head_sha, headSha);
  assert.match(resultFrame.result.commits, /T-1 fix/);

  server.send({ t: 'result.ack', dispatch_id: 'd-1', worker_id: 'w1' });
  await waitUntil(() => new PendingFrames(join(ws.stateDir, 'pending-frames.json')).all().length === 0);

  const persisted = JSON.parse(readFileSync(statePath, 'utf8'));
  assert.equal(persisted.workers.w1.inflight, undefined);
  assert.equal(persisted.workers.w1.head_sha, headSha);
  assert.equal(persisted.workers.w1.branch, 'fix/t-1');
});

test('interrupted dispatch with zero commits clears inflight and reports idle for replay', async (t) => {
  const ws = makeWorkspace(t, 'w2');
  const statePath = join(ws.stateDir, 'node-state.json');
  writeStateFile(statePath, {
    workers: {
      w2: {
        session_id: '',
        ticket_id: 't-2',
        dispatch_id: 'd-2',
        repo_target: 'demo',
        repo: ws.repo,
        worktree: ws.worktree,
        home: ws.home,
        branch: '',
        head_sha: '',
        turn: 0,
        state: 'idle',
        inflight: {
          kind: 'dispatch',
          dispatch_id: 'd-2',
          ticket_id: 't-2',
          base: ws.base,
          branch: 'fix/t-2',
        },
      },
    },
    steers: {},
  });

  const server = await startFakeControlPlane(t);
  spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir });

  const reg = await server.waitFor((f) => f.t === 'node.register');
  const reported = reg.workers.find((w) => w.worker_id === 'w2');
  assert.ok(reported);
  assert.equal(reported.busy, false);

  server.send({ t: 'node.registered', node_id: 'n-test' });
  await new Promise((r) => setTimeout(r, 150));

  assert.equal(server.frames.some((f) => f.t === 'result'), false);
  const persisted = JSON.parse(readFileSync(statePath, 'utf8'));
  assert.equal(persisted.workers.w2.inflight, undefined);
});

test('interrupted dispatch with existing outbox result clears inflight without re-collecting', async (t) => {
  const ws = makeWorkspace(t, 'w3');
  commitChange(ws.worktree, 'fix/t-3', 'fix.txt', 'committed\n', 'T-3 fix');
  const statePath = join(ws.stateDir, 'node-state.json');
  writeStateFile(statePath, {
    workers: {
      w3: {
        session_id: '',
        ticket_id: 't-3',
        dispatch_id: 'd-3',
        repo_target: 'demo',
        repo: ws.repo,
        worktree: ws.worktree,
        home: ws.home,
        branch: 'fix/t-3',
        head_sha: 'already-saved-sha',
        turn: 1,
        state: 'idle',
        inflight: {
          kind: 'dispatch',
          dispatch_id: 'd-3',
          ticket_id: 't-3',
          base: ws.base,
          branch: 'fix/t-3',
        },
      },
    },
    steers: {},
  });
  const outbox = new PendingFrames(join(ws.stateDir, 'pending-frames.json'));
  outbox.add('result:d-3', {
    t: 'result',
    dispatch_id: 'd-3',
    ticket_id: 't-3',
    worker_id: 'w3',
    result: { ok: true, head_sha: 'already-saved-sha', summary: 'original' },
  });

  const server = await startFakeControlPlane(t);
  spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir });

  const reg = await server.waitFor((f) => f.t === 'node.register');
  assert.equal(reg.workers.find((w) => w.worker_id === 'w3').busy, true);

  server.send({ t: 'node.registered', node_id: 'n-test' });
  const resultFrame = await server.waitFor((f) => f.t === 'result' && f.dispatch_id === 'd-3');
  assert.equal(resultFrame.result.head_sha, 'already-saved-sha');
  assert.equal(resultFrame.result.recovered, undefined);

  const persisted = JSON.parse(readFileSync(statePath, 'utf8'));
  assert.equal(persisted.workers.w3.inflight, undefined);
});

test('interrupted steer with commit recovers via steerInbox.complete with recovered:true', async (t) => {
  const ws = makeWorkspace(t, 'w4');
  const firstSha = commitChange(ws.worktree, 'fix/t-4', 'a.txt', 'first\n', 'T-4 initial');
  const secondSha = commitChange(ws.worktree, 'fix/t-4', 'b.txt', 'steer\n', 'T-4 steer');
  const statePath = join(ws.stateDir, 'node-state.json');
  writeStateFile(statePath, {
    workers: {
      w4: {
        session_id: 's-4',
        ticket_id: 't-4',
        dispatch_id: 'd-4',
        repo_target: 'demo',
        repo: ws.repo,
        worktree: ws.worktree,
        home: ws.home,
        branch: 'fix/t-4',
        head_sha: firstSha,
        turn: 1,
        state: 'idle',
        inflight: {
          kind: 'steer',
          ticket_id: 't-4',
          base: firstSha,
          branch: 'fix/t-4',
          trigger_ids: ['tr-1'],
        },
      },
    },
    steers: {
      w4: [{ trigger_id: 'tr-1', text: 'also update b.txt' }],
    },
  });

  const server = await startFakeControlPlane(t);
  spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir });

  await server.waitFor((f) => f.t === 'node.register');
  server.send({ t: 'node.registered', node_id: 'n-test' });

  const steerFrame = await server.waitFor((f) => f.t === 'steer_applied' && f.trigger_id === 'tr-1');
  assert.equal(steerFrame.worker_id, 'w4');
  assert.equal(steerFrame.result.ok, true);
  assert.equal(steerFrame.result.recovered, true);
  assert.equal(steerFrame.result.head_sha, secondSha);
  assert.match(steerFrame.result.commits, /T-4 steer/);

  server.send({ t: 'steer.ack', worker_id: 'w4', trigger_id: 'tr-1' });
  await waitUntil(() => new PendingFrames(join(ws.stateDir, 'pending-frames.json')).all().length === 0);

  const persisted = JSON.parse(readFileSync(statePath, 'utf8'));
  assert.equal(persisted.workers.w4.inflight, undefined);
  assert.deepEqual(persisted.workers.w4.applied_steers, ['tr-1']);
  assert.equal(persisted.steers.w4, undefined);
});

test('a follow-up result reports evidence from the ticket baseline, not just the last turn', async (t) => {
  const ws = makeWorkspace(t, 'w8');
  const baseline = git(ws.worktree, 'rev-parse', 'HEAD');
  const firstSha = commitChange(ws.worktree, 'fix/t-8', 'a.txt', 'first\n', 'T-8 initial');
  const secondSha = commitChange(ws.worktree, 'fix/t-8', 'b.txt', 'steer\n', 'T-8 steer');
  const statePath = join(ws.stateDir, 'node-state.json');
  writeStateFile(statePath, {
    workers: {
      w8: {
        session_id: 's-8',
        ticket_id: 't-8',
        dispatch_id: 'd-8',
        repo_target: 'demo',
        repo: ws.repo,
        worktree: ws.worktree,
        home: ws.home,
        branch: 'fix/t-8',
        head_sha: firstSha,
        baseline,
        turn: 1,
        state: 'idle',
        inflight: {
          kind: 'steer',
          ticket_id: 't-8',
          base: firstSha,
          branch: 'fix/t-8',
          trigger_ids: ['tr-8'],
        },
      },
    },
    steers: {
      w8: [{ trigger_id: 'tr-8', text: 'also update b.txt' }],
    },
  });

  const server = await startFakeControlPlane(t);
  spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir });

  await server.waitFor((f) => f.t === 'node.register');
  server.send({ t: 'node.registered', node_id: 'n-test' });

  const steerFrame = await server.waitFor((f) => f.t === 'steer_applied' && f.trigger_id === 'tr-8');
  const result = steerFrame.result;
  assert.equal(result.head_sha, secondSha);
  assert.equal(result.base_sha, baseline);
  assert.equal(result.base_commit, ws.base);
  assert.match(result.commits, /T-8 initial/);
  assert.match(result.commits, /T-8 steer/);
  assert.match(result.diffstat, /a\.txt/);
  assert.match(result.diffstat, /b\.txt/);
  assert.deepEqual(result.changed_files, ['a.txt', 'b.txt']);

  server.send({ t: 'steer.ack', worker_id: 'w8', trigger_id: 'tr-8' });
  await waitUntil(() => new PendingFrames(join(ws.stateDir, 'pending-frames.json')).all().length === 0);
});

test('recovery reports busy and rejects concurrent dispatch while async verification runs', async (t) => {
  const ws = makeWorkspace(t, 'w5');
  const headSha = commitChange(ws.worktree, 'fix/t-5', 'fix.txt', 'verified\n', 'T-5 fix');
  const statePath = join(ws.stateDir, 'node-state.json');
  writeStateFile(statePath, {
    workers: {
      w5: {
        session_id: 's-5',
        ticket_id: 't-5',
        dispatch_id: 'd-5',
        repo_target: 'demo',
        repo: ws.repo,
        worktree: ws.worktree,
        home: ws.home,
        branch: '',
        head_sha: '',
        turn: 0,
        state: 'idle',
        inflight: {
          kind: 'dispatch',
          dispatch_id: 'd-5',
          ticket_id: 't-5',
          base: ws.base,
          branch: 'fix/t-5',
        },
      },
    },
    steers: {},
  });

  const server = await startFakeControlPlane(t);
  const verifyCmd = nodeCommand('setTimeout(() => { process.stdout.write("verified-ok"); process.exit(0); }, 450)');
  spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir, verifyCommand: verifyCmd });

  const reg = await server.waitFor((f) => f.t === 'node.register');
  const reported = reg.workers.find((w) => w.worker_id === 'w5');
  assert.ok(reported);
  assert.equal(reported.busy, true);

  server.send({ t: 'node.registered', node_id: 'n-test' });
  // Send a concurrent dispatch while verification is still running; node must nack it.
  server.send({
    t: 'dispatch',
    worker_id: 'w5',
    dispatch_id: 'd-5-replay',
    ticket: { id: 't-5', code: 'T-5', title: 'Replay', summary: '', repo_target: 'demo' },
  });

  const nack = await server.waitFor((f) => f.t === 'nack' && f.worker_id === 'w5');
  assert.equal(nack.reason, 'worker is busy');

  const resultFrame = await server.waitFor((f) => f.t === 'result' && f.dispatch_id === 'd-5');
  assert.equal(resultFrame.result.ok, true);
  assert.equal(resultFrame.result.recovered, true);
  assert.equal(resultFrame.result.head_sha, headSha);
  assert.equal(resultFrame.result.verification.state, 'passed');
  assert.equal(resultFrame.result.verification.exit_code, 0);
  assert.equal(resultFrame.result.verification.log_tail, 'verified-ok');

  server.send({ t: 'result.ack', dispatch_id: 'd-5', worker_id: 'w5' });
  await waitUntil(() => new PendingFrames(join(ws.stateDir, 'pending-frames.json')).all().length === 0);
  const persisted = JSON.parse(readFileSync(statePath, 'utf8'));
  assert.equal(persisted.workers.w5.inflight, undefined);
  assert.equal(existsSync(join(ws.stateDir, 'missing-claude-bin')), false);
});

test('worker.create with resume checks out the candidate head', async (t) => {
  const ws = makeWorkspace(t, 'w6');
  const headSha = commitChange(ws.worktree, 'fix/t-6', 'fix.txt', 'resumed\n', 'T-6 resume');
  git(ws.worktree, 'checkout', '--detach', ws.base);

  const server = await startFakeControlPlane(t);
  spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir });
  await server.waitFor((f) => f.t === 'node.register');
  server.send({ t: 'node.registered', node_id: 'n-test' });
  server.send({
    t: 'worker.create',
    worker_id: 'w6',
    dispatch_id: 'd-6',
    repo_target: 'demo',
    repo: ws.repo,
    resume: { head_sha: headSha, branch: 'fix/t-6' },
  });

  const created = await server.waitFor((f) => f.t === 'worker.created' && f.worker_id === 'w6');
  assert.ok(created);
  assert.equal(git(ws.worktree, 'rev-parse', 'HEAD'), headSha);
});

test('a node with BASELINE_COMMAND probes its repo targets at registration', async (t) => {
  const ws = makeWorkspace(t, 'w-base');
  const server = await startFakeControlPlane(t);
  spawnNodeAgent(t, {
    url: server.url,
    stateDir: ws.stateDir,
    verifyCommand: nodeCommand('process.exit(0)'),
    extraEnv: {
      REPO_MAP: JSON.stringify({ demo: ws.repo }),
      BASELINE_COMMAND: nodeCommand('process.exit(3)'),
      BASELINE_TIMEOUT_MS: '20000',
    },
  });
  const reg = await server.waitFor((f) => f.t === 'node.register');
  assert.ok(reg.capabilities.includes('baseline'));
  server.send({ t: 'node.registered', node_id: 'n-test' });
  const frame = await server.waitFor((f) => f.t === 'baseline', 20_000);
  assert.equal(frame.repo_target, 'demo');
  assert.equal(frame.base_commit, git(ws.repo, 'rev-parse', 'HEAD'));
  assert.equal(frame.verify.state, 'passed');
  assert.equal(frame.full.state, 'failed');
  assert.equal(frame.full.exit_code, 3);
});

test('a push-enabled node exits when the control rejects the capability', async (t) => {
  const ws = makeWorkspace(t, 'w7');
  const server = await startFakeControlPlane(t);
  const node = spawnNodeAgent(t, {
    url: server.url,
    stateDir: ws.stateDir,
    pushBranch: '1',
  });

  const reg = await server.waitFor((f) => f.t === 'node.register');
  assert.equal(reg.push_branch, true);

  const closed = new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('node did not exit')), 5000);
    node.child.once('close', (code) => {
      clearTimeout(timer);
      resolve(code);
    });
  });
  server.send({ t: 'error', reason: 'push_requires_independent_verification' });
  assert.equal(await closed, 1);
});
