import { addDays, dayKey, parseDay } from "@/lib/calendar-days";
import { currentLocale, uiText } from "@/lib/locale";

export type BucketStyle = "short" | "long";

export function dayLabel(day: string, style: BucketStyle) {
  return new Intl.DateTimeFormat(currentLocale(), {
    month: "short",
    day: "numeric",
    ...(style === "long" && { weekday: "short" }),
  }).format(new Date(`${day}T00:00:00`));
}

/** Labels for calendar buckets: a day, the week starting on a day, or a month. */
export function bucketFormatter(step: BucketStep) {
  return (bucket: string, style: BucketStyle) => {
    const date = new Date(`${bucket}T00:00:00`);
    if (step === "month") {
      return new Intl.DateTimeFormat(currentLocale(), {
        month: style === "long" ? "long" : "short",
        year: "numeric",
      }).format(date);
    }
    const day = new Intl.DateTimeFormat(currentLocale(), {
      month: "short",
      day: "numeric",
      ...(style === "long" && step === "day" && { weekday: "short", year: "numeric" }),
    }).format(date);
    return step === "week" && style === "long" ? uiText("stats.weekOf", { date: day }) : day;
  };
}

/** One bucket of a trend: this window's reading and, when compared, the previous window's. */
export interface TrendPoint {
  day: string;
  /** Null where the bucket has nothing to measure, such as a rate without prints. */
  current: number | null;
  /** The same position in the previous window; absent without one. */
  previous?: number | null;
}

export type BucketStep = "day" | "week" | "month";

/** Whether the bucket starting on `bucket` is still running at `now`, so its total is partial. */
export function bucketHoldsNow(bucket: string, step: BucketStep, now: Date) {
  const start = new Date(`${bucket}T00:00:00`);
  if (!Number.isFinite(start.getTime())) return false;
  const end = new Date(start);
  if (step === "day") end.setDate(end.getDate() + 1);
  else if (step === "week") end.setDate(end.getDate() + 7);
  else end.setMonth(end.getMonth() + 1);
  return start <= now && now < end;
}

/** A point as drawn: the settled line, and the running bucket's dashed stretch. */
export interface DrawnPoint extends TrendPoint {
  settled: number | null;
  running: number | null;
  /** The bucket is still running, so its total is only what has happened so far. */
  partial: boolean;
}

/**
 * The line stops at the last settled bucket; a still running bucket joins it
 * with a dashed stretch, so a day in progress never reads as a fall.
 */
export function drawn(points: readonly TrendPoint[], step: BucketStep, now: Date): DrawnPoint[] {
  const last = points.length - 1;
  const running = last > 0 && bucketHoldsNow(points[last]?.day ?? "", step, now);
  return points.map((point, index) => ({
    ...point,
    settled: running && index === last ? null : point.current,
    running: running && index >= last - 1 ? point.current : null,
    partial: running && index === last,
  }));
}

/**
 * Every bucket of a range in date order, recorded or not, so an empty day
 * keeps its place on the axis. All history runs between its recorded ends.
 * `weekStart` counts from Monday, as the catalog's weeks do.
 */
export function calendarBuckets(
  range: { start: Date; through: Date } | null,
  step: BucketStep,
  weekStart: number,
  recorded: readonly string[],
): string[] {
  const known = [...new Set(recorded)].sort((a, b) => a.localeCompare(b));
  const start = range?.start ?? (known[0] ? parseDay(known[0]) : null);
  const last = known.at(-1);
  const through = range?.through ?? (last ? parseDay(last) : null);
  if (!start || !through) return [];
  const buckets = new Set(known);
  let at =
    step === "month"
      ? new Date(start.getFullYear(), start.getMonth(), 1)
      : step === "week"
        ? addDays(start, -((((start.getDay() + 6) % 7) - weekStart + 7) % 7))
        : start;
  while (at <= through) {
    buckets.add(dayKey(at));
    at =
      step === "month"
        ? new Date(at.getFullYear(), at.getMonth() + 1, 1)
        : addDays(at, step === "week" ? 7 : 1);
  }
  return [...buckets].sort((a, b) => a.localeCompare(b));
}
