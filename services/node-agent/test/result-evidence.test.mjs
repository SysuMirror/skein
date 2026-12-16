import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { chmodSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

import { runGit } from '../git-run.mjs';
import { collectGitEvidence } from '../result-evidence.mjs';

function git(cwd, ...args) {
  return execFileSync('git', ['-C', cwd, ...args], { encoding: 'utf8' }).trim();
}

function makeRepo(t, suffix) {
  const dir = mkdtempSync(join(tmpdir(), `skein-evidence-${suffix}-`));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const origin = join(dir, 'origin.git');
  const repo = join(dir, 'repo');
  mkdirSync(origin);
  mkdirSync(repo);
  git(origin, 'init', '--bare');
  git(repo, 'init');
  git(repo, 'config', 'user.email', 'test@example.invalid');
  git(repo, 'config', 'user.name', 'Skein Test');
  git(repo, 'remote', 'add', 'origin', origin);
  writeFileSync(join(repo, 'README.md'), 'init\n');
  git(repo, 'add', 'README.md');
  git(repo, 'commit', '-m', 'initial');
  git(repo, 'branch', '-M', 'main');
  git(repo, 'push', '-u', 'origin', 'main');
  return { dir, origin, repo };
}

test('collectGitEvidence reads commits, diffstat and the head sha', async (t) => {
  const { repo } = makeRepo(t, 'read');
  const base = git(repo, 'rev-parse', '--short', 'HEAD');
  git(repo, 'checkout', '-b', 'fix/sk-0001');
  writeFileSync(join(repo, 'fix.txt'), 'fixed\n');
  git(repo, 'add', 'fix.txt');
  git(repo, 'commit', '-m', 'SK-0001 fix the thing');

  const evidence = await collectGitEvidence({ worktree: repo, base, run: runGit });
  assert.match(evidence.commits, /SK-0001 fix the thing/);
  assert.match(evidence.diffstat, /fix\.txt/);
  assert.equal(evidence.headSha, git(repo, 'rev-parse', 'HEAD'));
  assert.deepEqual(evidence.files, ['fix.txt']);
});

test('a failed read stops collection and keeps earlier values, like the sync version', async () => {
  const seen = [];
  const run = async (worktree, args, opts) => {
    seen.push({ worktree, args, opts });
    if (args[0] === 'diff') throw new Error('huge repo read failed');
    return 'value';
  };
  const evidence = await collectGitEvidence({
    worktree: '/repo',
    base: 'abc1234',
    run,
    timeoutMs: 1234,
  });
  // The log read succeeded before the diff read failed, so its value survives;
  // the reads after the failure never happen.
  assert.deepEqual(evidence, { commits: 'value', diffstat: '', headSha: '', files: [] });
  assert.deepEqual(seen.map((call) => call.args[0]), ['log', 'diff']);
  assert.deepEqual(seen[0].opts, { timeout: 1234 });
  assert.equal(seen[0].worktree, '/repo');
});

test('the runner is injectable, so a slow read does not block the event loop', async () => {
  let ticks = 0;
  const timer = setInterval(() => {
    ticks += 1;
  }, 20);
  const run = async () =>
    await new Promise((resolve) => setTimeout(() => resolve('line'), 250));
  try {
    const evidence = await collectGitEvidence({ worktree: '/repo', base: 'abc', run });
    assert.equal(evidence.commits, 'line');
    assert.equal(evidence.diffstat, 'line');
    assert.equal(evidence.headSha, 'line');
  } finally {
    clearInterval(timer);
  }
  assert.ok(ticks >= 8, `expected the loop to stay live, ticks=${ticks}`);
});

test('pushing an exact refspec pins the remote tip to the reported head', async (t) => {
  const { origin, repo } = makeRepo(t, 'push');
  git(repo, 'checkout', '-b', 'fix/sk-0002');
  writeFileSync(join(repo, 'one.txt'), 'one\n');
  git(repo, 'add', 'one.txt');
  git(repo, 'commit', '-m', 'SK-0002 first');

  // The evidence is collected here; the agent keeps working afterwards.
  const head = git(repo, 'rev-parse', 'HEAD');
  writeFileSync(join(repo, 'two.txt'), 'two\n');
  git(repo, 'add', 'two.txt');
  git(repo, 'commit', '-m', 'SK-0002 local-only extra');

  await runGit(repo, ['push', 'origin', `${head}:refs/heads/fix/sk-0002`], {
    timeout: 15_000,
  });

  // The remote branch carries the exact reported head, not the moved local tip.
  assert.equal(git(origin, 'rev-parse', 'refs/heads/fix/sk-0002'), head);
  assert.notEqual(git(origin, 'rev-parse', 'refs/heads/fix/sk-0002'), git(repo, 'rev-parse', 'HEAD'));
});

test('a slow push through a pre-receive hook keeps heartbeats alive', async (t) => {
  const { dir, origin, repo } = makeRepo(t, 'slowpush');
  git(repo, 'checkout', '-b', 'fix/sk-0003');
  writeFileSync(join(repo, 'slow.txt'), 'slow\n');
  git(repo, 'add', 'slow.txt');
  git(repo, 'commit', '-m', 'SK-0003 slow push');
  const head = git(repo, 'rev-parse', 'HEAD');
  const hook = join(origin, 'hooks', 'pre-receive');
  writeFileSync(hook, '#!/bin/sh\nsleep 1\nexit 0\n');
  chmodSync(hook, 0o755);

  let ticks = 0;
  const timer = setInterval(() => {
    ticks += 1;
  }, 25);
  try {
    await runGit(repo, ['push', 'origin', `${head}:refs/heads/fix/sk-0003`], {
      timeout: 15_000,
    });
  } finally {
    clearInterval(timer);
  }
  assert.ok(ticks >= 10, `expected heartbeats during the push, ticks=${ticks}`);
  assert.equal(git(origin, 'rev-parse', 'refs/heads/fix/sk-0003'), head);
  void dir;
});
