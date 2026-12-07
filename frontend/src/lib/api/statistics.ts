import { getJson, GetJsonOptions } from "@/lib/api/request";
import type { FailureCategory, PrintStatisticsRead } from "@/types";

export type StatsPeriod = "7d" | "30d" | "90d" | "1y" | "all";

export function getPrintStatistics(
  period: StatsPeriod,
  options?: GetJsonOptions,
): Promise<PrintStatisticsRead> {
  return getJson<PrintStatisticsRead>(`/api/v1/models/stats/prints?period=${period}`, options);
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
  period: StatsPeriod;
  offset: number;
  endAt?: string;
}

interface HistoryJobsParams extends HistoryParams {
  endAt: string;
  revision: number | "unknown" | null;
  state: FinishedPrintState | null;
}

export const PRINT_HISTORY_PAGE_SIZE = 20;

function historySearch({ period, offset, endAt }: HistoryParams) {
  const params = new URLSearchParams({
    period,
    limit: String(PRINT_HISTORY_PAGE_SIZE),
    offset: String(offset),
  });
  if (endAt) params.set("end_at", endAt);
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
