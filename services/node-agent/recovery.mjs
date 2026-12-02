// Startup recovery helpers for interrupted turns that committed work before
// persisting their result to pending-frames.json.

function parseCommitCount(value) {
  if (typeof value === 'number') {
    return Number.isInteger(value) ? value : NaN;
  }
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (!/^[+-]?\d+$/.test(trimmed)) return NaN;
    const parsed = Number(trimmed);
    return Number.isSafeInteger(parsed) ? parsed : NaN;
  }
  return NaN;
}

export function recoveryAction({ inflight, resultPending, commitCount } = {}) {
  if (!inflight) return 'none';
  if (resultPending) return 'pending';
  const count = parseCommitCount(commitCount);
  if (!Number.isInteger(count) || count <= 0) return 'redo';
  return 'collect';
}

export function hasPendingResult(workerId, inflight, pendingFrames) {
  if (!inflight || !pendingFrames) return false;
  if (inflight.kind === 'dispatch') {
    return Boolean(
      inflight.dispatch_id && pendingFrames.hasPrefix(`result:${inflight.dispatch_id}`),
    );
  }
  if (inflight.kind === 'steer') {
    const triggerIds = Array.isArray(inflight.trigger_ids) ? inflight.trigger_ids : [];
    return triggerIds.length > 0 && triggerIds.every((triggerId) =>
      Boolean(triggerId && pendingFrames.findSteer(workerId, triggerId)),
    );
  }
  return false;
}

function validInflight(inflight) {
  if (!inflight || typeof inflight !== 'object') return false;
  if (!inflight.base || !inflight.branch) return false;
  if (inflight.kind === 'dispatch') {
    return Boolean(inflight.dispatch_id && inflight.ticket_id);
  }
  if (inflight.kind === 'steer') {
    return Boolean(
      inflight.ticket_id &&
        Array.isArray(inflight.trigger_ids) &&
        inflight.trigger_ids.length > 0 &&
        inflight.trigger_ids.every((id) => typeof id === 'string' && id.length > 0),
    );
  }
  return false;
}

export function inspectWorkerRecovery({
  workerId,
  worker,
  pendingFrames,
  countCommits,
  log = () => {},
}) {
  const inflight = worker?.inflight;
  if (!inflight) return { action: 'none', inflight: null };

  const applied =
    inflight.kind === 'steer' &&
    Array.isArray(inflight.trigger_ids) &&
    inflight.trigger_ids.length > 0 &&
    inflight.trigger_ids.every((id) => worker?.applied_steers?.includes(id));
  const resultPending = applied || hasPendingResult(workerId, inflight, pendingFrames);
  if (resultPending) {
    return { action: recoveryAction({ inflight, resultPending: true }), inflight };
  }

  if (!validInflight(inflight) || !worker.worktree) {
    log(`[node] recovery skipped for ${workerId}: incomplete inflight metadata`);
    return { action: 'redo', inflight, error: 'incomplete inflight metadata' };
  }

  let commitCount;
  try {
    commitCount = countCommits(worker.worktree, inflight.base);
  } catch (error) {
    log(`[node] recovery git check failed for ${workerId}: ${error?.message || error}`);
    return { action: 'redo', inflight, error };
  }

  const action = recoveryAction({ inflight, resultPending: false, commitCount });
  return { action, inflight, commitCount };
}

export function scanWorkersForRecovery({
  workers,
  pendingFrames,
  countCommits,
  clearInflight,
  markRecovering,
  log = () => {},
}) {
  const toCollect = [];
  for (const [workerId, worker] of Object.entries(workers || {})) {
    const plan = inspectWorkerRecovery({
      workerId,
      worker,
      pendingFrames,
      countCommits,
      log,
    });
    if (plan.action === 'none') continue;
    if (plan.action === 'pending' || plan.action === 'redo') {
      clearInflight(workerId, worker, plan.inflight);
      continue;
    }
    if (plan.action === 'collect') {
      markRecovering(workerId, worker, plan.inflight);
      toCollect.push({ workerId, worker, inflight: plan.inflight });
    }
  }
  return toCollect;
}

export function persistRecoveredResult({
  workerId,
  worker,
  inflight,
  collected,
  pendingFrames,
  flushPending = () => {},
  steerInbox,
  send = () => {},
  clearInflight = () => {},
}) {
  const result = { ...collected, recovered: true };
  if (inflight.kind === 'dispatch') {
    if (inflight.dispatch_id) worker.dispatch_id = inflight.dispatch_id;
    pendingFrames.add(`result:${inflight.dispatch_id}`, {
      t: 'result',
      dispatch_id: inflight.dispatch_id,
      ticket_id: inflight.ticket_id,
      worker_id: workerId,
      result,
    });
    clearInflight(workerId, worker, inflight);
    flushPending();
    return result;
  }
  if (inflight.kind === 'steer') {
    const batch = inflight.trigger_ids.map((trigger_id) => ({ trigger_id }));
    steerInbox.complete(workerId, batch, result, send);
    clearInflight(workerId, worker, inflight);
    return result;
  }
  throw new Error(`unsupported inflight kind: ${String(inflight.kind)}`);
}

export async function recoverInflightWorker({
  workerId,
  worker,
  inflight,
  collectResult,
  pendingFrames,
  flushPending = () => {},
  steerInbox,
  send = () => {},
  clearInflight = () => {},
  isAborted = () => false,
  isShuttingDown = () => false,
  log = () => {},
}) {
  try {
    const collected = await collectResult(
      worker,
      { id: inflight.ticket_id },
      inflight.base,
      inflight.branch,
      workerId,
    );
    if (!collected || collected.aborted || isAborted()) {
      log(`[node] recovery aborted for ${workerId}`);
      if (!isShuttingDown()) {
        try {
          clearInflight(workerId, worker, inflight);
        } catch (clearError) {
          log(`[node] failed to clear inflight for ${workerId}: ${clearError?.message || clearError}`);
        }
      }
      return { status: 'aborted' };
    }
    const result = persistRecoveredResult({
      workerId,
      worker,
      inflight,
      collected,
      pendingFrames,
      flushPending,
      steerInbox,
      send,
      clearInflight,
    });
    log(`[node] recovered ${inflight.kind} for ${workerId} (${result.head_sha || 'no-head'})`);
    return { status: 'recovered', result };
  } catch (error) {
    log(`[node] recovery failed for ${workerId}: ${error?.message || error}`);
    if (!isShuttingDown()) {
      try {
        clearInflight(workerId, worker, inflight);
      } catch (clearError) {
        log(`[node] failed to clear inflight for ${workerId}: ${clearError?.message || clearError}`);
      }
    }
    return { status: 'failed', error };
  }
}
