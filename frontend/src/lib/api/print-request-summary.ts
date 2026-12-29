import { getJson } from "@/lib/api/request";
import type { PrintRequestSummary } from "@/types/sharing";

export function getPrintRequestSummary(options?: {
  signal?: AbortSignal;
}): Promise<PrintRequestSummary> {
  return getJson<PrintRequestSummary>("/api/v1/print-requests/summary", options);
}
