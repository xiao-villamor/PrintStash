import { getJson, GetJsonOptions } from "@/lib/api/request";
import { rollingPeriod, statsRangeBounds, type StatsRange } from "@/lib/stats-range";
import type { FailureCategory, PrintStatisticsRead } from "@/types";

/**
 * A rolling preset is the server's own period, ending when it reads; any
 * other range goes as its local-day bounds.
 */
function rangeSearch(range: StatsRange, now: Date) {
  const period = rollingPeriod(range);
  if (period) return new URLSearchParams({ period });
  const bounds = statsRangeBounds(range, now);
  if (!bounds) throw new Error(`Statistics range ${JSON.stringify(range)} has no bounds`);
  return new URLSearchParams({ from: bounds.from.toISOString(), to: bounds.to.toISOString() });
}

export function getPrintStatistics(
  range: StatsRange,
  options?: GetJsonOptions,
): Promise<PrintStatisticsRead> {
  return getJson<PrintStatisticsRead>(
    `/api/v1/models/stats/prints?${rangeSearch(range, new Date())}`,
    options,
  );
}

export type FinishedPrintState = "completed" | "failed" | "cancelled";

export interface PrintHistoryTotals {
  completed: number;
  failed: number;
  cancelled: number;
  known_cost: number;
  total_cost: number | null;
}

export interface PrintedRevision {
  file_id: number;
  model_name: string;
  filename: string;
  version: number;
  label: string | null;
}

interface PrinterPrintHistory {
  end_at: string;
  totals: PrintHistoryTotals;
  revisions: (PrintHistoryTotals & { revision: PrintedRevision | null })[];
  has_more: boolean;
}

interface PrintHistoryJobs {
  items: {
    id: number;
    filename: string;
    revision: PrintedRevision | null;
    state: FinishedPrintState;
    failure_category: FailureCategory | null;
    occurred_at: string;
    cost: number | null;
  }[];
  has_more: boolean;
}

interface HistoryParams {
  range: StatsRange;
  offset: number;
  /** The end of the first page's read, so later pages count the same jobs. */
  endAt?: string;
}

interface HistoryJobsParams extends HistoryParams {
  endAt: string;
  revision: number | "unknown" | null;
  state: FinishedPrintState | null;
}

export const PRINT_HISTORY_PAGE_SIZE = 20;

function historySearch({ range, offset, endAt }: HistoryParams) {
  const params = rangeSearch(range, new Date());
  params.set("limit", String(PRINT_HISTORY_PAGE_SIZE));
  params.set("offset", String(offset));
  // The history routes name the window end `end_at`.
  const end = endAt ?? params.get("to");
  params.delete("to");
  if (end) params.set("end_at", end);
  return params;
}

export function getPrinterPrintHistory(
  printerId: number,
  params: HistoryParams,
  options?: GetJsonOptions,
) {
  return getJson<PrinterPrintHistory>(
    `/api/v1/models/stats/prints/printers/${printerId}?${historySearch(params)}`,
    options,
  );
}

export function getPrinterPrintHistoryJobs(
  printerId: number,
  params: HistoryJobsParams,
  options?: GetJsonOptions,
) {
  const search = historySearch(params);
  if (params.revision !== null) search.set("revision", String(params.revision));
  if (params.state !== null) search.set("state", params.state);
  return getJson<PrintHistoryJobs>(
    `/api/v1/models/stats/prints/printers/${printerId}/jobs?${search}`,
    options,
  );
}
