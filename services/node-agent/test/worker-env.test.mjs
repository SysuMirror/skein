import assert from 'node:assert/strict';
import { test } from 'node:test';

import { workerEnvironment, workerProcessEnvironment } from '../worker-env.mjs';

test('the worker environment drops control-plane and node credentials', () => {
  const env = workerEnvironment({
    PATH: '/usr/bin',
    HOME: '/home/cloud',
    SKEIN_TOKEN: 'secret',
    NODE_TOKEN: 'secret',
    SKEIN_NODE_TOKEN: 'secret',
    SKEIN_GITHUB_TOKEN: 'secret',
    CONTROLLER_URL: 'wss://example',
    SKEIN_CONTROL_URL: 'https://example',
    AWS_SECRET_ACCESS_KEY: 'secret',
  });
  assert.deepEqual(env, { PATH: '/usr/bin', HOME: '/home/cloud' });
});

test('the worker environment keeps the model gateway and locale', () => {
  const env = workerEnvironment({ PATH: '/bin', LANG: 'C.UTF-8', ANTHROPIC_BASE_URL: 'x' });
  assert.equal(env.ANTHROPIC_BASE_URL, 'x');
  assert.equal(env.LANG, 'C.UTF-8');
});

test('the worker environment is an allowlist, not a denylist', () => {
  const env = workerEnvironment({ PATH: '/bin', RANDOM_SECRET: 'nope', OPENAI_API_KEY: 'k' });
  assert.equal(env.RANDOM_SECRET, undefined);
  assert.equal(env.OPENAI_API_KEY, 'k');
});

test('the worker process environment sets the worker HOME as the Windows profile', () => {
  const home = 'C:/srv/home-w1';
  const windows = workerProcessEnvironment({ PATH: '/bin', USERPROFILE: 'C:/Users/node' }, home, 'win32');
  assert.equal(windows.HOME, home);
  assert.equal(windows.USERPROFILE, home);

  const posix = workerProcessEnvironment({ PATH: '/bin', USERPROFILE: 'C:/Users/node' }, '/srv/home-w1', 'linux');
  assert.equal(posix.HOME, '/srv/home-w1');
  assert.equal(posix.USERPROFILE, undefined);
  assert.equal(posix.GIT_AUTHOR_NAME, 'Skein Worker');
  assert.equal(posix.GIT_COMMITTER_EMAIL, 'skein-worker@localhost');
});

test('a deployment can name the worker git identity', () => {
  const env = workerProcessEnvironment(
    { GIT_AUTHOR_NAME: 'Node Bot', GIT_AUTHOR_EMAIL: 'bot@example.invalid' },
    '/srv/home-w1',
    'linux',
  );
  assert.equal(env.GIT_AUTHOR_NAME, 'Node Bot');
  assert.equal(env.GIT_COMMITTER_NAME, 'Skein Worker');
});

test('worker tools default to the built-in list plus the verification command', async () => {
  const { workerTools } = await import('../worker-env.mjs');
  const tools = workerTools({ verifyCommand: 'cd backend && python -m pytest -q tests/unit' });
  assert.ok(tools.includes('Bash(python3 -m pytest:*)'));
  assert.ok(tools.includes('Bash(cd backend:*)'));
  assert.ok(tools.includes('Bash(python -m pytest -q tests/unit:*)'));
  assert.equal(workerTools({ allowed: 'Read' }), 'Read');
});

test('strict worker tools allow only a verification invocation to run tests', async () => {
  const { workerTools } = await import('../worker-env.mjs');
  const tools = workerTools({
    verifyCommand: 'cd backend && python -m pytest -q tests/unit',
    strict: true,
    verifyInvocation: 'sh /state/verify.sh',
  });
  assert.equal(tools.includes('Bash(python3 -m pytest:*)'), false);
  assert.equal(tools.includes('Bash(python -m pytest -q tests/unit:*)'), false);
  assert.equal(tools.includes('Bash(npm test:*)'), false);
  assert.ok(tools.includes('Bash(git:*)'));
  assert.ok(tools.includes('Bash(sh /state/verify.sh:*)'));
});

test('verification patterns skip segments with pipes or redirects', async () => {
  const { verificationToolPatterns } = await import('../worker-env.mjs');
  assert.deepEqual(
    verificationToolPatterns('make test 2>&1 | tail -5 && python -c "x"'),
    ['Bash(python -c "x":*)'],
  );
});

test('execution overrides can lower timeouts and change the verification command', async () => {
  const { resolveExecution } = await import('../worker-env.mjs');
  const defaults = {
    verifyCommand: 'pytest -q',
    taskTimeoutMs: 1_200_000,
    verifyTimeoutMs: 600_000,
    strictTools: false,
  };
  assert.deepEqual(resolveExecution(undefined, defaults), {
    verify_command: 'pytest -q',
    task_timeout_ms: 1_200_000,
    verify_timeout_ms: 600_000,
    token_budget: 0,
    strict_tools: false,
  });
  assert.deepEqual(
    resolveExecution(
      {
        verify_command: 'python -m pytest -q tests/test_ui.py',
        task_timeout_ms: 480_000,
        verify_timeout_ms: 120_000,
        strict_tools: true,
      },
      defaults,
    ),
    {
      verify_command: 'python -m pytest -q tests/test_ui.py',
      task_timeout_ms: 480_000,
      verify_timeout_ms: 120_000,
      token_budget: 0,
      strict_tools: true,
    },
  );
});

test('a ticket cannot raise a timeout or loosen the node strict switch', async () => {
  const { resolveExecution } = await import('../worker-env.mjs');
  const strictNode = {
    verifyCommand: 'pytest -q',
    taskTimeoutMs: 300_000,
    verifyTimeoutMs: 60_000,
    strictTools: true,
  };
  const resolved = resolveExecution(
    { task_timeout_ms: 9_000_000, verify_timeout_ms: 9_000_000, strict_tools: false },
    strictNode,
  );
  assert.equal(resolved.task_timeout_ms, 300_000);
  assert.equal(resolved.verify_timeout_ms, 60_000);
  assert.equal(resolved.strict_tools, true);
});
