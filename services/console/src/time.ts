/** Clock fields after the date. "seconds" keeps HH:mm:ss; "minutes" stops at HH:mm. */
type Precision = "minutes" | "seconds";

/** "auto" uses `ts < 1e12 ? ts * 1000 : ts`. "seconds" always ×1000. "millis" does not scale. */
type Unit = "auto" | "seconds" | "millis";

interface Clock {
  year: number;
  month: number;
  day: number;
  hours: number;
  minutes: number;
  seconds: number;
}

interface FullOptions {
  /** Default "auto". "millis" keeps the number as milliseconds. */
  unit?: "auto" | "millis";
}

interface ShortOptions {
  /** Default "minutes" (MM-DD HH:mm). "seconds" keeps the seconds field. */
  precision?: Precision;
  /** 0 uses the placeholder, matching `if (!value)`. Default false formats 0. */
  blankZero?: boolean;
  /** Default "auto". "seconds" always multiplies by 1000. */
  unit?: "auto" | "seconds";
}

interface UnixFullOptions {
  /** Default "seconds" (YYYY-MM-DD HH:mm:ss). "minutes" drops the seconds. */
  precision?: Precision;
  /** Default false: values <= 0 use the placeholder. True still formats them. */
  allowNonPositive?: boolean;
  /** Default "seconds". "auto" uses the 1e12 seconds/milliseconds threshold. */
  unit?: "auto" | "seconds";
}

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

function toMillis(ts: number, unit: Unit): number {
  if (unit === "seconds") return ts * 1000;
  if (unit === "millis") return ts;
  return ts < 1e12 ? ts * 1000 : ts;
}

function clockFrom(ms: number): Clock | null {
  const date = new Date(ms);
  if (Number.isNaN(date.getTime())) return null;
  return {
    year: date.getFullYear(),
    month: date.getMonth() + 1,
    day: date.getDate(),
    hours: date.getHours(),
    minutes: date.getMinutes(),
    seconds: date.getSeconds(),
  };
}

function dateTime(clock: Clock, withYear: boolean, precision: Precision): string {
  const month = pad(clock.month);
  const day = pad(clock.day);
  const hours = pad(clock.hours);
  const minutes = pad(clock.minutes);
  const date = withYear ? `${clock.year}-${month}-${day}` : `${month}-${day}`;
  const time =
    precision === "seconds" ? `${hours}:${minutes}:${pad(clock.seconds)}` : `${hours}:${minutes}`;
  return `${date} ${time}`;
}

function formatAt(
  ts: number | null | undefined,
  placeholder: string,
  unit: Unit,
  withYear: boolean,
  precision: Precision,
  rejectNonPositive: boolean,
): string {
  if (ts == null || !Number.isFinite(ts)) return placeholder;
  if (rejectNonPositive && ts <= 0) return placeholder;
  const clock = clockFrom(toMillis(ts, unit));
  if (clock == null) return placeholder;
  return dateTime(clock, withYear, precision);
}

/** 完整时间戳 "YYYY-MM-DD HH:mm:ss"。ts 可为秒或毫秒；null/NaN → placeholder。 */
export function formatFull(
  ts: number | null | undefined,
  placeholder = "—",
  options?: FullOptions,
): string {
  return formatAt(ts, placeholder, options?.unit ?? "auto", true, "seconds", false);
}

/**
 * 短时间戳 "MM-DD HH:mm"。ts 可为秒或毫秒；null/NaN → placeholder。
 * 默认不把 0 当成空值。precision 默认 "minutes"。
 */
export function formatShort(
  ts: number | null | undefined,
  placeholder = "—",
  options?: ShortOptions,
): string {
  if (options?.blankZero && !ts) return placeholder;
  return formatAt(
    ts,
    placeholder,
    options?.unit ?? "auto",
    false,
    options?.precision ?? "minutes",
    false,
  );
}

/** 只接受 unix 秒的完整时间戳（<=0 或 null → placeholder）。 */
export function formatUnixFull(
  seconds: number | null | undefined,
  placeholder = "—",
  options?: UnixFullOptions,
): string {
  return formatAt(
    seconds,
    placeholder,
    options?.unit ?? "seconds",
    true,
    options?.precision ?? "seconds",
    !(options?.allowNonPositive ?? false),
  );
}

/** 粗略耗时："不到 1 分钟" / "N 分钟" / "N 小时" / "N 天"。 */
export function formatElapsed(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 60) return "不到 1 分钟";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时`;
  return `${Math.floor(seconds / 86400)} 天`;
}
