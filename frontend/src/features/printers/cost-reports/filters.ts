import { COST_REPORT_MAX_DAYS, type ReportFilters } from "@/lib/api/cost-reports";

export interface ReportDraft {
  start: string;
  through: string;
  currency: string;
}

const DAY_MS = 86_400_000;

function localDay(value: Date) {
  const year = String(value.getFullYear()).padStart(4, "0");
  const month = String(value.getMonth() + 1).padStart(2, "0");
  const day = String(value.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

export function defaultDraft(currency: string | null): ReportDraft {
  const now = new Date();
  const through = localDay(now);
  now.setDate(now.getDate() - 29);
  return { start: localDay(now), through, currency: currency ?? "" };
}

function midnight(value: string) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000")) return null;
  const date = new Date(`${value}T00:00:00`);
  return Number.isFinite(date.getTime()) && localDay(date) === value ? date : null;
}

export function resolveFilters(
  draft: ReportDraft,
  timezone: string,
):
  | { filters: ReportFilters; error?: never }
  | { filters?: never; error: "invalidCurrency" | "invalidDates" | "rangeLimit" } {
  const currency = draft.currency.trim().toUpperCase();
  if (!/^[A-Z]{3}$/.test(currency)) return { error: "invalidCurrency" };
  const start = midnight(draft.start);
  const end = midnight(draft.through);
  if (!start || !end || draft.start > draft.through) return { error: "invalidDates" };
  // Move by a calendar day before measuring elapsed time across DST.
  end.setDate(end.getDate() + 1);
  end.setHours(0, 0, 0, 0);
  if (end.getFullYear() > 9999) return { error: "invalidDates" };
  if (end.getTime() - start.getTime() > COST_REPORT_MAX_DAYS * DAY_MS)
    return { error: "rangeLimit" };
  return { filters: { start: start.toISOString(), end: end.toISOString(), timezone, currency } };
}
