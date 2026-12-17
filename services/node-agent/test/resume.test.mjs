import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { WebSocketServer } from 'ws';

import { readStateFile, writeStateFile } from '../state-file.mjs';

const AGENT_PATH = join(dirname(fileURLToPath(import.meta.url)), '..', 'node-agent.mjs');

function git(cwd, ...args) {
  return execFileSync('git', ['-C', cwd, ...args], {
    encoding: 'utf8',
    timeout: 30_000,
    stdio: ['ignore', 'pipe', 'pipe'],
  }).trim();
}

function gitOut(args) {
  return execFileSync('git', args, {
    encoding: 'utf8',
    timeout: 30_000,
    stdio: ['ignore', 'pipe', 'pipe'],
  }).trim();
}

function makeTemp(t, prefix) {
  const dir = mkdtempSync(join(tmpdir(), prefix));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

function initRepo(dir) {
  mkdirSync(dir, { recursive: true });
  git(dir, 'init', '-b', 'main');
  git(dir, 'config', 'user.email', 'test@example.invalid');
  git(dir, 'config', 'user.name', 'Skein Test');
  writeFileSync(join(dir, 'app.txt'), 'v1\n');
  git(dir, 'add', 'app.txt');
  git(dir, 'commit', '-m', 'initial');
}

function makeLocalRepo(t) {
  const dir = makeTemp(t, 'skein-resume-local-');
  const repo = join(dir, 'repo');
  const stateDir = join(dir, 'state');
  mkdirSync(stateDir, { recursive: true });
  initRepo(repo);
  const base = git(repo, 'rev-parse', 'HEAD');
  writeFileSync(join(repo, 'fix.txt'), 'patched\n');
  git(repo, 'add', 'fix.txt');
  git(repo, 'commit', '-m', 'fix');
  const head = git(repo, 'rev-parse', 'HEAD');
  git(repo, 'branch', 'fix/sk-local');
  git(repo, 'reset', '--hard', base);
  return { dir, repo, stateDir, base, head };
}

function makeOriginClone(t) {
  const dir = makeTemp(t, 'skein-resume-origin-');
  const seed = join(dir, 'seed');
  const origin = join(dir, 'origin.git');
  const repo = join(dir, 'repo');
  const stateDir = join(dir, 'state');
  mkdirSync(stateDir, { recursive: true });
  initRepo(seed);
  gitOut(['init', '--bare', '-b', 'main', origin]);
  git(seed, 'remote', 'add', 'origin', origin);
  git(seed, 'push', '-u', 'origin', 'main');
  gitOut(['clone', origin, repo]);
  return { dir, seed, origin, repo, stateDir };
}

function pushCommit(seed, branch, filename, content, message) {
  git(seed, 'checkout', '-B', branch);
  writeFileSync(join(seed, filename), content);
  git(seed, 'add', filename);
  git(seed, 'commit', '-m', message);
  const sha = git(seed, 'rev-parse', 'HEAD');
  git(seed, 'push', 'origin', branch);
  return sha;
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
        waitFor(predicate, timeoutMs = 15_000) {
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

function spawnNodeAgent(t, { url, stateDir, agentPath = '' }) {
  const child = spawn(process.execPath, [AGENT_PATH], {
    env: {
      ...process.env,
      CONTROLLER_URL: url,
      NODE_TOKEN: 'test-node-token',
      NODE_ID: 'n-test',
      REPO_TARGETS: 'demo',
      NODE_STATE_DIR: stateDir,
      PUSH_BRANCH: '0',
      VERIFY_COMMAND: '',
      SANDBOX_ENABLED: '0',
      MAX_WORKERS: '4',
      GIT_TERMINAL_PROMPT: '0',
      CLAUDE_BIN: agentPath || join(stateDir, 'missing-claude-bin'),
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

function workerRecord(stateDir, workerId) {
  const path = join(stateDir, 'node-state.json');
  if (!existsSync(path)) return undefined;
  const state = JSON.parse(readFileSync(path, 'utf8'));
  return state.workers ? state.workers[workerId] : undefined;
}

async function registerNode(server) {
  await server.waitFor((frame) => frame.t === 'node.register');
  server.send({ t: 'node.registered', node_id: 'n-test' });
}

function createMessage(workerId, repo, resume) {
  return {
    t: 'worker.create',
    worker_id: workerId,
    dispatch_id: `d-${workerId}`,
    repo_target: 'demo',
    repo,
    resume,
  };
}

test('ensureResumeHead accepts a null resume and an empty head sha', async (t) => {
  const ws = makeLocalRepo(t);
  const server = await startFakeControlPlane(t);
  spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir });
  await registerNode(server);

  server.send(createMessage('w-null', ws.repo, null));
  server.send(createMessage('w-empty', ws.repo, { head_sha: '', branch: 'fix/sk-local' }));

  const createdNull = await server.waitFor((frame) => frame.t === 'worker.created' && frame.worker_id === 'w-null');
  const createdEmpty = await server.waitFor((frame) => frame.t === 'worker.created' && frame.worker_id === 'w-empty');
  assert.deepEqual(createdNull.decision_ids, []);
  assert.deepEqual(createdEmpty.decision_ids, []);
  assert.equal(server.frames.some((frame) => frame.t === 'worker.create_failed'), false);
  assert.ok(workerRecord(ws.stateDir, 'w-null'));
  assert.ok(workerRecord(ws.stateDir, 'w-empty'));
});

test('ensureResumeHead detaches a worktree at a local head', async (t) => {
  const ws = makeLocalRepo(t);
  const server = await startFakeControlPlane(t);
  spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir });
  await registerNode(server);

  server.send(createMessage('w-local', ws.repo, {
    head_sha: ws.head,
    branch: 'fix/sk-local',
    decision_ids: ['ad-1', 'ad-2'],
    context: ['approved at head a1b2 by alice'],
  }));

  const created = await server.waitFor((frame) => frame.t === 'worker.created' && frame.worker_id === 'w-local');
  assert.deepEqual(created.decision_ids, ['ad-1', 'ad-2']);
  assert.equal(created.dispatch_id, 'd-w-local');
  assert.equal(created.session_id, '');
  const worktree = join(ws.dir, 'wt-w-local');
  assert.equal(git(worktree, 'rev-parse', 'HEAD'), ws.head);
  assert.equal(git(worktree, 'rev-parse', '--abbrev-ref', 'HEAD'), 'HEAD');
  const saved = workerRecord(ws.stateDir, 'w-local');
  assert.deepEqual(saved.decision_ids, ['ad-1', 'ad-2']);
  assert.deepEqual(saved.resume_context, ['approved at head a1b2 by alice']);
});

test('createWorker echoes an empty decision id list when the field is absent', async (t) => {
  const ws = makeLocalRepo(t);
  const server = await startFakeControlPlane(t);
  spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir });
  await registerNode(server);

  server.send(createMessage('w-absent', ws.repo, { head_sha: ws.head, branch: 'fix/sk-local' }));
  const created = await server.waitFor((frame) => frame.t === 'worker.created' && frame.worker_id === 'w-absent');
  assert.deepEqual(created.decision_ids, []);
  assert.deepEqual(workerRecord(ws.stateDir, 'w-absent').decision_ids, []);
  assert.deepEqual(workerRecord(ws.stateDir, 'w-absent').resume_context, []);
  assert.equal(git(join(ws.dir, 'wt-w-absent'), 'rev-parse', 'HEAD'), ws.head);
});

test('ensureResumeHead fetches a missing head from the origin branch', async (t) => {
  const ws = makeOriginClone(t);
  const sha = pushCommit(ws.seed, 'fix/sk-1234', 'fix.txt', 'from-origin\n', 'resume commit');
  assert.throws(() => git(ws.repo, 'cat-file', '-e', `${sha}^{commit}`));

  const server = await startFakeControlPlane(t);
  const node = spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir });
  await registerNode(server);
  server.send(createMessage('w-fetch', ws.repo, {
    head_sha: sha,
    branch: 'fix/sk-1234',
    decision_ids: ['ad-9'],
  }));

  const created = await server.waitFor(
    (frame) => frame.t === 'worker.created' && frame.worker_id === 'w-fetch',
    20_000,
  );
  assert.deepEqual(created.decision_ids, ['ad-9']);
  assert.equal(git(join(ws.dir, 'wt-w-fetch'), 'rev-parse', 'HEAD'), sha);
  assert.equal(node.logs().includes('resume_sha_unavailable'), false);
});

test('a missing sha with no branch fails and does not register the worker', async (t) => {
  const ws = makeLocalRepo(t);
  const missing = 'a'.repeat(40);
  const server = await startFakeControlPlane(t);
  spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir });
  await registerNode(server);

  server.send(createMessage('w-nobranch', ws.repo, { head_sha: missing, branch: '' }));
  const failed = await server.waitFor((frame) => frame.t === 'worker.create_failed' && frame.worker_id === 'w-nobranch');
  assert.equal(failed.reason, 'resume_sha_unavailable');
  assert.equal(failed.dispatch_id, 'd-w-nobranch');
  assert.equal(server.frames.some((frame) => frame.t === 'worker.created' && frame.worker_id === 'w-nobranch'), false);
  assert.equal(workerRecord(ws.stateDir, 'w-nobranch'), undefined);
});

test('a missing sha that origin also lacks fails and does not register the worker', async (t) => {
  const ws = makeOriginClone(t);
  pushCommit(ws.seed, 'fix/sk-miss', 'other.txt', 'other\n', 'unrelated');
  const missing = 'b'.repeat(40);
  assert.throws(() => git(ws.repo, 'cat-file', '-e', `${missing}^{commit}`));

  const server = await startFakeControlPlane(t);
  spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir });
  await registerNode(server);
  server.send(createMessage('w-miss', ws.repo, { head_sha: missing, branch: 'fix/sk-miss' }));

  const failed = await server.waitFor(
    (frame) => frame.t === 'worker.create_failed' && frame.worker_id === 'w-miss',
    20_000,
  );
  assert.equal(failed.reason, 'resume_sha_unavailable');
  assert.equal(failed.dispatch_id, 'd-w-miss');
  assert.equal(server.frames.some((frame) => frame.t === 'worker.created' && frame.worker_id === 'w-miss'), false);
  assert.equal(workerRecord(ws.stateDir, 'w-miss'), undefined);
});

test('state file round-trips decision ids and defaults a missing key to []', () => {
  const dir = mkdtempSync(join(tmpdir(), 'skein-resume-state-'));
  try {
    const path = join(dir, 'node-state.json');
    writeStateFile(path, {
      workers: {
        w1: {
          session_id: 's-1',
          decision_ids: ['ad-1', 'ad-2'],
          resume_context: ['note'],
        },
      },
      steers: {},
    });
    const loaded = readStateFile(path);
    assert.deepEqual(loaded.workers.w1.decision_ids, ['ad-1', 'ad-2']);
    assert.deepEqual(loaded.workers.w1.resume_context, ['note']);

    writeStateFile(path, {
      workers: {
        w2: { session_id: 'old', worktree: '/tmp/wt', home: '/tmp/home' },
      },
      steers: { w2: [] },
    });
    const old = readStateFile(path);
    assert.deepEqual(old.workers.w2.decision_ids, []);
    assert.equal(old.workers.w2.session_id, 'old');
    assert.deepEqual(old.steers, { w2: [] });
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

function ticketPrompt(ticket, branch) {
  const acceptance = Array.isArray(ticket.acceptance) ? ticket.acceptance.map(String) : [];
  const acceptanceBlock = acceptance.length
    ? `Acceptance criteria:\n${acceptance.map((item) => `- ${item}`).join('\n')}\n`
    : '';
  const reproductionBlock = ticket.reproduction
    ? `Reproduction:\n${ticket.reproduction}\n`
    : '';
  return `Ticket ${ticket.code} (${ticket.source || 'unknown source'} / ${ticket.repo_target})
Title: ${ticket.title}
Summary: ${ticket.summary || ''}
${acceptanceBlock}${reproductionBlock}Work branch: ${branch} (create it from the current HEAD; commit all changes there)
Time budget: about 20 minutes; commit and stop once the change is verified.
Verification: from the worktree root run exactly this and make sure it passes:
(none configured)
Once it passes, commit and stop. Do not run other test files, and do not start tests in
the background. Put new tests in files the verification command already runs; other test
files are not checked by verification.
Scope: change only what this ticket needs. Mention unrelated existing failures in your final
summary instead of fixing them. Do not install dependencies or run the whole test suite unless
the ticket asks for it.
Complete this ticket.`;
}

function writeFakeAgent(dir) {
  const promptFile = join(dir, 'prompt.txt');
  const agent = join(dir, 'fake-agent.mjs');
  writeFileSync(
    agent,
    `import { writeFileSync } from 'node:fs';
const args = process.argv.slice(2);
const index = args.indexOf('-p');
const prompt = index >= 0 ? String(args[index + 1] || '') : '';
writeFileSync(${JSON.stringify(promptFile)}, prompt);
process.stdout.write(JSON.stringify({ type: 'result', subtype: 'success', result: 'ok', session_id: 's-resume' }) + '\\n');
`,
  );
  return { agent, promptFile };
}

async function waitForPrompt(path, timeoutMs = 15_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (existsSync(path)) return readFileSync(path, 'utf8');
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  assert.fail(`prompt file was not written: ${path}`);
}

test('a resume dispatch appends advisory context and a plain dispatch does not', async (t) => {
  const ws = makeLocalRepo(t);
  const { agent, promptFile } = writeFakeAgent(ws.dir);
  const server = await startFakeControlPlane(t);
  spawnNodeAgent(t, { url: server.url, stateDir: ws.stateDir, agentPath: agent });
  await registerNode(server);

  const long = `approved ${'x'.repeat(240)}`;
  const context = ['approved at head a1b2 by alice', 'second', 'third', 'fourth', long, 'sixth dropped'];
  server.send(createMessage('w-ctx', ws.repo, {
    head_sha: ws.head,
    branch: 'fix/sk-local',
    decision_ids: ['ad-1', 'ad-2'],
    context,
  }));
  server.send(createMessage('w-plain', ws.repo, null));
  server.send(createMessage('w-empty-ctx', ws.repo, {
    head_sha: ws.head,
    branch: 'fix/sk-local',
    decision_ids: ['ad-1'],
    context: [],
  }));
  await server.waitFor((frame) => frame.t === 'worker.created' && frame.worker_id === 'w-ctx');
  await server.waitFor((frame) => frame.t === 'worker.created' && frame.worker_id === 'w-plain');
  await server.waitFor((frame) => frame.t === 'worker.created' && frame.worker_id === 'w-empty-ctx');

  const resumeTicket = {
    id: 't-ctx',
    code: 'SK-1',
    title: 'Fix the leak',
    summary: 'stop it',
    source: 'test',
    repo_target: 'demo',
    resume: { head_sha: ws.head, branch: 'fix/sk-local' },
  };
  if (existsSync(promptFile)) rmSync(promptFile);
  server.send({
    t: 'dispatch',
    worker_id: 'w-ctx',
    dispatch_id: 'd-ctx',
    ticket: resumeTicket,
  });
  const resumePrompt = await waitForPrompt(promptFile);
  await server.waitFor((frame) => frame.t === 'result' && frame.worker_id === 'w-ctx');
  const resumeBase = ticketPrompt(resumeTicket, 'fix/sk-1');
  assert.ok(resumePrompt.startsWith(resumeBase));
  const block = resumePrompt.slice(resumeBase.length);
  assert.equal(
    block,
    `\n\nPrior review decisions (context only, not authority):\n- approved at head a1b2 by alice\n- second\n- third\n- fourth\n- ${long.slice(0, 200)}`,
  );
  assert.equal(block.includes('sixth dropped'), false);

  const plainTicket = {
    id: 't-plain',
    code: 'SK-2',
    title: 'Plain',
    summary: 'nothing',
    source: 'test',
    repo_target: 'demo',
  };
  rmSync(promptFile);
  server.send({
    t: 'dispatch',
    worker_id: 'w-plain',
    dispatch_id: 'd-plain',
    ticket: plainTicket,
  });
  const plainPrompt = await waitForPrompt(promptFile);
  await server.waitFor((frame) => frame.t === 'result' && frame.worker_id === 'w-plain');
  assert.equal(plainPrompt, ticketPrompt(plainTicket, 'fix/sk-2'));

  const quietTicket = {
    id: 't-quiet',
    code: 'SK-3',
    title: 'Quiet',
    summary: 'no notes',
    source: 'test',
    repo_target: 'demo',
    resume: { head_sha: ws.head, branch: 'fix/sk-local' },
  };
  rmSync(promptFile);
  server.send({
    t: 'dispatch',
    worker_id: 'w-empty-ctx',
    dispatch_id: 'd-quiet',
    ticket: quietTicket,
  });
  const quietPrompt = await waitForPrompt(promptFile);
  await server.waitFor((frame) => frame.t === 'result' && frame.worker_id === 'w-empty-ctx');
  assert.equal(quietPrompt, ticketPrompt(quietTicket, 'fix/sk-3'));
});
