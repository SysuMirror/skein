// Asynchronous VERIFY_COMMAND runner.
//
// The receipt matches the old spawnSync result: no command yields null; exit 0 is
// `passed`; a non-zero exit is `failed`; timeout, maxBuffer, and spawn failures are
// `error` with a null exit code. stdout then stderr are decoded as UTF-8 and only the
// last `tailChars` characters are kept. The child is its own process group so cancel,
// shutdown, and timeout can signal the whole group without blocking the node event loop.
// SIGTERM is followed by SIGKILL. A direct shell can exit while a descendant ignores
// TERM; that close still kills the owned group before the escalation timer is cleared.
import { spawn } from 'node:child_process';
import { StringDecoder } from 'node:string_decoder';
import { join } from 'node:path';

const DEFAULT_TIMEOUT_MS = 10 * 60_000;
const DEFAULT_MAX_BUFFER = 8 * 1024 * 1024;
const DEFAULT_TAIL = 4000;
const KILL_GRACE_MS = 10_000;

function killGroup(child, signal) {
  if (!child || child.pid == null) return;
  if (process.platform === 'win32') {
    // Git's sh.exe can spawn another shell before the actual check.
    if (child.exitCode !== null || child.signalCode !== null) return;
    const taskkill = join(process.env.SystemRoot, 'System32', 'taskkill.exe');
    spawn(taskkill, ['/PID', String(child.pid), '/T', '/F'], {
      windowsHide: true,
      stdio: 'ignore',
    }).on('error', () => child.kill());
    return;
  }
  try {
    process.kill(-child.pid, signal);
  } catch {
    try {
      child.kill(signal);
    } catch {
      /* already gone */
    }
  }
}

function createTail(limit) {
  const decoder = new StringDecoder('utf8');
  return {
    text: '',
    bytes: 0,
    push(chunk) {
      this.bytes += chunk.length;
      this.text += decoder.write(chunk);
      if (this.text.length > limit) this.text = this.text.slice(-limit);
    },
    end() {
      this.text += decoder.end();
      if (this.text.length > limit) this.text = this.text.slice(-limit);
    },
  };
}

export function runVerification({
  command,
  cwd,
  env = {},
  timeoutMs = DEFAULT_TIMEOUT_MS,
  maxBuffer = DEFAULT_MAX_BUFFER,
  tailChars = DEFAULT_TAIL,
  shell = 'sh',
  readHead = () => '',
  onChild = () => {},
  onSettled = () => {},
} = {}) {
  if (!command) return Promise.resolve(null);

  const started = Date.now();
  let abort = () => {};
  const promise = new Promise((resolve) => {
    let child;
    try {
      child = spawn(shell, ['-c', command], {
        cwd,
        env,
        stdio: ['ignore', 'pipe', 'pipe'],
        detached: true,
        windowsHide: true,
      });
    } catch {
      const finished = Date.now();
      resolve({
        state: 'error',
        command,
        exit_code: null,
        log_tail: '',
        head_sha: safeHead(readHead),
        timed_out: false,
        started_at: started / 1000,
        finished_at: finished / 1000,
      });
      return;
    }

    onChild(child);

    const stdout = createTail(tailChars);
    const stderr = createTail(tailChars);
    let closeCode = null;
    let settled = false;
    let timedOut = false;
    let overflow = false;
    let spawnError = null;
    let stopRequested = false;
    let timeoutTimer = null;
    let graceTimer = null;

    const forceStop = () => {
      // Arm escalation before SIGTERM. The shell can die and emit close while a
      // descendant ignores TERM; the timer must already exist for that close to clear.
      if (!graceTimer) {
        graceTimer = setTimeout(() => {
          if (settled) return;
          killGroup(child, 'SIGKILL');
        }, KILL_GRACE_MS);
      }
      killGroup(child, 'SIGTERM');
    };

    const finish = () => {
      if (settled) return;
      settled = true;
      // Closure in a stopped, error, or timeout state is not group death. Kill any
      // remaining member before dropping escalation, or a TERM-ignoring descendant leaks.
      if (stopRequested || timedOut || overflow || spawnError) killGroup(child, 'SIGKILL');
      clearTimeout(timeoutTimer);
      clearTimeout(graceTimer);
      timeoutTimer = null;
      graceTimer = null;
      stdout.end();
      stderr.end();
      onSettled(child);
      if (stopRequested) {
        resolve({ aborted: true });
        return;
      }
      const errored = Boolean(timedOut || overflow || spawnError);
      const status = errored ? null : closeCode;
      const state = status === 0 ? 'passed' : errored ? 'error' : 'failed';
      resolve({
        state,
        command,
        exit_code: status,
        log_tail: `${stdout.text}${stderr.text}`.slice(-tailChars),
        head_sha: safeHead(readHead),
        timed_out: timedOut,
        started_at: started / 1000,
        finished_at: Date.now() / 1000,
      });
    };

    const onData = (tail, chunk) => {
      tail.push(chunk);
      if (!overflow && tail.bytes > maxBuffer) {
        overflow = true;
        forceStop();
      }
    };

    timeoutTimer = setTimeout(() => {
      if (settled) return;
      timedOut = true;
      forceStop();
    }, timeoutMs);

    abort = () => {
      if (settled || stopRequested) return;
      stopRequested = true;
      forceStop();
    };

    child.stdout.on('data', (chunk) => onData(stdout, chunk));
    child.stderr.on('data', (chunk) => onData(stderr, chunk));
    child.on('error', (error) => {
      spawnError = error;
      finish();
    });
    child.on('close', (code) => {
      closeCode = code;
      finish();
    });
  });
  promise.abort = () => abort();
  return promise;
}

function safeHead(readHead) {
  try {
    return readHead() || '';
  } catch {
    return '';
  }
}
