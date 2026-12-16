// Evidence collection for a finished turn: commits, diffstat and the exact head SHA.
//
// On a huge repository these reads can outrun a heartbeat interval, so every git
// call runs through an injectable async runner (gitAsync in the agent, a fake in
// tests) that registers its child: the event loop keeps serving heartbeats and
// cancels while the evidence is being read.
export async function collectGitEvidence({ worktree, base, run, timeoutMs = 300_000 }) {
  let commits = '';
  let diffstat = '';
  let headSha = '';
  let files = [];
  try {
    commits = await run(worktree, ['log', '--oneline', `${base}..HEAD`], {
      timeout: timeoutMs,
    });
    diffstat = await run(worktree, ['diff', '--stat', `${base}..HEAD`], {
      timeout: timeoutMs,
    });
    headSha = await run(worktree, ['rev-parse', 'HEAD'], { timeout: timeoutMs });
    const names = await run(worktree, ['diff', '--name-only', `${base}..HEAD`], {
      timeout: timeoutMs,
    });
    files = names
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
  } catch {
    /* a read that fails stops collection; reads before it keep their values,
       exactly as the synchronous version did */
  }
  return { commits, diffstat, headSha, files };
}
