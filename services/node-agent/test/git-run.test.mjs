import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { chmodSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

import { runGit } from '../git-run.mjs';

function git(cwd, ...args) {
  return execFileSync('git', ['-C', cwd, ...args], { encoding: 'utf8' }).trim();
}

test('a slow git push does not block the node event loop', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'skein-git-async-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const origin = join(dir, 'origin.git');
  const repo = join(dir, 'repo');
  mkdirSync(origin);
  mkdirSync(repo);
  git(origin, 'init', '--bare');
  git(repo, 'init');
  git(repo, 'config', 'user.email', 'test@example.invalid');
  git(repo, 'config', 'user.name', 'Skein Test');
  writeFileSync(join(repo, 'README.md'), 'init\n');
  git(repo, 'add', 'README.md');
  git(repo, 'commit', '-m', 'initial');
  git(repo, 'branch', '-M', 'main');
  git(repo, 'remote', 'add', 'origin', origin);
  git(repo, 'push', '-u', 'origin', 'main');

  const hook = join(origin, 'hooks', 'pre-receive');
  writeFileSync(hook, '#!/bin/sh\nsleep 1\nexit 0\n');
  chmodSync(hook, 0o755);

  git(repo, 'checkout', '-b', 'slow');
  writeFileSync(join(repo, 'slow.txt'), 'slow\n');
  git(repo, 'add', 'slow.txt');
  git(repo, 'commit', '-m', 'slow push');

  let ticks = 0;
  const timer = setInterval(() => {
    ticks += 1;
  }, 25);
  const started = Date.now();
  try {
    await runGit(repo, ['push', '-u', 'origin', 'slow'], { timeout: 15_000 });
  } finally {
    clearInterval(timer);
  }
  const elapsed = Date.now() - started;

  assert.ok(elapsed >= 800, `expected the slow hook to run, elapsed=${elapsed}ms`);
  assert.ok(ticks >= 10, `expected heartbeats during the push, ticks=${ticks}`);
});

test('runGit rejects with the git error detail', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'skein-git-error-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  git(dir, 'init');
  await assert.rejects(runGit(dir, ['rev-parse', '--verify', 'does-not-exist']), /fatal|unknown/);
});
