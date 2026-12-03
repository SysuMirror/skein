// Asynchronous git runner for operations that can be slow (push, worktree add).
// The node agent must keep heartbeats and cancellation alive while git runs.
import { execFile } from 'node:child_process';

export function runGit(
  repo,
  args,
  { timeout = 300_000, maxBuffer = 8 * 1024 * 1024, onChild = null, onSettled = null } = {},
) {
  return new Promise((resolve, reject) => {
    const child = execFile(
      'git',
      ['-C', repo, ...args],
      { encoding: 'utf8', timeout, maxBuffer },
      (error, stdout, stderr) => {
        if (onSettled) onSettled(child);
        if (error) {
          const detail = String(stderr || '').trim() || error.message;
          reject(new Error(detail.split('\n').slice(-3).join(' ').slice(0, 500)));
          return;
        }
        resolve(String(stdout || '').trim());
      },
    );
    if (onChild) onChild(child);
  });
}
