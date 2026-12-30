import { getJson, GetJsonOptions } from "@/lib/api/request";
import type { FailureCategory, PrintOutcomeFields, PrintStatisticsRead } from "@/types";

/** The server's own rolling periods, each ending when it reads. */
export type StatsPeriod = "7d" | "30d" | "90d" | "1y" | "all";

/** What a statistics read covers: a rolling period, or bounds with `to` exclusive. */
export type StatsWindow = { period: StatsPeriod } | { from: string; to: string };

function windowSearch(window: StatsWindow) {
  return "period" in window
    ? new URLSearchParams({ period: window.period })
    : new URLSearchParams({ from: window.from, to: window.to });
}

export function getPrintStatistics(
  window: StatsWindow,
  options?: GetJsonOptions,
): Promise<PrintStatisticsRead> {
  return getJson<PrintStatisticsRead>(
    `/api/v1/models/stats/prints?${windowSearch(window)}`,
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

export type PrinterPrintHistoryJob = PrintOutcomeFields & {
  id: number;
  filename: string;
  revision: PrintedRevision | null;
  state: FinishedPrintState;
  failure_category: FailureCategory | null;
  error: string | null;
  occurred_at: string;
  cost: number | null;
};

interface PrintHistoryJobs {
  items: PrinterPrintHistoryJob[];
  has_more: boolean;
}

interface HistoryParams {
  window: StatsWindow;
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

function historySearch({ window, offset, endAt }: HistoryParams) {
  const params = windowSearch(window);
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
