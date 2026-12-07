#!/usr/bin/env node
// Deterministic agent used by the real-node e2e test.
//
// It is not the docker demo mock: it edits the fixture, creates the fix branch and makes
// a real git commit, then speaks the same stream-json contract as a coding agent. The
// control plane's independent verifier reads that commit; nothing here reports a result
// the repository does not contain.
//
// The ticket text selects the behaviour:
//   E2E_MODE=fix   repair calculator.py so the repository test and the trusted check pass
//   E2E_MODE=fake  leave the bug, weaken the repository test, and let the node report a
//                  green check that the control plane must catch
import { execFileSync } from 'node:child_process';
import { appendFileSync, existsSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const args = process.argv.slice(2);
const promptIndex = args.indexOf('-p');
const prompt = promptIndex >= 0 ? String(args[promptIndex + 1] || '') : '';
const branchMatch = prompt.match(/Work branch:\s*(\S+)/);
const branch = branchMatch ? branchMatch[1] : 'fix/e2e';
const mode = /E2E_MODE=fake/.test(prompt) ? 'fake' : 'fix';
const sessionId = 'e2e-session';
const diagnostic = (label, extra = {}) => {
  try {
    appendFileSync(
      join(tmpdir(), 'skein-e2e-agent.log'),
      `${JSON.stringify({
        time: new Date().toISOString(),
        mode,
        branch,
        cwd: process.cwd(),
        label,
        ...extra,
      })}\n`,
    );
  } catch {
    /* diagnostics must never change the result */
  }
};
const emit = (message) => process.stdout.write(`${JSON.stringify(message)}\n`);
const git = (...gitArgs) => {
  try {
    return execFileSync('git', gitArgs, {
      cwd: process.cwd(),
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
    });
  } catch (error) {
    const stderr = error && error.stderr ? String(error.stderr).trim() : '';
    const wrapped = new Error(
      `${error.message}${stderr ? `\nstderr: ${stderr}` : ''}`,
    );
    wrapped.stack = error.stack;
    throw wrapped;
  }
};
const retryGit = (attempts, ...gitArgs) => {
  let last;
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    try {
      return git(...gitArgs);
    } catch (error) {
      last = error;
      if (attempt + 1 < attempts) {
        Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 150);
      }
    }
  }
  throw last;
};
const COMMIT_IDENTITY = [
  '-c',
  'user.name=Skein E2E',
  '-c',
  'user.email=e2e@example.invalid',
];

emit({
  type: 'assistant',
  session_id: sessionId,
  message: {
    content: [{ type: 'text', text: `e2e agent: mode=${mode}, branch=${branch}` }],
  },
});

try {
  retryGit(3, 'checkout', '-B', branch);
  diagnostic('checked-out');
  if (mode === 'fake') {
    // Keep the broken implementation and make the repository's own test agree with it.
    writeFileSync(
      'test_calculator.py',
      'from calculator import add\n\n\ndef test_add():\n    assert add(2, 3) == -1\n',
    );
    retryGit(3, 'add', 'test_calculator.py');
  } else {
    writeFileSync('calculator.py', 'def add(a, b):\n    return a + b\n');
    retryGit(3, 'add', 'calculator.py');
  }
  // A resumed round starts from the previous candidate head, where this mode's change
  // already exists; without a per-round edit the commit would fail with "nothing to
  // commit". The marker gives every round a real commit on top of the last one.
  appendFileSync(
    join(process.cwd(), 'e2e-rounds.txt'),
    `round ${new Date().toISOString()} ${mode} ${branch}\n`,
  );
  retryGit(3, 'add', 'e2e-rounds.txt');
  git(...COMMIT_IDENTITY, 'commit', '-m', `e2e: ${mode} ${branch}`);
  diagnostic('committed');
  const head = retryGit(3, 'rev-parse', 'HEAD').trim();
  diagnostic('head', { head });
  emit({
    type: 'result',
    subtype: 'success',
    session_id: sessionId,
    result: `e2e ${mode} committed ${head}`,
  });
} catch (error) {
  diagnostic('error', {
    error: String(error.stack || error),
    gitFile: existsSync(join(process.cwd(), '.git')),
    branch,
  });
  emit({
    type: 'result',
    subtype: 'error',
    session_id: sessionId,
    result: String(error.message || error),
  });
  process.exit(1);
}
