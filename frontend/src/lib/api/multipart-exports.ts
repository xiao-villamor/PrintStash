import {
  downloadAuthenticatedFile,
  type GetJsonOptions,
  getJson,
  jsonHeaders,
  requestApi,
  sendJson,
} from "@/lib/api/request";
import type { JobAccepted } from "@/types";
import type {
  ExportLayoutRequest,
  ExportOptionsRead,
  ExportPlanRead,
} from "@/types/multipart-exports";

export function getMultipartExportOptions(
  id: number,
  options?: GetJsonOptions,
): Promise<ExportOptionsRead> {
  return getJson<ExportOptionsRead>(`/api/v1/multipart-models/${id}/export`, options);
}

export function planMultipartExport(
  id: number,
  layout: ExportLayoutRequest,
  signal?: AbortSignal,
): Promise<ExportPlanRead> {
  return requestApi<ExportPlanRead>(`/api/v1/multipart-models/${id}/export/plan`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(layout),
    signal,
  });
}

export function createMultipartExport(
  id: number,
  layout: ExportLayoutRequest,
): Promise<JobAccepted> {
  return sendJson<JobAccepted>(`/api/v1/multipart-models/${id}/export`, "POST", layout);
}

export function downloadMultipartExport(exportId: string, filename: string): Promise<void> {
  return downloadAuthenticatedFile(`/api/v1/multipart-exports/${exportId}/file`, filename);
}
