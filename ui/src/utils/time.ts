/**
 * Timezone for all date/time display.
 * Change this constant to your local IANA timezone name (e.g. "America/Chicago").
 */
const TZ = "America/New_York";

/**
 * The API returns naive UTC timestamps without a 'Z' suffix (e.g. "2026-02-22T15:30:00").
 * JavaScript treats those as local time, not UTC. Appending 'Z' forces UTC interpretation
 * so the timezone conversion to TZ is correct.
 */
export function toUtcDate(ts: string): Date {
  return new Date(ts.endsWith("Z") || ts.includes("+") ? ts : ts + "Z");
}

export function formatDateTime(ts: string | null | undefined): string {
  if (!ts) return "—";
  return toUtcDate(ts).toLocaleString("en-US", { timeZone: TZ });
}

export function formatDate(ts: string | null | undefined): string {
  if (!ts) return "—";
  return toUtcDate(ts).toLocaleDateString("en-US", { timeZone: TZ });
}

export function formatTime(ts: string | null | undefined): string {
  if (!ts) return "—";
  return toUtcDate(ts).toLocaleTimeString("en-US", { timeZone: TZ });
}

/** "2:32 PM" today, or "Dec 31, 2:32 PM" on any other day. */
export function formatShortTime(ts: string | null | undefined, now = Date.now()): string {
  if (!ts) return "—";
  const date = toUtcDate(ts);
  const day = (d: Date) => d.toLocaleDateString("en-US", { timeZone: TZ });
  const time = date.toLocaleTimeString("en-US", { timeZone: TZ, hour: "numeric", minute: "2-digit" });
  if (day(date) === day(new Date(now))) return time;
  return `${date.toLocaleDateString("en-US", { timeZone: TZ, month: "short", day: "numeric" })}, ${time}`;
}

export function formatAgo(seconds: number | null): string {
  if (seconds == null) return "never";
  if (seconds < 60) return `${Math.max(0, Math.floor(seconds))} s ago`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  return `${Math.floor(seconds / 86400)} d ago`;
}

export { TZ };
