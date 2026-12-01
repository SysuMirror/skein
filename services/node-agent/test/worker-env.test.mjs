import assert from 'node:assert/strict';
import { test } from 'node:test';

import { workerEnvironment } from '../worker-env.mjs';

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
