import type { TelemetrySeries } from "@/lib/api/analytics";
import { currentLocale } from "@/lib/locale";

export type StateInterval = TelemetrySeries["state"][number];
export type PrinterState = StateInterval["state"];
export type KnownState = NonNullable<PrinterState>;

export const STATES = ["printing", "paused", "idle", "offline"] as const;

export interface Segment {
  state: PrinterState;
  startsAt: number;
  endsAt: number;
}

/** Fleet history arrives in time order. Include uncovered time so a missing
 * sample never extends the preceding printer state. */
export function stateTimeline(intervals: readonly StateInterval[], from: number, to: number) {
  const segments: Segment[] = [];
  let cursor = from;
  function append(state: PrinterState, end: number) {
    if (end <= cursor) return;
    const previous = segments.at(-1);
    if (previous && previous.state === state) previous.endsAt = end;
    else segments.push({ state, startsAt: cursor, endsAt: end });
    cursor = end;
  }
  for (const interval of intervals) {
    append(null, Math.min(to, Date.parse(interval.starts_at)));
    append(interval.state, Math.min(to, Date.parse(interval.ends_at)));
  }
  append(null, to);
  return segments;
}

/** Seconds spent in each printer state. */
export interface StateSeconds {
  printing: number;
  idle: number;
  paused: number;
  offline: number;
}

export function emptyStateSeconds(): StateSeconds {
  return { printing: 0, idle: 0, paused: 0, offline: 0 };
}

/** Seconds a printer spent in each state inside the period. */
export function stateSeconds(intervals: readonly StateInterval[], from: number, to: number) {
  const seconds = emptyStateSeconds();
  for (const interval of intervals) {
    if (interval.state === null) continue;
    const start = Math.max(from, Date.parse(interval.starts_at));
    const end = Math.min(to, Date.parse(interval.ends_at));
    if (end > start) seconds[interval.state] += (end - start) / 1000;
  }
  return seconds;
}

/** "3 h 20 min" in the reader's language, down to whole minutes. */
export function duration(seconds: number) {
  const locale = currentLocale();
  const minutes = Math.round(seconds / 60);
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  const unit = (value: number, kind: "hour" | "minute") =>
    new Intl.NumberFormat(locale, { style: "unit", unit: kind, unitDisplay: "short" }).format(
      value,
    );
  if (hours >= 48) {
    const days = Math.floor(hours / 24);
    const leftover = hours % 24;
    const day = new Intl.NumberFormat(locale, {
      style: "unit",
      unit: "day",
      unitDisplay: "short",
    }).format(days);
    return leftover === 0 ? day : `${day} ${unit(leftover, "hour")}`;
  }
  if (hours === 0) return unit(rest, "minute");
  return rest === 0 ? unit(hours, "hour") : `${unit(hours, "hour")} ${unit(rest, "minute")}`;
}
