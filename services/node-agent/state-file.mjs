import { randomUUID } from 'node:crypto';
import { renameSync, unlinkSync, writeFileSync } from 'node:fs';

// Both files have one writer. A restart sees the previous or the complete new JSON.
// Windows refuses to rename over a destination another process currently has open
// (EPERM/EBUSY), so use a unique temporary file and retry briefly.
export function writeStateFile(path, value) {
  const temp = `${path}.${process.pid}.${randomUUID()}.tmp`;
  writeFileSync(temp, JSON.stringify(value, null, 2));
  for (let attempt = 0; ; attempt += 1) {
    try {
      renameSync(temp, path);
      return;
    } catch (error) {
      const retryable =
        process.platform === 'win32' &&
        ['EPERM', 'EBUSY', 'EACCES'].includes(error?.code) &&
        attempt < 20;
      if (!retryable) {
        try {
          unlinkSync(temp);
        } catch {
          /* already gone */
        }
        throw error;
      }
      const until = Date.now() + 5;
      while (Date.now() < until) {
        /* short synchronous backoff; the reader closes in milliseconds */
      }
    }
  }
}
