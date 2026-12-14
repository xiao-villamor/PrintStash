import type { BusinessMetricRow } from "@/lib/api/analytics";
import type { StatsPeriod } from "@/lib/api";

export interface Window {
  from: Date;
  to: Date;
  days: string[];
}

export interface OverviewWindows {
  current: Window;
  /** The window just before, of the same length. */
  previous: Window;
}

const PERIOD_DAYS = {
  "7d": 7,
  "30d": 30,
  "90d": 90,
  "1y": 365,
} satisfies Record<Exclude<StatsPeriod, "all">, number>;

function localDay(date: Date) {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function window(endExclusive: Date, days: number): Window {
  const from = new Date(endExclusive);
  from.setDate(from.getDate() - days);
  return {
    from,
    to: endExclusive,
    days: Array.from({ length: days }, (_, index) => {
      const day = new Date(from);
      day.setDate(day.getDate() + index);
      return localDay(day);
    }),
  };
}

/**
 * Whole local days ending with today, and the same number of days before them.
 * Series compare day by day, so both windows hold exactly `days` buckets. All
 * history has no window to compare with.
 */
export function overviewWindows(period: StatsPeriod, now: Date): OverviewWindows | null {
  if (period === "all") return null;
  const days = PERIOD_DAYS[period];
  const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  const current = window(tomorrow, days);
  return { current, previous: window(current.from, days) };
}

export interface OutcomeDay {
  day: string;
  completed: number;
  failed: number;
  cancelled: number;
}

function measured(row: BusinessMetricRow, name: string) {
  const value = row.values[name];
  return value && "value" in value ? (value.value ?? 0) : 0;
}

/** Outcomes per day of the window; a day without prints counts zero. */
export function outcomeDays(rows: BusinessMetricRow[], window: Window): OutcomeDay[] {
  const byDay = new Map(rows.map((row) => [row.keys.bucket, row]));
  return window.days.map((day) => {
    const row = byDay.get(day);
    return {
      day,
      completed: row ? measured(row, "completed") : 0,
      failed: row ? measured(row, "failed") : 0,
      cancelled: row ? measured(row, "cancelled") : 0,
    };
  });
}

/** Sum one measurement over every bucket the series returned. */
function aggregate(rows: BusinessMetricRow[], name: string) {
  let sum = 0;
  let known = 0;
  for (const row of rows) {
    const value = row.values[name];
    if (value && "value" in value && value.value !== null) {
      sum += value.value;
      known += value.n;
    }
  }
  return { sum: known ? sum : null, known };
}

export function total(rows: BusinessMetricRow[], name: string): number | null {
  return aggregate(rows, name).sum;
}

/** Only completed prints with a recorded cost contribute to either side. */
export function filamentCosts(rows: BusinessMetricRow[]) {
  const { sum, known } = aggregate(rows, "total_cost");
  return { total: sum, perPrint: sum === null ? null : sum / known };
}

export function successRate(days: OutcomeDay[]): number | null {
  const completed = days.reduce((sum, day) => sum + day.completed, 0);
  const decided = completed + days.reduce((sum, day) => sum + day.failed, 0);
  return decided ? completed / decided : null;
}

export type Trend = "up" | "down" | "flat";

export interface Change {
  /** Relative change, or a percentage-point difference for rates. */
  amount: number;
  unit: "percent" | "points";
  trend: Trend;
}

const FLAT_PERCENT = 0.5;

/** Relative change against the previous window; none without a base to compare. */
export function relativeChange(current: number | null, previous: number | null): Change | null {
  if (current === null || previous === null || previous === 0) return null;
  const amount = ((current - previous) / previous) * 100;
  return {
    amount,
    unit: "percent",
    trend: Math.abs(amount) < FLAT_PERCENT ? "flat" : amount > 0 ? "up" : "down",
  };
}

export function pointChange(current: number | null, previous: number | null): Change | null {
  if (current === null || previous === null) return null;
  const amount = (current - previous) * 100;
  return {
    amount,
    unit: "points",
    trend: Math.abs(amount) < 0.05 ? "flat" : amount > 0 ? "up" : "down",
  };
}

export interface PrinterSummary {
  id: number | null;
  name: string;
  completed: number;
  failed: number;
  cancelled: number;
  costPerPrint: number | null;
  /** Daily success rate on days with a completed or failed print. */
  daily: (number | null)[];
  rate: number | null;
}

/** Group the daily per-printer totals into one row per printer, busiest first. */
export function printerSummaries(rows: BusinessMetricRow[], window: Window): PrinterSummary[] {
  const printers = new Map<
    string,
    { id: number | null; name: string; rows: BusinessMetricRow[] }
  >();
  for (const row of rows) {
    const id = row.keys.printer_id ?? null;
    const key = String(id);
    const entry = printers.get(key) ?? { id, name: row.keys.printer_name ?? "", rows: [] };
    entry.rows.push(row);
    printers.set(key, entry);
  }
  return [...printers.values()]
    .map(({ id, name, rows: printerRows }) => {
      const days = outcomeDays(printerRows, window);
      const completed = days.reduce((sum, day) => sum + day.completed, 0);
      const failed = days.reduce((sum, day) => sum + day.failed, 0);
      return {
        id,
        name,
        completed,
        failed,
        cancelled: days.reduce((sum, day) => sum + day.cancelled, 0),
        costPerPrint: filamentCosts(printerRows).perPrint,
        rate: successRate(days),
        daily: days.map((day) =>
          day.completed + day.failed ? day.completed / (day.completed + day.failed) : null,
        ),
      };
    })
    .sort((left, right) => right.completed + right.failed - (left.completed + left.failed));
}
