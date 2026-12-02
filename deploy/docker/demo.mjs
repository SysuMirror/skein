#!/usr/bin/env node
// The demo connector for the docker compose stack.
//
// It plays two roles that are separate in a real deployment: a connector that submits a
// trigger through the public API with its own key, and the operator who dispatches the
// resulting ticket (that would be a click in the console). Then it follows the ticket until
// the worker's fix is waiting for review.
//
// Everything it uses is the real API; the only shortcut is that the connector's key is
// declared in the compose file instead of being issued from the console.

import assert from 'node:assert/strict';
import { pathToFileURL } from 'node:url';

const CONTROL = (process.env.CONTROL_URL || 'http://control:7800').replace(/\/+$/, '');
const TOKEN = process.env.SKEIN_TOKEN || '';
const KEY = process.env.SKEIN_CONNECTOR_KEY || '';
const REPO_TARGET = process.env.REPO_TARGET || 'demo';

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function say(line = '') {
  console.log(line);
}

async function call(method, path, body, headers = {}) {
  const response = await fetch(`${CONTROL}${path}`, {
    method,
    headers: { 'Content-Type': 'application/json', ...headers },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  return { status: response.status, data };
}

async function waitFor(label, timeoutMs, probe) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const value = await probe();
    if (value) return value;
    await sleep(1000);
  }
  throw new Error(`timed out waiting for ${label}`);
}


export function verifyDelivery(detail, ticketId, dispatchId) {
  const { ticket, dispatches, verifications, receipt } = detail;
  assert.equal(ticket.id, ticketId, 'unexpected ticket');
  assert.equal(ticket.status, 'review', 'expected a ticket awaiting human review');

  const dispatch = dispatches.find((row) => row.id === dispatchId && row.ticket_id === ticketId);
  assert.equal(dispatch?.state, 'done', 'dispatch did not finish');
  const headSha = dispatch.head_sha;
  assert.ok(typeof headSha === 'string' && headSha.trim(), 'dispatch has no commit SHA');
  assert.ok(dispatch.pushed === 1 || dispatch.pushed === true, 'branch was not pushed');
  assert.ok(!dispatch.push_error, dispatch.push_error);

  // The API returns newest first. A newer failed check for this candidate supersedes a pass.
  const check = verifications.find((row) =>
    row.ticket_id === ticketId && row.dispatch_id === dispatchId && row.head_sha === headSha
  );
  assert.equal(check?.state, 'passed', 'no passing verification for this dispatch and commit');
  assert.equal(check.exit_code, 0, 'verification returned a non-zero exit code');
  assert.ok(receipt && receipt.ticket_id === ticketId && receipt.dispatch_id === dispatchId &&
    receipt.head_sha === headSha, 'displayed receipt does not match the verified commit');
  assert.ok(receipt.reported_by === 'node' && receipt.state === 'passed' &&
    receipt.exit_code === 0 && receipt.pushed === true, 'displayed receipt lacks delivery evidence');
  return headSha;
}

async function main() {
  say('skein demo — waiting for the control plane');
  await waitFor('the control plane', 120_000, async () => {
    try {
      const { status } = await call('GET', '/health/ready');
      return status === 200;
    } catch {
      return false;
    }
  });

  say('waiting for the demo node to register');
  await waitFor('the demo node', 120_000, async () => {
    const { status, data } = await call('GET', '/internal/nodes', undefined, {
      'X-Skein-Token': TOKEN,
    });
    if (status !== 200) return false;
    return (data?.nodes || []).some(
      (node) => node.id === 'demo-node' && node.status === 'online'
    );
  });

  // 1. The connector submits a trigger (idempotent on source + external_id).
  const externalId = `run-${Date.now()}`;
  say('');
  say('1) the connector submits a trigger through the public API (/api/v1)');
  const created = await call(
    'POST',
    '/api/v1/triggers',
    {
      title: 'Fix add() in the demo app: it subtracts instead of adding',
      description:
        'calculator.py has `return a - b` in add(). It should add. Please fix it and leave a note.',
      source: 'demo',
      external_id: externalId,
      requester: 'demo:visitor',
      mentioned: true,
      category: 'bug',
      severity: 'normal',
      labels: ['demo'],
    },
    { Authorization: `Bearer ${KEY}` }
  );
  if (created.status !== 201 && created.status !== 200) {
    throw new Error(`submit failed: HTTP ${created.status} ${JSON.stringify(created.data)}`);
  }
  const ticket = created.data.ticket;
  say(`   ${ticket.code} created (${ticket.status})`);

  // 2. The operator dispatches it to the demo repo target. Same API the console uses.
  say('2) the operator dispatches it to the "demo" repository target');
  const dispatched = await call(
    'POST',
    `/internal/tickets/${encodeURIComponent(ticket.id)}/dispatch?repo_target=${encodeURIComponent(REPO_TARGET)}`,
    undefined,
    { 'X-Skein-Token': TOKEN }
  );
  if (dispatched.status !== 200 || dispatched.data?.ok !== true) {
    throw new Error(`dispatch failed: HTTP ${dispatched.status} ${JSON.stringify(dispatched.data)}`);
  }
  const dispatchId = dispatched.data.dispatch_id;
  assert.ok(dispatchId, 'dispatch response is missing dispatch_id');
  say(`   dispatched ${dispatchId} to node ${dispatched.data.node_id}`);

  // The operator reads the same detail and node-reported receipt as the console.
  say('3) waiting for verification and push to the local bare origin');
  let last = '';
  const detail = await waitFor('the dispatch to reach human review', 300_000, async () => {
    const { status, data } = await call('GET', `/internal/tickets/${encodeURIComponent(ticket.id)}`, undefined, {
      'X-Skein-Token': TOKEN,
    });
    if (status !== 200) throw new Error(`ticket detail failed: HTTP ${status}`);
    const state = data.ticket.status;
    if (state !== last) {
      say(`   status: ${state}`);
      last = state;
    }
    const dispatch = data.dispatches.find((row) => row.id === dispatchId);
    if (dispatch && ['failed', 'cancelled'].includes(dispatch.state)) {
      throw new Error(`dispatch ${dispatchId} ${dispatch.state}: ${dispatch.detail || 'no detail'}`);
    }
    return ['review', 'done', 'rejected', 'failed'].includes(state) ? data : null;
  });

  const headSha = verifyDelivery(detail, ticket.id, dispatchId);
  say(`   receipt verified: dispatch=${dispatchId} sha=${headSha} verification=passed exit=0 pushed=true`);
  say(`\n${ticket.code} is ready for human review.`);
  say(`console: ${CONTROL.replace('control', 'localhost')}/console/#/tickets/${ticket.id}`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch((error) => {
    console.error(`demo failed: ${error.message}`);
    process.exitCode = 1;
  });
}
