import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';

import { runVerification } from '../verify.mjs';

// Use a real sleeping child, including its shell, for timeout and cancellation.
const HOLD = nodeCommand('setTimeout(() => {}, 30000)');
const shell = 'sh';

function quoteSh(value) {
  return `'${String(value).replace(/'/g, `'\\''`)}'`;
}

function nodeCommand(source) {
  const executable = process.execPath.replace(/\\/g, '/');
  return `${quoteSh(executable)} -e ${quoteSh(source)}`;
}

function childEnv() {
  return { PATH: process.env.PATH, SystemRoot: process.env.SystemRoot, MSYS2_ARG_CONV_EXCL: '*' };
}

function delay(ms) {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

function isAlive(pid) {
  if (!pid) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return error.code === 'EPERM';
  }
}

async function waitDead(pid) {
  const deadline = Date.now() + 2000;
  while (Date.now() < deadline) {
    if (!isAlive(pid)) return;
    await delay(20);
  }
  assert.equal(isAlive(pid), false, `child ${pid} was still running`);
}

function assertSeconds(stamp) {
  assert.equal(typeof stamp, 'number');
  assert.ok(stamp > 1_000_000_000);
  assert.ok(stamp < 10_000_000_000);
}

function trackedRun(options) {
  let pid = 0;
  const pending = runVerification({
    shell,
    env: childEnv(),
    timeoutMs: 5000,
    ...options,
    onChild(child) {
      pid = child.pid;
      options.onChild?.(child);
    },
  });
  return {
    pid: () => pid,
    pending,
    abort: () => pending.abort(),
  };
}

test('verification is off when no command is configured', async () => {
  let calls = 0;
  assert.equal(await runVerification(), null);
  assert.equal(await runVerification({ command: '' }), null);
  assert.equal(
    await runVerification({
      command: undefined,
      onChild() {
        calls += 1;
      },
    }),
    null,
  );
  assert.equal(calls, 0);
});

test('exit 0 passes and records the head', async () => {
  const command = nodeCommand('process.stdout.write("ok"); process.exit(0)');
  let settled = 0;
  const run = trackedRun({
    command,
    readHead: () => 'abc123',
    onSettled() {
      settled += 1;
    },
  });
  assert.equal(typeof run.pending.abort, 'function');
  const result = await run.pending;
  assert.equal(result.state, 'passed');
  assert.equal(result.exit_code, 0);
  assert.equal(result.command, command);
  assert.equal(result.log_tail, 'ok');
  assert.equal(result.head_sha, 'abc123');
  assertSeconds(result.started_at);
  assertSeconds(result.finished_at);
  assert.ok(result.finished_at >= result.started_at);
  assert.equal(settled, 1);
  run.abort();
  await waitDead(run.pid());
});

test('a non-zero exit fails and a throwing readHead yields an empty sha', async () => {
  const command = nodeCommand('process.stderr.write("bad"); process.exit(4)');
  const result = await runVerification({
    command,
    shell,
    env: childEnv(),
    timeoutMs: 5000,
    readHead() {
      throw new Error('missing head');
    },
  });
  assert.equal(result.state, 'failed');
  assert.equal(result.exit_code, 4);
  assert.equal(result.command, command);
  assert.equal(result.log_tail, 'bad');
  assert.equal(result.head_sha, '');
});

test('the event loop heartbeat advances while the child sleeps', async () => {
  let beats = 0;
  let settled = false;
  const heartbeat = setInterval(() => {
    beats += 1;
  }, 25);
  const run = trackedRun({
    command: nodeCommand('setTimeout(() => process.exit(0), 700)'),
    timeoutMs: 5000,
  });
  run.pending.then(() => {
    settled = true;
  });
  try {
    await delay(250);
    assert.equal(settled, false);
    assert.ok(beats >= 3, `heartbeats while the child was still running: ${beats}`);
    const result = await run.pending;
    assert.equal(settled, true);
    assert.equal(result.state, 'passed');
    assert.equal(result.exit_code, 0);
    await waitDead(run.pid());
  } finally {
    clearInterval(heartbeat);
    run.abort();
  }
});

test('the log tail is decoded utf-8 stdout then stderr, capped at tailChars', async () => {
  const bounded = await runVerification({
    command: nodeCommand(
      'process.stdout.write("S".repeat(80)); process.stderr.write("E".repeat(10));',
    ),
    shell,
    env: childEnv(),
    timeoutMs: 5000,
    tailChars: 12,
  });
  assert.equal(bounded.state, 'passed');
  assert.equal(bounded.log_tail, `${'S'.repeat(2)}${'E'.repeat(10)}`);
  assert.equal(bounded.log_tail.length, 12);

  const ordered = await runVerification({
    command: nodeCommand('process.stdout.write("OUT"); process.stderr.write("ERR");'),
    shell,
    env: childEnv(),
    timeoutMs: 5000,
    tailChars: 50,
  });
  assert.equal(ordered.log_tail, 'OUTERR');

  const utf8 = await runVerification({
    command: nodeCommand('process.stdout.write("\\u4f60".repeat(6))'),
    shell,
    env: childEnv(),
    timeoutMs: 5000,
    tailChars: 2,
  });
  assert.equal(utf8.state, 'passed');
  assert.equal(utf8.log_tail, '\u4f60\u4f60');
});

test('timeout is an error with no later success and no lingering child', async () => {
  const seen = [];
  const run = trackedRun({
    command: HOLD,
    timeoutMs: 250,
    tailChars: 100,
  });
  run.pending.then(
    (value) => {
      seen.push(value);
    },
    (error) => {
      seen.push({ rejected: String(error) });
    },
  );
  try {
    const result = await run.pending;
    await delay(200);
    assert.equal(seen.length, 1);
    assert.equal(result, seen[0]);
    assert.equal(result.state, 'error');
    assert.equal(result.exit_code, null);
    assert.equal(result.command, HOLD);
    assert.equal(result.log_tail, '');
    assert.equal(result.head_sha, '');
    assert.equal(result.aborted, undefined);
    assertSeconds(result.started_at);
    assertSeconds(result.finished_at);
    await waitDead(run.pid());
    assert.equal(isAlive(run.pid()), false);
  } finally {
    run.abort();
  }
});

test('cancel resolves aborted once and does not leave the child running', async () => {
  const seen = [];
  const run = trackedRun({
    command: HOLD,
    timeoutMs: 15_000,
  });
  run.pending.then(
    (value) => {
      seen.push(value);
    },
    (error) => {
      seen.push({ rejected: String(error) });
    },
  );
  await delay(40);
  run.abort();
  run.abort();
  const result = await run.pending;
  await delay(150);
  assert.deepEqual(result, { aborted: true });
  assert.equal(seen.length, 1);
  assert.deepEqual(seen[0], { aborted: true });
  await waitDead(run.pid());
});

test('output past maxBuffer is an error with a null exit code and a bounded tail', async () => {
  const command = `printf %s ${quoteSh('Z'.repeat(500))}`;
  const run = trackedRun({
    command,
    maxBuffer: 64,
    tailChars: 16,
  });
  try {
    const result = await run.pending;
    assert.equal(result.state, 'error');
    assert.equal(result.exit_code, null);
    assert.equal(result.command, command);
    assert.ok(result.log_tail.length <= 16);
    await waitDead(run.pid());
  } finally {
    run.abort();
  }
});

test('a shell that cannot be spawned is an error', async () => {
  const missing = path.join(path.sep, 'skein-verify-missing-shell');
  assert.equal(existsSync(missing), false);
  const result = await runVerification({
    command: 'exit 0',
    shell: missing,
    env: childEnv(),
    timeoutMs: 5000,
    readHead: () => 'head',
  });
  assert.equal(result.state, 'error');
  assert.equal(result.exit_code, null);
  assert.equal(result.command, 'exit 0');
  assert.equal(result.log_tail, '');
  assert.equal(result.head_sha, 'head');
});
