/** "auto" uses `ts < 1e12 ? ts * 1000 : ts`. "seconds" always ×1000. */
type Unit = "auto" | "seconds";

interface ShortOptions {
  /** True uses the placeholder for 0, matching `if (!value)`. Default false formats 0. */
  blankZero?: boolean;
  /** Default "auto". "seconds" always multiplies by 1000. */
  unit?: Unit;
}

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

function toMillis(ts: number, unit: Unit): number {
  if (unit === "seconds") return ts * 1000;
  return ts < 1e12 ? ts * 1000 : ts;
}

/** 短时间戳 "MM-DD HH:mm"。ts 可为秒或毫秒；null/NaN → placeholder。 */
export function formatShort(
  ts: number | null | undefined,
  placeholder = "—",
  options?: ShortOptions,
): string {
  if (ts == null || !Number.isFinite(ts)) return placeholder;
  if (options?.blankZero && !ts) return placeholder;
  const date = new Date(toMillis(ts, options?.unit ?? "auto"));
  if (Number.isNaN(date.getTime())) return placeholder;
  const time = `${pad(date.getHours())}:${pad(date.getMinutes())}`;
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${time}`;
}
