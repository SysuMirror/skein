import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

import { probeBaseline } from '../baseline.mjs';
import { runGit } from '../git-run.mjs';
import { runVerification } from '../verify.mjs';

function quoteSh(value) {
  return `'${String(value).replace(/'/g, `'\\''`)}'`;
}

function nodeCommand(source) {
  const executable = process.execPath.replace(/\\/g, '/');
  return `${quoteSh(executable)} -e ${quoteSh(source)}`;
}

function git(cwd, ...args) {
  return execFileSync('git', ['-C', cwd, ...args], { encoding: 'utf8' }).trim();
}

function makeRepo(t) {
  const dir = mkdtempSync(join(tmpdir(), 'skein-baseline-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const repo = join(dir, 'repo');
  mkdirSync(repo);
  git(repo, 'init');
  git(repo, 'config', 'user.email', 'test@example.invalid');
  git(repo, 'config', 'user.name', 'Skein Test');
  writeFileSync(join(repo, 'app.txt'), 'v1\n');
  git(repo, 'add', 'app.txt');
  git(repo, 'commit', '-m', 'initial');
  return { dir, repo };
}

test('probeBaseline runs both commands at the base commit and cleans up', async (t) => {
  const { dir, repo } = makeRepo(t);
  const base = git(repo, 'rev-parse', 'HEAD');
  const payload = await probeBaseline({
    repo,
    repoTarget: 'app',
    verifyCommand: nodeCommand('process.exit(0)'),
    baselineCommand: nodeCommand('process.exit(3)'),
    env: { PATH: process.env.PATH, SYSTEMROOT: process.env.SystemRoot },
    verifyTimeoutMs: 20_000,
    baselineTimeoutMs: 20_000,
    runGit: (args) => runGit(repo, args, { timeout: 60_000 }),
    runVerify: runVerification,
  });
  assert.equal(payload.t, 'baseline');
  assert.equal(payload.repo_target, 'app');
  assert.equal(payload.base_commit, base);
  assert.equal(payload.verify.state, 'passed');
  assert.equal(payload.verify.exit_code, 0);
  assert.equal(payload.full.state, 'failed');
  assert.equal(payload.full.exit_code, 3);
  assert.ok(payload.full.duration_ms > 0);
  assert.equal(existsSync(join(dir, 'wt-baseline-app')), false);
  assert.equal(existsSync(join(dir, 'home-baseline-app')), false);
});

test('a hanging baseline command is reported as a timeout, not a failure', async (t) => {
  const { repo } = makeRepo(t);
  const payload = await probeBaseline({
    repo,
    repoTarget: 'app',
    verifyCommand: '',
    baselineCommand: nodeCommand('setTimeout(() => {}, 10_000)'),
    env: { PATH: process.env.PATH, SYSTEMROOT: process.env.SystemRoot },
    verifyTimeoutMs: 20_000,
    baselineTimeoutMs: 400,
    runGit: (args) => runGit(repo, args, { timeout: 60_000 }),
    runVerify: runVerification,
  });
  assert.equal(payload.verify.state, 'skipped');
  assert.equal(payload.full.state, 'timeout');
  assert.equal(payload.full.exit_code, null);
  assert.ok(payload.full.duration_ms >= 300);
});

test('a repository git failure reports error parts and still cleans up', async (t) => {
  const { dir, repo } = makeRepo(t);
  const payload = await probeBaseline({
    repo: join(dir, 'missing-repo'),
    repoTarget: 'app',
    verifyCommand: 'true',
    baselineCommand: 'true',
    verifyTimeoutMs: 1000,
    baselineTimeoutMs: 1000,
    runGit: () => Promise.reject(new Error('not a git repository')),
    runVerify: runVerification,
  });
  assert.equal(payload.base_commit, '');
  assert.equal(payload.verify.state, 'error');
  assert.match(payload.verify.log_tail, /not a git repository/);
  assert.equal(payload.full.state, 'error');
  void repo;
});
