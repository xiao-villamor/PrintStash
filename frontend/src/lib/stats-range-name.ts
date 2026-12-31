import { parseDay } from "@/lib/calendar-days";
import { currentLocale, uiText } from "@/lib/locale";
import type { StatsPreset, StatsRange } from "@/lib/stats-range";

/** Each preset's name and its group: rolling ranges, calendar ones, then everything. */
export const STATS_RANGE_NAMES = {
  "7d": { label: "stats.range.7d", group: "rolling" },
  "30d": { label: "stats.range.30d", group: "rolling" },
  "90d": { label: "stats.range.90d", group: "rolling" },
  "1y": { label: "stats.range.1y", group: "rolling" },
  thisMonth: { label: "stats.range.thisMonth", group: "calendar" },
  lastMonth: { label: "stats.range.lastMonth", group: "calendar" },
  thisQuarter: { label: "stats.range.thisQuarter", group: "calendar" },
  thisYear: { label: "stats.range.thisYear", group: "calendar" },
  all: { label: "stats.range.all", group: "all" },
} as const satisfies Record<StatsPreset, { label: string; group: string }>;

export function statsRangeName(range: StatsRange) {
  if (range.kind === "preset") return uiText(STATS_RANGE_NAMES[range.preset].label);
  const day = new Intl.DateTimeFormat(currentLocale(), { dateStyle: "medium" });
  return uiText("stats.range.dates", {
    start: day.format(parseDay(range.start)),
    end: day.format(parseDay(range.through)),
  });
}
