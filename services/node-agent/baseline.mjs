// Repository baseline probe: run the verification and a full-test command on a scratch
// worktree at the repository's current HEAD, in a throwaway HOME, and report what happened.
// It runs off the worker slots; a hanging command ends as `timeout`, not a stuck queue.

import { mkdirSync, rmSync } from 'node:fs';
import { dirname, join } from 'node:path';

import { workerProcessEnvironment } from './worker-env.mjs';

function part(state, command, logTail = '') {
  return { state, command, exit_code: null, log_tail: logTail, duration_ms: 0 };
}

export async function probeBaseline({
  repo,
  repoTarget,
  verifyCommand = '',
  baselineCommand = '',
  env = {},
  verifyTimeoutMs = 10 * 60_000,
  baselineTimeoutMs = 5 * 60_000,
  runGit,
  runVerify,
}) {
  const safe = String(repoTarget || 'repo').replace(/[^a-zA-Z0-9_.-]/g, '_');
  const worktree = join(dirname(repo), `wt-baseline-${safe}`);
  const probeHome = join(dirname(repo), `home-baseline-${safe}`);
  let baseCommit = '';
  let verify = verifyCommand
    ? part('error', verifyCommand, 'probe did not run')
    : part('skipped', '');
  let full = baselineCommand
    ? part('error', baselineCommand, 'probe did not run')
    : part('skipped', '');
  try {
    try {
      await runGit(['worktree', 'remove', '--force', worktree]);
    } catch {
      /* no leftover worktree */
    }
    rmSync(worktree, { recursive: true, force: true });
    baseCommit = String(await runGit(['rev-parse', 'HEAD'])).trim();
    await runGit(['worktree', 'add', '--detach', worktree]);
    mkdirSync(join(probeHome, '.claude'), { recursive: true });
    mkdirSync(join(probeHome, '.npm'), { recursive: true });
    const envForProbe = workerProcessEnvironment(env, probeHome);
    const runPart = async (command, timeoutMs) => {
      if (!command) return part('skipped', '');
      const started = Date.now();
      const result = await runVerify({
        command,
        cwd: worktree,
        env: envForProbe,
        timeoutMs,
        readHead: () => baseCommit,
      });
      const durationMs = Date.now() - started;
      if (!result) return part('skipped', command);
      const state = result.state === 'error' && result.timed_out ? 'timeout' : result.state;
      return {
        state,
        command,
        exit_code: result.exit_code ?? null,
        log_tail: String(result.log_tail || '').slice(-2000),
        duration_ms: durationMs,
      };
    };
    verify = await runPart(verifyCommand, verifyTimeoutMs);
    full = await runPart(baselineCommand, baselineTimeoutMs);
  } catch (error) {
    const message = String(error?.message || error).slice(0, 300);
    const failed = (item) => (item.command ? { ...item, state: 'error', log_tail: message } : item);
    verify = failed(verify);
    full = failed(full);
  } finally {
    try {
      await runGit(['worktree', 'remove', '--force', worktree]);
    } catch {
      /* best effort */
    }
    try {
      rmSync(probeHome, { recursive: true, force: true });
    } catch {
      /* best effort */
    }
  }
  return { t: 'baseline', repo_target: repoTarget, base_commit: baseCommit, verify, full };
}
