import type { RunStatus } from "./types";

const locale = "en-US";

export const number = (value: number) => new Intl.NumberFormat(locale).format(value);
export const compact = (value: number) => new Intl.NumberFormat(locale, { notation: "compact", maximumFractionDigits: 1 }).format(value);
export const dateTime = (value: string) =>
  new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(new Date(value));
export const day = (value: string) => new Intl.DateTimeFormat(locale, { day: "numeric", month: "short", timeZone: "UTC" }).format(new Date(value));
export const size = (bytes: number) =>
  bytes < 1024 * 1024 ? `${number(Math.max(1, Math.round(bytes / 1024)))} KB` : `${number(Math.round(bytes / 1024 / 102.4) / 10)} MB`;

export function when(value: string, now = Date.now()): string {
  const days = Math.round((startOfDay(now) - startOfDay(new Date(value).getTime())) / 86_400_000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  return days < 7 ? "This week" : "Older";
}
function startOfDay(ms: number): number {
  return Date.parse(new Intl.DateTimeFormat("en-CA").format(ms));
}

export function countdown(ms: number): string {
  const s = Math.max(0, Math.ceil(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

export const STATUS: Record<RunStatus, string> = {
  queued: "Queued", running: "Running", interrupted: "Waiting for approval", succeeded: "Completed",
  failed: "Failed", cancelled: "Stopped", expired: "Expired",
};
