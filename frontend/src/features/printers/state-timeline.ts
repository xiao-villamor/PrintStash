/**
 * One palette and layout for a printer's states over time, shared by Fleet
 * analytics and a printer's Telemetry tab so the two read the same way.
 */
import type { TelemetrySeries } from "@/lib/api/analytics";
import { currentLocale } from "@/lib/locale";

export type StateInterval = TelemetrySeries["state"][number];
export type PrinterState = StateInterval["state"];
export type KnownState = NonNullable<PrinterState>;

// Printing is the one strong colour; paused is a status; idle and offline
// recede so a short print still stands out against a long idle day.
export const STATE_COLOR = {
  printing: "bg-chart-blue",
  paused: "bg-chart-amber",
  idle: "bg-state-idle",
  offline: "bg-state-offline",
} satisfies Record<KnownState, string>;
export const STATES = ["printing", "paused", "idle", "offline"] as const;

interface Segment {
  /** Start and width as fractions of the period. */
  left: number;
  width: number;
  state: PrinterState;
  startsAt: number;
  endsAt: number;
}

/** Merge adjacent equal states and clip them to the period. */
export function stateTimeline(intervals: readonly StateInterval[], from: number, to: number) {
  const segments: Segment[] = [];
  for (const interval of intervals) {
    const startsAt = Math.max(from, Date.parse(interval.starts_at));
    const endsAt = Math.min(to, Date.parse(interval.ends_at));
    if (endsAt <= startsAt) continue;
    const previous = segments.at(-1);
    if (previous && previous.endsAt === startsAt && previous.state === interval.state) {
      previous.endsAt = endsAt;
      previous.width = (endsAt - previous.startsAt) / (to - from);
    } else {
      segments.push({
        left: (startsAt - from) / (to - from),
        width: (endsAt - startsAt) / (to - from),
        state: interval.state,
        startsAt,
        endsAt,
      });
    }
  }
  // Prints and pauses draw last so a short one is never hidden by idle time.
  const rank = (state: PrinterState) => (state === "printing" || state === "paused" ? 1 : 0);
  return segments.sort((a, b) => rank(a.state) - rank(b.state));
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
