import { renameSync, writeFileSync } from 'node:fs';

// Both files have one writer. A restart sees the previous or the complete new JSON.
export function writeStateFile(path, value) {
  const temp = `${path}.tmp`;
  writeFileSync(temp, JSON.stringify(value, null, 2));
  renameSync(temp, path);
}
