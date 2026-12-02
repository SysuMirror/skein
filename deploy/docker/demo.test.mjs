import assert from 'node:assert/strict';
import test from 'node:test';
import { verifyDelivery } from './demo.mjs';

const ticketId = 'ticket-1';
const dispatchId = 'dispatch-1';
const headSha = 'a'.repeat(40);

function delivery() {
  const candidate = { ticket_id: ticketId, dispatch_id: dispatchId, head_sha: headSha };
  const verification = { ...candidate, state: 'passed', exit_code: 0 };
  return {
    ticket: { id: ticketId, status: 'review' },
    dispatches: [{ ticket_id: ticketId, id: dispatchId, head_sha: headSha, state: 'done', pushed: 1 }],
    verifications: [verification],
    receipt: { ...verification, pushed: true, reported_by: 'node' },
  };
}

test('matches verification to the ticket, dispatch and commit', () => {
  const detail = delivery();
  const [current] = detail.verifications;
  detail.verifications.unshift({ ...current, head_sha: 'b'.repeat(40), state: 'failed' });
  assert.equal(verifyDelivery(detail, ticketId, dispatchId), headSha);
  detail.verifications.pop();
  assert.throws(() => verifyDelivery(detail, ticketId, dispatchId), /no passing verification/);
});

test('a newer failed check on the same candidate supersedes the previous pass', () => {
  const detail = delivery();
  detail.verifications.unshift({ ...detail.verifications[0], state: 'failed', exit_code: 1 });
  assert.throws(() => verifyDelivery(detail, ticketId, dispatchId), /no passing verification/);
});

test('requires successful push and a displayed receipt for this commit', () => {
  const detail = delivery();
  detail.dispatches[0].pushed = 0;
  assert.throws(() => verifyDelivery(detail, ticketId, dispatchId), /not pushed/);
  detail.dispatches[0].pushed = 1;
  detail.receipt.head_sha = 'b'.repeat(40);
  assert.throws(() => verifyDelivery(detail, ticketId, dispatchId), /receipt does not match/);
});
