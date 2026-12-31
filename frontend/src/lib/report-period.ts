import { COST_REPORT_MAX_DAYS, type ReportCut, type ReportFilters } from "@/lib/api/cost-reports";
import type { CostReportMetric } from "@/lib/api/dashboards";
import { addDays, dayKey, isDayKey, parseDay } from "@/lib/calendar-days";
import {
  readStatsRange,
  reportStartDay,
  statsRangeDays,
  writeStatsRange,
  type StatsRange,
} from "@/lib/stats-range";

const DAY_MS = 86_400_000;
const WINDOW_PARAMS = ["reportStart", "reportEnd", "reportZone", "reportAsOf"] as const;

export interface ReportWindow {
  filters: ReportFilters;
  asOf: string | null;
}

const METRIC_VIEWS = {
  attempt_energy: "attemptEnergy",
  manufacturing: "manufacturing",
  loss: "losses",
  delivery: "deliveredCost",
  period_expenses: "periodExpenses",
} as const satisfies Record<CostReportMetric, string>;

function isInstant(value: string | null): value is string {
  return value !== null && Number.isFinite(Date.parse(value));
}

function isTimeZone(value: string | null): value is string {
  if (!value) return false;
  try {
    new Intl.DateTimeFormat("en", { timeZone: value });
    return true;
  } catch {
    return false;
  }
}

/** The exact window an address names, or null when it names whole days or none. */
export function readReportWindow(params: URLSearchParams): ReportWindow | null {
  const [start, end, timezone, asOf] = WINDOW_PARAMS.map((name) => params.get(name));
  const currency = params.get("currency");
  if (!isInstant(start) || !isInstant(end) || !isTimeZone(timezone)) return null;
  if (currency === null || !/^[A-Z]{3}$/.test(currency)) return null;
  if (Date.parse(start) >= Date.parse(end)) return null;
  return { filters: { start, end, timezone, currency }, asOf: isInstant(asOf) ? asOf : null };
}

export function clearReportWindow(params: URLSearchParams) {
  const next = new URLSearchParams(params);
  for (const name of WINDOW_PARAMS) next.delete(name);
  return next;
}

/** The report behind a figure: its instants, zone, currency and indicator. */
export function costReportHref(metric: CostReportMetric, cut: ReportCut) {
  const params = new URLSearchParams({
    tab: "costs",
    view: "reports",
    report: "trends",
    reportMetric: METRIC_VIEWS[metric],
    reportStart: cut.start,
    reportEnd: cut.end,
    reportZone: cut.timezone,
    reportAsOf: cut.as_of,
    currency: cut.currency,
  });
  return `/statistics?${params}`;
}

/** Two instants with their hours, in the zone they were read in. */
export function instantRange({ start, end, timezone }: ReportFilters, locale: string) {
  try {
    return new Intl.DateTimeFormat(locale, {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: timezone,
    }).formatRange(new Date(start), new Date(end));
  } catch {
    return `${start} – ${end}`;
  }
}

/** How many calendar dates run from `start` to `through`, both included. */
export function calendarDays(start: string, through: string) {
  const day = (value: string) => {
    const [year, month, date] = value.split("-").map(Number);
    return Date.UTC(year, month - 1, date);
  };
  return Math.round((day(through) - day(start)) / DAY_MS) + 1;
}

/** The first date a report that ends on `through` can start on. */
export function firstReportDay(through: string) {
  return dayKey(addDays(parseDay(through), 1 - COST_REPORT_MAX_DAYS));
}

interface ReportDays {
  start: string;
  through: string;
}

/** The days a Statistics range gives a report; null when a report cannot cover them. */
export function reportDaysOf(range: StatsRange, now: Date): ReportDays | null {
  const span = statsRangeDays(range, now);
  if (!span) return null;
  const days = { start: dayKey(span.start), through: dayKey(span.through) };
  return calendarDays(days.start, days.through) <= COST_REPORT_MAX_DAYS ? days : null;
}

/** The days the address sets for the report alone, apart from the Statistics range. */
export function ownReportDays(params: URLSearchParams) {
  const start = reportStartDay(params);
  const through = params.get("through");
  return start === null && through === null ? null : { start, through };
}

function withoutReportDays(params: URLSearchParams) {
  const next = new URLSearchParams(params);
  if (reportStartDay(params) !== null && params.get("range") !== "custom") next.delete("from");
  next.delete("reportFrom");
  next.delete("through");
  return next;
}

/** Costs opens on the range Statistics shows; an exact window stays as it was. */
export function enterReport(params: URLSearchParams) {
  return readReportWindow(params) ? new URLSearchParams(params) : withoutReportDays(params);
}

/** The other tabs open on the days the report showed. */
export function leaveReport(params: URLSearchParams) {
  const own = ownReportDays(params);
  if (readReportWindow(params) || !own) return new URLSearchParams(params);
  const { start, through } = own;
  const next = withoutReportDays(params);
  if (start === null || through === null || !isDayKey(start) || !isDayKey(through)) return next;
  if (start > through) return next;
  return writeStatsRange(next, { kind: "custom", start, through });
}

/** The Statistics range a report could not cover, while the report shows other days. */
export function uncoveredRange(params: URLSearchParams, now: Date): StatsRange | null {
  if (readReportWindow(params) || ownReportDays(params)) return null;
  const range = readStatsRange(params);
  return reportDaysOf(range, now) ? null : range;
}
