import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

import { PendingFrames } from '../outbox.mjs';
import {
  hasPendingResult,
  inspectWorkerRecovery,
  persistRecoveredResult,
  recoverInflightWorker,
  recoveryAction,
  scanWorkersForRecovery,
} from '../recovery.mjs';
import { writeStateFile } from '../state-file.mjs';
import { SteerInbox } from '../steer-inbox.mjs';

function makeTempDir(t, prefix = 'skein-recovery-') {
  const dir = mkdtempSync(join(tmpdir(), prefix));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

function git(cwd, ...args) {
  return execFileSync('git', ['-C', cwd, ...args], {
    encoding: 'utf8',
    timeout: 30_000,
  }).trim();
}

function makeGitRepo(t) {
  const dir = makeTempDir(t, 'skein-recovery-git-');
  git(dir, 'init');
  git(dir, 'config', 'user.email', 'test@example.invalid');
  git(dir, 'config', 'user.name', 'Skein Test');
  writeFileSync(join(dir, 'README.md'), 'init\n');
  git(dir, 'add', 'README.md');
  git(dir, 'commit', '-m', 'initial');
  const base = git(dir, 'rev-parse', '--short', 'HEAD');
  return { dir, base };
}

function createHarness(t, initialState = { workers: {}, steers: {} }) {
  const dir = makeTempDir(t, 'skein-recovery-state-');
  const statePath = join(dir, 'node-state.json');
  const outboxPath = join(dir, 'pending-frames.json');
  writeStateFile(statePath, initialState);

  const state = JSON.parse(readFileSync(statePath, 'utf8'));
  const steerQueues = new Map(Object.entries(state.steers || {}));
  const pendingFrames = new PendingFrames(outboxPath);
  let saveCalls = 0;
  const saveState = () => {
    saveCalls += 1;
    state.steers = Object.fromEntries(steerQueues);
    writeStateFile(statePath, state);
  };
  const steerInbox = new SteerInbox(state.workers, steerQueues, pendingFrames, saveState);
  saveCalls = 0;

  const clearInflight = (workerId, worker, expected) => {
    if (!worker || !worker.inflight) return false;
    if (expected !== undefined && worker.inflight !== expected) return false;
    delete worker.inflight;
    if (state.workers[workerId] === worker) saveState();
    return true;
  };

  return {
    dir,
    statePath,
    outboxPath,
    state,
    steerQueues,
    pendingFrames,
    steerInbox,
    saveState,
    clearInflight,
    saveCalls: () => saveCalls,
  };
}

test('recoveryAction covers all four branches and commitCount boundaries', () => {
  const inflight = { kind: 'dispatch', dispatch_id: 'd-1', ticket_id: 't-1', base: 'abc', branch: 'fix/t-1' };

  // No inflight always returns none.
  assert.equal(recoveryAction({}), 'none');
  assert.equal(recoveryAction({ inflight: null, resultPending: true, commitCount: 3 }), 'none');
  assert.equal(recoveryAction({ inflight: undefined, resultPending: false, commitCount: 1 }), 'none');
  assert.equal(recoveryAction({ inflight: false, resultPending: false, commitCount: 2 }), 'none');

  // Pending result takes precedence over commitCount.
  assert.equal(recoveryAction({ inflight, resultPending: true, commitCount: 0 }), 'pending');
  assert.equal(recoveryAction({ inflight, resultPending: true, commitCount: 5 }), 'pending');
  assert.equal(recoveryAction({ inflight, resultPending: true, commitCount: NaN }), 'pending');

  // Non-positive or unparseable commitCount returns redo.
  for (const bad of [
    0,
    -1,
    -42,
    NaN,
    Infinity,
    -Infinity,
    1.5,
    '0',
    '-1',
    ' -7 ',
    '',
    '   ',
    'abc',
    'NaN',
    '1.5',
    '2abc',
    '0x2',
    null,
    undefined,
    true,
    false,
    {},
  ]) {
    assert.equal(
      recoveryAction({ inflight, resultPending: false, commitCount: bad }),
      'redo',
      `expected redo for commitCount=${String(bad)}`,
    );
  }

  // Positive integers (number or string) return collect.
  for (const good of [1, 2, 100, '1', '2', ' 3\n', '+4', '05']) {
    assert.equal(
      recoveryAction({ inflight, resultPending: false, commitCount: good }),
      'collect',
      `expected collect for commitCount=${String(good)}`,
    );
  }
});

test('hasPendingResult matches dispatch prefix and steer worker/trigger pairs', (t) => {
  const dir = makeTempDir(t);
  const outbox = new PendingFrames(join(dir, 'pending.json'));

  const dispatchInflight = { kind: 'dispatch', dispatch_id: 'd-1' };
  const steerInflight = { kind: 'steer', trigger_ids: ['tr-1', 'tr-2'] };

  assert.equal(hasPendingResult('w1', dispatchInflight, outbox), false);
  assert.equal(hasPendingResult('w1', steerInflight, outbox), false);

  outbox.add('result:d-1', { t: 'result', dispatch_id: 'd-1', worker_id: 'w1' });
  assert.equal(hasPendingResult('w1', dispatchInflight, outbox), true);
  assert.equal(hasPendingResult('w1', { kind: 'dispatch', dispatch_id: 'd-2' }, outbox), false);

  outbox.add('steer:w1:tr-2', { t: 'steer_applied', worker_id: 'w1', trigger_id: 'tr-2', result: { ok: true } });
  // A partial batch is not durable yet: the remaining trigger's result would be lost.
  assert.equal(hasPendingResult('w1', steerInflight, outbox), false);
  assert.equal(hasPendingResult('w2', steerInflight, outbox), false);
  outbox.add('steer:w1:tr-1', { t: 'steer_applied', worker_id: 'w1', trigger_id: 'tr-1', result: { ok: true } });
  assert.equal(hasPendingResult('w1', steerInflight, outbox), true);
});

test('worker without inflight is left untouched and does not rewrite state', (t) => {
  const h = createHarness(t, {
    workers: {
      w1: { worktree: '/tmp/wt-w1', branch: 'fix/t-1', head_sha: 'abc' },
    },
    steers: {},
  });
  let countCalls = 0;
  const recovering = new Set();

  const jobs = scanWorkersForRecovery({
    workers: h.state.workers,
    pendingFrames: h.pendingFrames,
    countCommits: () => {
      countCalls += 1;
      return '1';
    },
    clearInflight: h.clearInflight,
    markRecovering: (id) => recovering.add(id),
  });

  assert.deepEqual(jobs, []);
  assert.equal(recovering.size, 0);
  assert.equal(countCalls, 0);
  assert.equal(h.saveCalls(), 0);
  assert.deepEqual(h.state.workers.w1, { worktree: '/tmp/wt-w1', branch: 'fix/t-1', head_sha: 'abc' });
});

test('result already in outbox clears only inflight without invoking git or collecting', (t) => {
  const h = createHarness(t, {
    workers: {
      w1: {
        worktree: '/tmp/wt-w1',
        dispatch_id: 'd-1',
        inflight: { kind: 'dispatch', dispatch_id: 'd-1', ticket_id: 't-1', base: 'abc', branch: 'fix/t-1' },
      },
      w2: {
        worktree: '/tmp/wt-w2',
        inflight: { kind: 'steer', ticket_id: 't-2', base: 'def', branch: 'fix/t-2', trigger_ids: ['tr-9'] },
      },
    },
    steers: {},
  });
  h.pendingFrames.add('result:d-1', { t: 'result', dispatch_id: 'd-1', worker_id: 'w1', result: { ok: true } });
  h.pendingFrames.add('steer:w2:tr-9', {
    t: 'steer_applied',
    worker_id: 'w2',
    trigger_id: 'tr-9',
    result: { ok: true },
  });

  let countCalls = 0;
  const recovering = new Set();
  const jobs = scanWorkersForRecovery({
    workers: h.state.workers,
    pendingFrames: h.pendingFrames,
    countCommits: () => {
      countCalls += 1;
      return '2';
    },
    clearInflight: h.clearInflight,
    markRecovering: (id) => recovering.add(id),
  });

  assert.deepEqual(jobs, []);
  assert.equal(recovering.size, 0);
  assert.equal(countCalls, 0);
  assert.equal(h.state.workers.w1.inflight, undefined);
  assert.equal(h.state.workers.w2.inflight, undefined);
  assert.equal(h.pendingFrames.all().length, 2);

  const persisted = JSON.parse(readFileSync(h.statePath, 'utf8'));
  assert.equal(persisted.workers.w1.inflight, undefined);
  assert.equal(persisted.workers.w2.inflight, undefined);
});

test('zero commits clears inflight so the control plane can replay', (t) => {
  const { dir: repo, base } = makeGitRepo(t);
  const h = createHarness(t, {
    workers: {
      w1: {
        worktree: repo,
        dispatch_id: 'd-1',
        inflight: { kind: 'dispatch', dispatch_id: 'd-1', ticket_id: 't-1', base, branch: 'fix/t-1' },
      },
    },
    steers: {},
  });

  const recovering = new Set();
  const jobs = scanWorkersForRecovery({
    workers: h.state.workers,
    pendingFrames: h.pendingFrames,
    countCommits: (worktree, rev) => git(worktree, 'rev-list', '--count', `${rev}..HEAD`),
    clearInflight: h.clearInflight,
    markRecovering: (id) => recovering.add(id),
  });

  assert.deepEqual(jobs, []);
  assert.equal(recovering.size, 0);
  assert.equal(h.state.workers.w1.inflight, undefined);
  assert.equal(h.pendingFrames.all().length, 0);

  const persisted = JSON.parse(readFileSync(h.statePath, 'utf8'));
  assert.equal(persisted.workers.w1.inflight, undefined);
});

test('unreadable git clears inflight, logs error, and writes no result', (t) => {
  const h = createHarness(t, {
    workers: {
      w1: {
        worktree: '/nonexistent/worktree',
        dispatch_id: 'd-1',
        inflight: { kind: 'dispatch', dispatch_id: 'd-1', ticket_id: 't-1', base: 'deadbeef', branch: 'fix/t-1' },
      },
    },
    steers: {},
  });
  const logs = [];
  const recovering = new Set();

  const jobs = scanWorkersForRecovery({
    workers: h.state.workers,
    pendingFrames: h.pendingFrames,
    countCommits: () => {
      throw new Error('fatal: not a git repository');
    },
    clearInflight: h.clearInflight,
    markRecovering: (id) => recovering.add(id),
    log: (line) => logs.push(line),
  });

  assert.deepEqual(jobs, []);
  assert.equal(recovering.size, 0);
  assert.equal(h.state.workers.w1.inflight, undefined);
  assert.equal(h.pendingFrames.all().length, 0);
  assert.ok(logs.some((line) => line.includes('recovery git check failed')));
});

test('dispatch with commits persists recovered:true to outbox before clearing inflight and flushing', async (t) => {
  const { dir: repo, base } = makeGitRepo(t);
  git(repo, 'checkout', '-b', 'fix/t-1');
  writeFileSync(join(repo, 'fix.txt'), 'done\n');
  git(repo, 'add', 'fix.txt');
  git(repo, 'commit', '-m', 't-1 fix');
  const headSha = git(repo, 'rev-parse', 'HEAD');

  const h = createHarness(t, {
    workers: {
      w1: {
        worktree: repo,
        repo_target: 'demo',
        dispatch_id: 'd-1',
        inflight: { kind: 'dispatch', dispatch_id: 'd-1', ticket_id: 't-1', base, branch: 'fix/t-1' },
      },
    },
    steers: {},
  });

  const recovering = new Set();
  const jobs = scanWorkersForRecovery({
    workers: h.state.workers,
    pendingFrames: h.pendingFrames,
    countCommits: (worktree, rev) => git(worktree, 'rev-list', '--count', `${rev}..HEAD`),
    clearInflight: h.clearInflight,
    markRecovering: (id) => recovering.add(id),
  });

  assert.equal(jobs.length, 1);
  assert.equal(recovering.has('w1'), true);
  assert.ok(h.state.workers.w1.inflight);

  const order = [];
  const originalAdd = h.pendingFrames.add.bind(h.pendingFrames);
  h.pendingFrames.add = (id, frame) => {
    order.push('outbox.add');
    return originalAdd(id, frame);
  };
  const trackedClear = (workerId, worker, expected) => {
    order.push('clearInflight');
    // Outbox must already contain the recovered frame before inflight is cleared.
    assert.equal(h.pendingFrames.hasPrefix('result:d-1'), true);
    return h.clearInflight(workerId, worker, expected);
  };
  let flushCount = 0;
  const flushPending = () => {
    order.push('flushPending');
    flushCount += 1;
  };

  let collectArgs = null;
  const outcome = await recoverInflightWorker({
    workerId: 'w1',
    worker: h.state.workers.w1,
    inflight: jobs[0].inflight,
    collectResult: async (worker, ticket, rev, branch, workerId) => {
      collectArgs = { worker, ticket, rev, branch, workerId };
      return {
        ok: true,
        repo_target: worker.repo_target,
        branch,
        base_commit: rev,
        commits: `${headSha.slice(0, 7)} t-1 fix`,
        diffstat: 'fix.txt | 1 +',
        pushed: false,
        push_error: '',
        session_id: '',
        head_sha: headSha,
        verification: null,
      };
    },
    pendingFrames: h.pendingFrames,
    flushPending,
    steerInbox: h.steerInbox,
    clearInflight: trackedClear,
  });

  assert.equal(outcome.status, 'recovered');
  assert.deepEqual(collectArgs.ticket, { id: 't-1' });
  assert.equal(collectArgs.rev, base);
  assert.equal(collectArgs.branch, 'fix/t-1');
  assert.equal(collectArgs.workerId, 'w1');
  assert.deepEqual(order, ['outbox.add', 'clearInflight', 'flushPending']);
  assert.equal(flushCount, 1);
  assert.equal(h.state.workers.w1.inflight, undefined);

  const reopenedOutbox = new PendingFrames(h.outboxPath);
  assert.equal(reopenedOutbox.all().length, 1);
  const frame = reopenedOutbox.all()[0];
  assert.equal(frame.t, 'result');
  assert.equal(frame.dispatch_id, 'd-1');
  assert.equal(frame.ticket_id, 't-1');
  assert.equal(frame.worker_id, 'w1');
  assert.equal(frame.result.ok, true);
  assert.equal(frame.result.recovered, true);
  assert.equal(frame.result.head_sha, headSha);

  const persistedState = JSON.parse(readFileSync(h.statePath, 'utf8'));
  assert.equal(persistedState.workers.w1.inflight, undefined);
});

test('steer recovery persists recovered:true via steerInbox.complete, retires batch, and keeps later steers', async (t) => {
  const { dir: repo, base } = makeGitRepo(t);
  git(repo, 'checkout', '-b', 'fix/t-2');
  writeFileSync(join(repo, 'steer.txt'), 'updated\n');
  git(repo, 'add', 'steer.txt');
  git(repo, 'commit', '-m', 't-2 steer');
  const headSha = git(repo, 'rev-parse', 'HEAD');

  const h = createHarness(t, {
    workers: {
      w1: {
        worktree: repo,
        repo_target: 'demo',
        ticket_id: 't-2',
        branch: 'fix/t-2',
        inflight: {
          kind: 'steer',
          ticket_id: 't-2',
          base,
          branch: 'fix/t-2',
          trigger_ids: ['tr-1', 'tr-2'],
        },
      },
    },
    steers: {
      w1: [
        { trigger_id: 'tr-1', text: 'first' },
        { trigger_id: 'tr-2', text: 'second' },
        { trigger_id: 'tr-3', text: 'queued later' },
      ],
    },
  });

  const sent = [];
  const order = [];
  const originalComplete = h.steerInbox.complete.bind(h.steerInbox);
  h.steerInbox.complete = (workerId, batch, result, send) => {
    order.push('steerInbox.complete');
    return originalComplete(workerId, batch, result, send);
  };
  const trackedClear = (workerId, worker, expected) => {
    order.push('clearInflight');
    assert.ok(h.pendingFrames.findSteer('w1', 'tr-1'));
    assert.ok(h.pendingFrames.findSteer('w1', 'tr-2'));
    return h.clearInflight(workerId, worker, expected);
  };

  const plan = inspectWorkerRecovery({
    workerId: 'w1',
    worker: h.state.workers.w1,
    pendingFrames: h.pendingFrames,
    countCommits: (worktree, rev) => git(worktree, 'rev-list', '--count', `${rev}..HEAD`),
  });
  assert.equal(plan.action, 'collect');

  const outcome = await recoverInflightWorker({
    workerId: 'w1',
    worker: h.state.workers.w1,
    inflight: plan.inflight,
    collectResult: async () => ({
      ok: true,
      repo_target: 'demo',
      branch: 'fix/t-2',
      base_commit: base,
      commits: `${headSha.slice(0, 7)} t-2 steer`,
      diffstat: 'steer.txt | 1 +',
      pushed: false,
      push_error: '',
      session_id: '',
      head_sha: headSha,
      verification: null,
    }),
    pendingFrames: h.pendingFrames,
    steerInbox: h.steerInbox,
    send: (frame) => sent.push(frame),
    clearInflight: trackedClear,
  });

  assert.equal(outcome.status, 'recovered');
  assert.deepEqual(order, ['steerInbox.complete', 'clearInflight']);
  assert.equal(h.state.workers.w1.inflight, undefined);
  assert.deepEqual(h.steerQueues.get('w1'), [{ trigger_id: 'tr-3', text: 'queued later' }]);
  assert.deepEqual(h.state.workers.w1.applied_steers, ['tr-1', 'tr-2']);
  assert.equal(sent.length, 2);
  assert.equal(sent[0].t, 'steer_applied');
  assert.equal(sent[0].trigger_id, 'tr-1');
  assert.equal(sent[0].result.recovered, true);
  assert.equal(sent[1].trigger_id, 'tr-2');
  assert.equal(sent[1].result.recovered, true);

  const reopenedOutbox = new PendingFrames(h.outboxPath);
  assert.equal(reopenedOutbox.all().length, 2);
  assert.equal(reopenedOutbox.findSteer('w1', 'tr-1').frame.result.recovered, true);
  assert.equal(reopenedOutbox.findSteer('w1', 'tr-2').frame.result.recovered, true);
});

test('collectResult throwing produces no outbox result and clears inflight', async (t) => {
  const h = createHarness(t, {
    workers: {
      w1: {
        worktree: '/tmp/wt-w1',
        dispatch_id: 'd-1',
        inflight: { kind: 'dispatch', dispatch_id: 'd-1', ticket_id: 't-1', base: 'abc', branch: 'fix/t-1' },
      },
    },
    steers: {},
  });

  const logs = [];
  let flushed = 0;
  const outcome = await recoverInflightWorker({
    workerId: 'w1',
    worker: h.state.workers.w1,
    inflight: h.state.workers.w1.inflight,
    collectResult: async () => {
      throw new Error('git push exploded');
    },
    pendingFrames: h.pendingFrames,
    flushPending: () => {
      flushed += 1;
    },
    steerInbox: h.steerInbox,
    clearInflight: h.clearInflight,
    log: (line) => logs.push(line),
  });

  assert.equal(outcome.status, 'failed');
  assert.equal(flushed, 0);
  assert.equal(h.pendingFrames.all().length, 0);
  assert.equal(h.state.workers.w1.inflight, undefined);
  assert.ok(logs.some((line) => line.includes('git push exploded')));

  const persisted = JSON.parse(readFileSync(h.statePath, 'utf8'));
  assert.equal(persisted.workers.w1.inflight, undefined);
});

test('aborted recovery produces no result; clears inflight normally and preserves it on shutdown', async (t) => {
  const h = createHarness(t, {
    workers: {
      w1: {
        worktree: '/tmp/wt-w1',
        dispatch_id: 'd-1',
        inflight: { kind: 'dispatch', dispatch_id: 'd-1', ticket_id: 't-1', base: 'abc', branch: 'fix/t-1' },
      },
      w2: {
        worktree: '/tmp/wt-w2',
        dispatch_id: 'd-2',
        inflight: { kind: 'dispatch', dispatch_id: 'd-2', ticket_id: 't-2', base: 'def', branch: 'fix/t-2' },
      },
    },
    steers: {},
  });

  const abortedOutcome = await recoverInflightWorker({
    workerId: 'w1',
    worker: h.state.workers.w1,
    inflight: h.state.workers.w1.inflight,
    collectResult: async () => ({ aborted: true }),
    pendingFrames: h.pendingFrames,
    steerInbox: h.steerInbox,
    clearInflight: h.clearInflight,
    isShuttingDown: () => false,
  });
  assert.equal(abortedOutcome.status, 'aborted');
  assert.equal(h.state.workers.w1.inflight, undefined);
  assert.equal(h.pendingFrames.all().length, 0);

  const shutdownOutcome = await recoverInflightWorker({
    workerId: 'w2',
    worker: h.state.workers.w2,
    inflight: h.state.workers.w2.inflight,
    collectResult: async () => ({ aborted: true }),
    pendingFrames: h.pendingFrames,
    steerInbox: h.steerInbox,
    clearInflight: h.clearInflight,
    isShuttingDown: () => true,
  });
  assert.equal(shutdownOutcome.status, 'aborted');
  assert.ok(h.state.workers.w2.inflight, 'inflight must survive SIGTERM shutdown for next restart');
  assert.equal(h.pendingFrames.all().length, 0);
});

test('persistRecoveredResult does not mutate input object and sets recovered:true', (t) => {
  const h = createHarness(t, {
    workers: {
      w1: {
        worktree: '/tmp/wt-w1',
        inflight: { kind: 'dispatch', dispatch_id: 'd-9', ticket_id: 't-9', base: 'abc', branch: 'fix/t-9' },
      },
    },
    steers: {},
  });
  const collected = { ok: true, head_sha: '123456', branch: 'fix/t-9' };
  let flushed = 0;

  const saved = persistRecoveredResult({
    workerId: 'w1',
    worker: h.state.workers.w1,
    inflight: h.state.workers.w1.inflight,
    collected,
    pendingFrames: h.pendingFrames,
    flushPending: () => {
      flushed += 1;
    },
    clearInflight: h.clearInflight,
  });

  assert.equal(collected.recovered, undefined);
  assert.equal(saved.recovered, true);
  assert.equal(flushed, 1);
  assert.equal(h.state.workers.w1.dispatch_id, 'd-9');
  assert.equal(h.state.workers.w1.inflight, undefined);
  assert.equal(h.pendingFrames.all()[0].result.recovered, true);
});

test('a fully applied steer is pending even after every outbox frame was acknowledged', (t) => {
  const h = createHarness(t, {
    workers: {
      w1: {
        worktree: '/tmp/wt-w1',
        applied_steers: ['tr-1', 'tr-2'],
        inflight: {
          kind: 'steer',
          ticket_id: 't-1',
          base: 'abc',
          branch: 'fix/t-1',
          trigger_ids: ['tr-1', 'tr-2'],
        },
      },
    },
    steers: {},
  });
  let countCalls = 0;
  const recovering = new Set();
  const jobs = scanWorkersForRecovery({
    workers: h.state.workers,
    pendingFrames: h.pendingFrames,
    countCommits: () => {
      countCalls += 1;
      return '3';
    },
    clearInflight: h.clearInflight,
    markRecovering: (id) => recovering.add(id),
  });

  assert.deepEqual(jobs, []);
  assert.equal(recovering.size, 0);
  assert.equal(countCalls, 0);
  assert.equal(h.state.workers.w1.inflight, undefined);
});
