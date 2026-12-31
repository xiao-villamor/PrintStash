import type { WorkshopFleet } from "@/types/fleet-overview";
import {
  getJson,
  requestApi,
  jsonHeaders,
  sendAction,
  sendJson,
  type GetJsonOptions,
} from "@/lib/api/request";
import type {
  CareInterval,
  CheapestStart,
  FleetCare,
  FleetSummary,
  MaintenanceCare,
  MaintenanceLog,
  MaintenanceWindow,
  PrinterRoutingUpdate,
  PrintJobRead,
  QueueJobCreate,
  QueueJobUpdate,
  BatchCreate,
  CompatibilityRead,
  PrintBatchRead,
  PrintJobSpoolsRead,
  RoutingStrategy,
  ServicePage,
  FleetSpoolLevels,
} from "@/types";

export function getFleetOverview(options: GetJsonOptions): Promise<WorkshopFleet> {
  return getJson<WorkshopFleet>("/api/v1/fleet/overview", options);
}

export function getFleetSummary(options: GetJsonOptions = {}): Promise<FleetSummary> {
  return getJson<FleetSummary>("/api/v1/fleet/summary", options);
}

export function getFleetSpoolLevels(options: GetJsonOptions = {}): Promise<FleetSpoolLevels> {
  return getJson<FleetSpoolLevels>("/api/v1/fleet/spool-levels", options);
}

export function listFleetQueue(
  historyLimit = 20,
  historyOffset = 0,
  options: GetJsonOptions = {},
): Promise<PrintJobRead[]> {
  const params = new URLSearchParams({
    history_limit: String(historyLimit),
    history_offset: String(historyOffset),
  });
  return getJson<PrintJobRead[]>(`/api/v1/fleet/queue?${params}`, options);
}

export function getFocusedFleetJob(
  jobId: number,
  options: GetJsonOptions,
): Promise<PrintJobRead[]> {
  return getJson<PrintJobRead[]>(`/api/v1/fleet/queue?focus_job_id=${jobId}`, options);
}

/** The planned and printer-reported spools of one attempt, to repeat it from. */
export function getPrintJobSpools(
  jobId: number,
  options: GetJsonOptions = {},
): Promise<PrintJobSpoolsRead> {
  return getJson<PrintJobSpoolsRead>(`/api/v1/fleet/queue/${jobId}/spools`, options);
}

/** Repeating a command with the same `key` returns the job it already queued. */
export function enqueueFleetJob(payload: QueueJobCreate, key: string): Promise<PrintJobRead> {
  return sendJson<PrintJobRead>("/api/v1/fleet/queue", "POST", payload, {
    "Idempotency-Key": key,
  });
}

export function checkFleetCompatibility(
  fileId: number,
  printerIds: number[],
  plateIndex?: number,
): Promise<CompatibilityRead> {
  return sendJson<CompatibilityRead>("/api/v1/fleet/compatibility", "POST", {
    file_id: fileId,
    printer_ids: printerIds,
    plate_index: plateIndex,
  });
}

/** Repeating a command with the same `key` returns the batch it already queued. */
export function createFleetBatch(payload: BatchCreate, key: string): Promise<PrintBatchRead> {
  return sendJson<PrintBatchRead>("/api/v1/fleet/batches", "POST", payload, {
    "Idempotency-Key": key,
  });
}

export function decideFleetOperatorGate(
  id: number,
  action: "release" | "hold",
): Promise<PrintJobRead> {
  return sendJson<PrintJobRead>(`/api/v1/fleet/queue/${id}/operator-decision`, "POST", { action });
}

export function updateFleetJob(id: number, payload: QueueJobUpdate): Promise<PrintJobRead> {
  return sendJson<PrintJobRead>(`/api/v1/fleet/queue/${id}`, "PATCH", payload);
}

export function deleteFleetJob(id: number): Promise<void> {
  return sendAction(`/api/v1/fleet/queue/${id}`, "DELETE");
}

export function retryFleetJob(id: number): Promise<PrintJobRead> {
  return sendJson<PrintJobRead>(`/api/v1/fleet/queue/${id}/retry`, "POST", {});
}

export function resolveFleetJob(
  id: number,
  resolution: "cancelled" | "failed",
): Promise<PrintJobRead> {
  return sendJson<PrintJobRead>(`/api/v1/fleet/queue/${id}/resolve`, "POST", { resolution });
}

export function resolveDispatchOutcome(
  id: number,
  resolution: "printed" | "did_not_print",
): Promise<PrintJobRead> {
  return sendJson<PrintJobRead>(`/api/v1/fleet/queue/${id}/resolve-dispatch`, "POST", {
    resolution,
  });
}

export function updatePrinterRouting(id: number, payload: PrinterRoutingUpdate) {
  return requestApi(`/api/v1/fleet/printers/${id}/routing`, {
    method: "PATCH",
    headers: jsonHeaders(),
    body: JSON.stringify(payload),
  });
}

export function listMaintenanceWindows(
  id: number,
  options?: GetJsonOptions,
): Promise<MaintenanceWindow[]> {
  return getJson<MaintenanceWindow[]>(`/api/v1/fleet/printers/${id}/maintenance-windows`, options);
}

export function createMaintenanceWindow(
  id: number,
  payload: { starts_at: string; ends_at: string; reason?: string | null },
): Promise<MaintenanceWindow> {
  return requestApi<MaintenanceWindow>(`/api/v1/fleet/printers/${id}/maintenance-windows`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(payload),
  });
}

export function deleteMaintenanceWindow(id: number, windowId: number): Promise<void> {
  return requestApi<void>(`/api/v1/fleet/printers/${id}/maintenance-windows/${windowId}`, {
    method: "DELETE",
  });
}

export function listMaintenanceLog(
  id: number,
  options?: GetJsonOptions,
): Promise<MaintenanceLog[]> {
  return getJson<MaintenanceLog[]>(`/api/v1/fleet/printers/${id}/maintenance-log`, options);
}

/** One visit to a printer: one record for each thing done. */
export function recordService(
  id: number,
  payload: { done: string[]; note: string | null; performed_at?: string },
): Promise<MaintenanceLog[]> {
  return requestApi<MaintenanceLog[]>(`/api/v1/fleet/printers/${id}/services`, {
    method: "POST",
    headers: jsonHeaders(),
    body: JSON.stringify(payload),
  });
}

export function getFleetCare(options?: GetJsonOptions): Promise<FleetCare> {
  return getJson<FleetCare>("/api/v1/fleet/maintenance", options);
}

export function listServices(
  { printerId, limit, offset }: { printerId: number | null; limit: number; offset: number },
  options?: GetJsonOptions,
): Promise<ServicePage> {
  const query = new URLSearchParams({ limit: String(limit), offset: String(offset) });
  if (printerId !== null) query.set("printer_id", String(printerId));
  return getJson<ServicePage>(`/api/v1/fleet/maintenance/services?${query}`, options);
}

export function updateCareIntervals(
  printHours: Partial<Record<MaintenanceCare, number>>,
): Promise<CareInterval[]> {
  return requestApi<CareInterval[]>("/api/v1/fleet/maintenance/intervals", {
    method: "PATCH",
    headers: jsonHeaders(),
    body: JSON.stringify({ print_hours: printHours }),
  });
}

export function deleteMaintenanceLog(id: number, logId: number): Promise<void> {
  return requestApi<void>(`/api/v1/fleet/printers/${id}/maintenance-log/${logId}`, {
    method: "DELETE",
  });
}

export interface QueueAdvice {
  risk: { failed: number; completed: number } | null;
  estimate: { slicer_seconds: number; corrected_seconds: number; factor: number } | null;
}

export function getQueueAdvice(
  choice: {
    fileId: number;
    printerId: number;
    plateIndex: number | null;
    spoolFilamentId?: number;
  },
  signal: AbortSignal,
) {
  const query = new URLSearchParams({
    file_id: String(choice.fileId),
    printer_id: String(choice.printerId),
  });
  if (choice.plateIndex !== null) query.set("plate_index", String(choice.plateIndex));
  if (choice.spoolFilamentId !== undefined)
    query.set("spool_filament_id", String(choice.spoolFilamentId));
  return getJson<QueueAdvice>(`/api/v1/fleet/queue-advice?${query}`, { signal });
}

/** The printer where a file last failed, or null when it is gone or this user may not see it. */
export interface FailedDestination {
  printer: { id: number; name: string } | null;
}

export function getFailedDestination(fileId: number, signal: AbortSignal) {
  return getJson<FailedDestination | null>(`/api/v1/fleet/failed-destination?file_id=${fileId}`, {
    signal,
  });
}

export function getCheapestStart(
  choice: {
    fileId: number;
    plateIndex: number | null;
    strategy: RoutingStrategy;
    printerId: number | null;
    targetGroup: string | null;
    latestStartAt: string;
  },
  signal: AbortSignal,
) {
  const query = new URLSearchParams({
    file_id: String(choice.fileId),
    strategy: choice.strategy,
    latest_start_at: choice.latestStartAt,
  });
  if (choice.plateIndex !== null) query.set("plate_index", String(choice.plateIndex));
  if (choice.printerId !== null) query.set("printer_id", String(choice.printerId));
  if (choice.targetGroup !== null) query.set("target_group", choice.targetGroup);
  return getJson<CheapestStart>(`/api/v1/fleet/cheapest-start?${query}`, { signal });
}
