import { readFileSync, writeFileSync } from 'node:fs';

// Frames that must survive a broken socket. They stay here until the control plane acks
// them; reconnects replay the file. Duplicate delivery is safe because the control plane
// treats a result/steer for a terminal dispatch as late and acks it.
export class PendingFrames {
  constructor(path) {
    this.path = path;
    this.items = [];
    try {
      const parsed = JSON.parse(readFileSync(path, 'utf8'));
      if (Array.isArray(parsed)) {
        this.items = parsed.filter(
          (item) => item && typeof item.id === 'string' && item.frame && typeof item.frame === 'object',
        );
      }
    } catch {
      this.items = [];
    }
  }

  add(id, frame) {
    if (!id || !frame) return;
    const existing = this.items.find((item) => item.id === id);
    if (existing) {
      existing.frame = frame;
    } else {
      this.items.push({ id, frame });
    }
    this._save();
  }

  ack(id) {
    const next = this.items.filter((item) => item.id !== id);
    if (next.length !== this.items.length) {
      this.items = next;
      this._save();
    }
  }

  all() {
    return this.items.map((item) => item.frame);
  }

  hasPrefix(prefix) {
    return this.items.some((item) => item.id.startsWith(prefix));
  }

  _save() {
    writeFileSync(this.path, JSON.stringify(this.items, null, 2));
  }
}
