import assert from 'node:assert/strict';
import { test } from 'node:test';

import { runWithBudget, wrapUpPrompt, wrapUpWindowMs } from '../budget.mjs';
import { resolveExecution, usageTokens } from '../worker-env.mjs';

const exec = { task_timeout_ms: 480_000, token_budget: 0, verify_command: 'pytest -q' };

test('the wrap-up window is a quarter of the budget, between one and five minutes', () => {
  assert.equal(wrapUpWindowMs(480_000, false), 0);
  assert.equal(wrapUpWindowMs(120_000, true), 0);
  assert.equal(wrapUpWindowMs(180_000, true), 60_000);
  assert.equal(wrapUpWindowMs(480_000, true), 120_000);
  assert.equal(wrapUpWindowMs(1_200_000, true), 300_000);
  assert.equal(wrapUpWindowMs(3_600_000, true), 300_000);
});

test('usage tokens count input, output and prompt-cache tokens', () => {
  assert.equal(usageTokens(undefined), 0);
  assert.equal(usageTokens({ input_tokens: 10, output_tokens: 5 }), 15);
  assert.equal(
    usageTokens({
      input_tokens: 10,
      output_tokens: 5,
      cache_creation_input_tokens: 100,
      cache_read_input_tokens: 1000,
    }),
    1115,
  );
  assert.equal(usageTokens({ input_tokens: 'nope', output_tokens: -3 }), 0);
});

test('a token budget is kept only when it is positive', () => {
  const defaults = { verifyCommand: '', taskTimeoutMs: 600_000, verifyTimeoutMs: 300_000 };
  assert.equal(resolveExecution({}, defaults).token_budget, 0);
  assert.equal(resolveExecution({ token_budget: 250_000 }, defaults).token_budget, 250_000);
  assert.equal(resolveExecution({ token_budget: -5 }, defaults).token_budget, 0);
});

test('a timed-out first turn is resumed once with a wrap-up prompt', async () => {
  const calls = [];
  const runAgent = async (worktree, prompt, options) => {
    calls.push({ worktree, prompt, options });
    if (calls.length === 1) {
      return {
        ok: false,
        summary: 'agent timed out after 360s',
        sessionId: 's-1',
        tokens: 100,
        timedOut: true,
      };
    }
    return {
      ok: true,
      summary: 'Committed what I have.',
      sessionId: 's-1',
      tokens: 50,
      timedOut: false,
    };
  };
  const progress = [];
  const result = await runWithBudget(runAgent, '/wt', 'first prompt', {
    ticketCode: 'SK-1',
    branch: 'fix/sk-1',
    promptInvocation: 'pytest -q',
    exec: { ...exec, token_budget: 1000 },
    wrapUp: true,
    onProgress: (step, text) => progress.push([step, text]),
  });
  assert.equal(calls.length, 2);
  assert.equal(calls[0].options.timeoutMs, 360_000);
  assert.equal(calls[0].options.tokenBudget, 1000);
  assert.equal(calls[0].options.resume, undefined);
  assert.equal(calls[1].options.resume, 's-1');
  assert.equal(calls[1].options.timeoutMs, 120_000);
  assert.equal(calls[1].options.tokenBudget, 900);
  assert.equal(calls[1].prompt, wrapUpPrompt('SK-1', 'fix/sk-1', 'pytest -q', 120_000));
  assert.match(calls[1].prompt, /Commit what you have on branch fix\/sk-1/);
  assert.deepEqual(progress, [
    ['wrapup', 'time budget nearly spent: asking the agent to wrap up and commit'],
  ]);
  assert.equal(result.ok, true);
  assert.equal(result.summary, 'Committed what I have.');
  assert.equal(result.tokens, 150);
});

test('a wrap-up turn that also times out reports the whole budget once', async () => {
  let count = 0;
  const runAgent = async () => {
    count += 1;
    return {
      ok: false,
      summary: count === 1 ? 'agent timed out after 360s' : 'agent timed out after 120s',
      sessionId: 's-1',
      tokens: 10,
      timedOut: true,
    };
  };
  const result = await runWithBudget(runAgent, '/wt', 'prompt', {
    ticketCode: 'SK-1',
    branch: 'fix/sk-1',
    promptInvocation: 'pytest -q',
    exec,
    wrapUp: true,
  });
  assert.equal(count, 2);
  assert.equal(result.ok, false);
  assert.equal(
    result.summary,
    'agent timed out after 480s (including a wrap-up reminder)',
  );
  assert.equal(result.tokens, 20);
});

test('no wrap-up when disabled, small, sessionless or already over the token budget', async () => {
  const timedOut = {
    ok: false,
    summary: 'agent timed out',
    sessionId: 's-1',
    tokens: 10,
    timedOut: true,
  };
  for (const [label, options] of [
    ['disabled', { exec, wrapUp: false }],
    ['small budget', { exec: { ...exec, task_timeout_ms: 120_000 }, wrapUp: true }],
    ['no session', { exec, wrapUp: true, first: { ...timedOut, sessionId: null } }],
    [
      'token budget spent',
      { exec: { ...exec, token_budget: 10 }, wrapUp: true },
    ],
  ]) {
    let calls = 0;
    const run = async () => {
      calls += 1;
      return options.first || timedOut;
    };
    const result = await runWithBudget(run, '/wt', 'prompt', {
      ticketCode: 'SK-1',
      branch: 'fix/sk-1',
      promptInvocation: 'pytest -q',
      ...options,
    });
    assert.equal(calls, 1, label);
    assert.equal(result.ok, false, label);
    assert.equal(result.timedOut, true, label);
  }
});
