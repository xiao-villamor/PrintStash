/**
 * The time range every Statistics tab reads: a ready-made range resolved
 * against today, or custom whole local days. It lives in the page URL as
 * `range`, plus `from` and `to` (both inclusive days) for a custom range,
 * so a link opens the same range and the tabs never disagree.
 */
import type { StatsPeriod, StatsWindow } from "@/lib/api/statistics";
import { addDays, isDayKey, parseDay, startOfDay } from "@/lib/calendar-days";

export const STATS_PRESETS = [
  "7d",
  "30d",
  "90d",
  "1y",
  "thisMonth",
  "lastMonth",
  "thisQuarter",
  "thisYear",
  "all",
] as const;
export type StatsPreset = (typeof STATS_PRESETS)[number];

export type StatsRange =
  | { kind: "preset"; preset: StatsPreset }
  | { kind: "custom"; start: string; through: string };

const DEFAULT_PRESET = "30d" satisfies StatsPreset;
export const DEFAULT_STATS_RANGE: StatsRange = { kind: "preset", preset: DEFAULT_PRESET };

/** Presets the server reads as a rolling period of its own, ending now. */
const ROLLING_PERIODS = ["7d", "30d", "90d", "1y", "all"] as const satisfies readonly StatsPeriod[];
type RollingPeriod = (typeof ROLLING_PERIODS)[number];

const ROLLING_DAYS = { "7d": 7, "30d": 30, "90d": 90, "1y": 365 } as const;

/** The range a Statistics URL names; anything unreadable opens the default. */
export function readStatsRange(params: URLSearchParams): StatsRange {
  const range = params.get("range");
  if (range === "custom") {
    const start = params.get("from") ?? "";
    const through = params.get("to") ?? "";
    return isDayKey(start) && isDayKey(through) && start <= through
      ? { kind: "custom", start, through }
      : DEFAULT_STATS_RANGE;
  }
  const preset = STATS_PRESETS.find((item) => item === range);
  return preset ? { kind: "preset", preset } : DEFAULT_STATS_RANGE;
}

/**
 * Older report bookmarks paired `from` with `through`. Statistics also uses
 * `from` for custom ranges, so reserve that pair before editing either range.
 */
export function reportStartDay(params: URLSearchParams) {
  return params.get("reportFrom") ?? (params.has("through") ? params.get("from") : null);
}

/** `params` with `range` in place of whatever range they named. */
export function writeStatsRange(params: URLSearchParams, range: StatsRange) {
  const next = new URLSearchParams(params);
  const reportStart = reportStartDay(params);
  if (reportStart !== null) next.set("reportFrom", reportStart);
  next.delete("from");
  next.delete("to");
  if (range.kind === "custom") {
    next.set("range", "custom");
    next.set("from", range.start);
    next.set("to", range.through);
  } else if (range.preset === DEFAULT_PRESET) next.delete("range");
  else next.set("range", range.preset);
  return next;
}

/** A stable identity for query keys. */
export function statsRangeKey(range: StatsRange) {
  return range.kind === "custom" ? `${range.start}..${range.through}` : range.preset;
}

function rollingPeriod(range: StatsRange): RollingPeriod | null {
  if (range.kind === "custom") return null;
  return ROLLING_PERIODS.find((period) => period === range.preset) ?? null;
}

/**
 * The first and last local day the range covers on the day of `now`, both
 * inclusive; null for all history, which has no first day.
 */
export function statsRangeDays(
  range: StatsRange,
  now: Date,
): { start: Date; through: Date } | null {
  if (range.kind === "custom")
    return { start: parseDay(range.start), through: parseDay(range.through) };
  const today = startOfDay(now);
  const year = today.getFullYear();
  const month = today.getMonth();
  switch (range.preset) {
    case "7d":
    case "30d":
    case "90d":
    case "1y":
      return { start: addDays(today, 1 - ROLLING_DAYS[range.preset]), through: today };
    case "thisMonth":
      return { start: new Date(year, month, 1), through: today };
    case "lastMonth":
      return { start: new Date(year, month - 1, 1), through: new Date(year, month, 0) };
    case "thisQuarter":
      return { start: new Date(year, Math.floor(month / 3) * 3, 1), through: today };
    case "thisYear":
      return { start: new Date(year, 0, 1), through: today };
    case "all":
      return null;
  }
}

/** The range as instants: `from` inclusive, `to` exclusive; null for all history. */
export function statsRangeBounds(range: StatsRange, now: Date): { from: Date; to: Date } | null {
  const days = statsRangeDays(range, now);
  return days && { from: days.start, to: addDays(days.through, 1) };
}

/**
 * What the server reads for the range: a rolling preset as the server's own
 * period, ending when it reads; any other range as its local-day bounds.
 */
export function statsWindow(range: StatsRange, now: Date): StatsWindow {
  const period = rollingPeriod(range);
  if (period) return { period };
  const bounds = statsRangeBounds(range, now);
  if (!bounds) throw new Error(`Statistics range ${statsRangeKey(range)} has no bounds`);
  return { from: bounds.from.toISOString(), to: bounds.to.toISOString() };
}
