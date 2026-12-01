import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

import { PendingFrames } from '../outbox.mjs';

test('pending frames survive a restart and are removed only on ack', () => {
  const dir = mkdtempSync(join(tmpdir(), 'skein-outbox-'));
  try {
    const path = join(dir, 'pending.json');
    const first = new PendingFrames(path);
    first.add('result:d-1', { t: 'result', worker_id: 'w-1' });
    first.add('steer:t-1', { t: 'steer_applied', worker_id: 'w-1' });

    const second = new PendingFrames(path);
    assert.equal(second.all().length, 2);

    second.ack('result:d-1');
    assert.deepEqual(second.all(), [{ t: 'steer_applied', worker_id: 'w-1' }]);

    const third = new PendingFrames(path);
    assert.deepEqual(third.all(), [{ t: 'steer_applied', worker_id: 'w-1' }]);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test('the same frame id is replaced, not duplicated', () => {
  const dir = mkdtempSync(join(tmpdir(), 'skein-outbox-'));
  try {
    const path = join(dir, 'pending.json');
    const frames = new PendingFrames(path);
    frames.add('result:d-1', { t: 'result', attempt: 1 });
    frames.add('result:d-1', { t: 'result', attempt: 2 });
    assert.deepEqual(frames.all(), [{ t: 'result', attempt: 2 }]);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
