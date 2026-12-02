function rememberApplied(worker, ids) {
  const applied = new Set(worker.applied_steers);
  const size = applied.size;
  for (const id of ids) applied.add(id);
  if (applied.size === size) return false;
  worker.applied_steers = [...applied];
  return true;
}

export class SteerInbox {
  constructor(workers, queues, outbox, saveState) {
    this.workers = workers;
    this.queues = queues;
    this.outbox = outbox;
    this.saveState = saveState;

    // An old node, or a restart just after the outbox write, may still queue finished work.
    let changed = false;
    for (const frame of outbox.all()) {
      const worker = workers[frame.worker_id];
      if (frame.t === 'steer_applied' && worker && frame.trigger_id) {
        if (rememberApplied(worker, [frame.trigger_id])) changed = true;
      }
    }
    for (const [workerId, queue] of queues) {
      const worker = workers[workerId];
      const seen = new Set(worker?.applied_steers);
      const remaining = [];
      if (worker) {
        for (const item of queue) {
          if (seen.has(item.trigger_id)) continue;
          seen.add(item.trigger_id);
          remaining.push(item);
        }
      }
      if (!remaining.length) queues.delete(workerId);
      else queues.set(workerId, remaining);
      if (remaining.length !== queue.length || !remaining.length) changed = true;
    }
    if (changed) saveState();
  }

  receive({ worker_id: workerId, trigger_id: triggerId, text }, send) {
    const pending = this.outbox.findSteer(workerId, triggerId);
    const worker = this.workers[workerId];
    if (!triggerId || (!worker && !pending)) return false;
    const queue = this.queues.get(workerId) || [];
    const fresh =
      !pending &&
      !worker.applied_steers?.includes(triggerId) &&
      !queue.some((item) => item.trigger_id === triggerId);
    if (fresh) {
      queue.push({ trigger_id: triggerId, text });
      this.queues.set(workerId, queue);
      this.saveState();
    }
    send({ t: 'steer_accepted', worker_id: workerId, trigger_id: triggerId });
    if (pending) send(pending.frame);
    return fresh;
  }

  complete(workerId, batch, result, send) {
    const worker = this.workers[workerId];
    if (!worker) return;
    const ids = new Set(batch.map((item) => item.trigger_id));
    const entries = [...ids].map((triggerId) => ({
      id: `steer:${workerId}:${triggerId}`,
      frame: { t: 'steer_applied', worker_id: workerId, trigger_id: triggerId, result },
    }));
    // Persist every result from this turn together, before retiring the input or sending it.
    this.outbox.addAll(entries);
    rememberApplied(worker, ids);
    const remaining = (this.queues.get(workerId) || []).filter((item) => !ids.has(item.trigger_id));
    if (remaining.length) this.queues.set(workerId, remaining);
    else this.queues.delete(workerId);
    this.saveState();
    for (const { frame } of entries) send(frame);
  }

  acknowledge({ worker_id: workerId, trigger_id: triggerId }) {
    const pending = this.outbox.findSteer(workerId, triggerId);
    if (pending) this.outbox.ack(pending.id);
  }
}
