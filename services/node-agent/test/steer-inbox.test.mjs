import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { PendingFrames } from '../outbox.mjs';
import { writeStateFile } from '../state-file.mjs';
import { SteerInbox } from '../steer-inbox.mjs';

const message = { worker_id: 'w1', trigger_id: 't1', text: 'fix the sum' };
const result = { ok: true, head_sha: 'candidate-B' };
const applied = { t: 'steer_applied', worker_id: 'w1', trigger_id: 't1', result };

function files(t, state = { workers: { w1: {} }, steers: {} }) {
  const dir = mkdtempSync(join(tmpdir(), 'skein-steers-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const path = join(dir, 'node-state.json');
  writeStateFile(path, state);
  const outboxPath = join(dir, 'pending-frames.json');
  function open() {
    const { workers, steers } = JSON.parse(readFileSync(path, 'utf8'));
    const queues = new Map(Object.entries(steers));
    const outbox = new PendingFrames(outboxPath);
    const save = () => writeStateFile(path, { workers, steers: Object.fromEntries(queues) });
    const inbox = new SteerInbox(workers, queues, outbox, save);
    const sent = [];
    const send = (frame) => sent.push(frame);
    return { inbox, outbox, queues, workers, sent, send, save };
  }
  return { open, outboxPath };
}

test('one follow-up turn across queued, running, unacknowledged and acknowledged redelivery', (t) => {
  const { open } = files(t);
  const node = open();
  assert.equal(node.inbox.receive(message, node.send), true);
  assert.equal(node.inbox.receive({ ...message, text: 'duplicate' }, node.send), false);
  const batch = [...node.queues.get('w1')];
  assert.deepEqual(batch, [{ trigger_id: 't1', text: 'fix the sum' }]);

  // The node keeps this batch queued while the agent and verifier work.
  assert.equal(node.inbox.receive(message, node.send), false);
  assert.equal(node.inbox.receive({ ...message, trigger_id: 't2' }, node.send), true);
  node.inbox.complete('w1', batch, result, node.send);
  assert.deepEqual(node.sent.at(-1), applied);
  assert.deepEqual(node.queues.get('w1').map((item) => item.trigger_id), ['t2']);

  const restarted = open();
  assert.equal(restarted.inbox.receive(message, restarted.send), false);
  assert.deepEqual(restarted.sent, [
    { t: 'steer_accepted', worker_id: 'w1', trigger_id: 't1' }, applied,
  ]);
  restarted.inbox.acknowledge({ worker_id: 'other', trigger_id: 't1' });
  assert.deepEqual(restarted.outbox.all(), [applied]);
  restarted.inbox.acknowledge(message);
  assert.deepEqual(restarted.outbox.all(), []);
  assert.equal(restarted.inbox.receive(message, restarted.send), false);
  const afterAck = open();
  assert.equal(afterAck.inbox.receive(message, afterAck.send), false);
  assert.deepEqual(afterAck.sent, [{ t: 'steer_accepted', worker_id: 'w1', trigger_id: 't1' }]);
});

test('restart after saving a batch result and before saving the retired queue', (t) => {
  const { open } = files(t);
  const node = open();
  const second = { ...message, trigger_id: 't2' };
  node.inbox.receive(message, node.send);
  node.inbox.receive(second, node.send);
  node.inbox.saveState = () => { throw new Error('interrupted'); };
  const failure = { ok: false, summary: 'agent stopped' };
  assert.throws(() => node.inbox.complete('w1', node.queues.get('w1'), failure, node.send),
    /interrupted/);
  assert.equal(node.sent.some((frame) => frame.t === 'steer_applied'), false);

  const restored = open();
  assert.equal(restored.queues.size, 0);
  for (const item of [message, second]) {
    assert.equal(restored.inbox.receive(item, restored.send), false);
    assert.deepEqual(restored.sent.at(-1), {
      t: 'steer_applied', worker_id: 'w1', trigger_id: item.trigger_id, result: failure,
    });
    restored.inbox.acknowledge(item);
  }
  const afterAck = open();
  assert.deepEqual(afterAck.outbox.all(), []);
  assert.equal(afterAck.inbox.receive(second, afterAck.send), false);
});

test('legacy outbox and duplicate queues recover by worker and retain the first instruction', (t) => {
  const item = { trigger_id: 't2', text: 'run checks' };
  const { open, outboxPath } = files(t, {
    workers: { w1: {}, w2: {} },
    steers: {
      w1: [{ trigger_id: 't1', text: 'already applied' }, item, { ...item, text: 'retry' }],
      released: [item],
    },
  });
  const oldOutbox = new PendingFrames(outboxPath);
  oldOutbox.add('steer:t1', applied);
  const node = open();
  assert.deepEqual([...node.queues], [['w1', [item]]]);
  assert.equal(node.inbox.receive(message, node.send), false);
  assert.deepEqual(node.sent.at(-1), applied);
  assert.equal(node.inbox.receive({ ...message, worker_id: 'w2' }, node.send), true);
  node.inbox.complete('w2', node.queues.get('w2'), { ok: false }, node.send);
  node.inbox.acknowledge(message);
  assert.deepEqual(node.outbox.all().map((frame) => frame.worker_id), ['w2']);
  const restarted = open();
  assert.equal(restarted.inbox.receive(message, restarted.send), false);
  assert.deepEqual(restarted.queues.get('w1'), [item]);
});

test('a released worker replays only its outstanding result until acknowledged', (t) => {
  const { open } = files(t);
  const node = open();
  node.inbox.receive(message, node.send);
  node.inbox.complete('w1', node.queues.get('w1'), result, node.send);
  delete node.workers.w1;
  node.save();
  const restarted = open();
  assert.equal(restarted.inbox.receive(message, restarted.send), false);
  assert.deepEqual(restarted.sent.at(-1), applied);
  restarted.inbox.acknowledge(message);
  restarted.sent.length = 0;
  assert.equal(restarted.inbox.receive(message, restarted.send), false);
  assert.deepEqual(restarted.sent, []);
  assert.equal(restarted.queues.size, 0);
});
