import { queryKeys } from "@/lib/query-client";
import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import {
  queryOptions,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { ApiError } from "@/lib/errors";
import { isLoggedIn, onAuthChange } from "@/lib/auth-store";
import { getSessionVersion, withSessionRequest } from "@/lib/session-transport";
import { subscribeEvents } from "@/lib/events";
import { parseApiInstant } from "@/lib/format";
import {
  listMaintenanceWindows,
  listMaintenanceLog,
  createMaintenanceWindow,
  recordService,
  getFleetCare,
  listServices,
  updateCareIntervals,
  deleteMaintenanceWindow,
  deleteMaintenanceLog,
  updatePrinterRouting,
} from "@/lib/api/fleet";

import {
  getPrinter,
  getPrinterJob,
  createPrinter,
  deletePrinter,
  listPrinterJobs,
  listPrinterFiles,
  getPrinterDiagnosticReport,
  getPrinterDiagnostics,
  getPrinterMessages,
  getMoonrakerConfig,
  syncPrinterFiles,
  deletePrinterFile,
  startPrinterFile,
} from "@/lib/api/printers";
import type { PrinterFileRead, PrinterRead, PrintJobRead, StartPrinterFile } from "@/types";

export const printerKeys = {
  all: ["printers"] as const,
  detail: (id: number) => ["printers", id] as const,
  jobs: (id: number) => ["printers", id, "jobs", 50] as const,
  job: (id: number, jobId: number | null) => ["printers", id, "jobs", "one", jobId] as const,
  files: (id: number) => ["printers", id, "files"] as const,
  diagnostics: (id: number) => ["printers", id, "diagnostics"] as const,
  report: (id: number) => ["printers", id, "diagnostic-report"] as const,
  messages: (id: number) => ["printers", id, "messages"] as const,
  config: (id: number) => ["printers", id, "config"] as const,
  windows: (id: number) => ["printers", id, "maintenance", "windows"] as const,
  log: (id: number) => ["printers", id, "maintenance", "log"] as const,
};

/** Everything about maintenance reads under one key, so one change refreshes it all. */
export const careKeys = {
  all: ["fleet", "maintenance"] as const,
  overview: ["fleet", "maintenance", "overview"] as const,
  services: (printerId: number | null) => ["fleet", "maintenance", "services", printerId] as const,
};

const SERVICES_PAGE = 50;

function maintenanceWindowsOptions(id: number) {
  return queryOptions({
    queryKey: printerKeys.windows(id),
    queryFn: ({ signal }) => listMaintenanceWindows(id, { signal }),
    staleTime: 30_000,
  });
}
function maintenanceLogOptions(id: number) {
  return queryOptions({
    queryKey: printerKeys.log(id),
    queryFn: ({ signal }) => listMaintenanceLog(id, { signal }),
    staleTime: 30_000,
  });
}

/** Read again after the event stream lost its place. */
function useMaintenanceResync(enabled: boolean) {
  const client = useQueryClient();
  useEffect(() => {
    if (!enabled) return;
    return subscribeEvents((notice) => {
      if (notice.type !== "resync") return;
      void client.invalidateQueries({ queryKey: careKeys.all }, { cancelRefetch: false });
      void client.invalidateQueries(
        { queryKey: printerKeys.all, predicate: (query) => query.queryKey[2] === "maintenance" },
        { cancelRefetch: false },
      );
    });
  }, [client, enabled]);
}

function useSignedIn() {
  useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  return isLoggedIn();
}

export function usePrinterMaintenance(id: number) {
  const enabled = useSignedIn();
  const windows = useQuery({ ...maintenanceWindowsOptions(id), enabled });
  const logs = useQuery({ ...maintenanceLogOptions(id), enabled });
  useMaintenanceResync(enabled);
  return {
    windows: enabled ? (windows.data ?? []) : [],
    logs: enabled ? (logs.data ?? []) : [],
    loadingWindows: enabled && windows.isPending,
    loadingLogs: enabled && logs.isPending,
    error: windows.error ?? logs.error,
    retry: () =>
      Promise.all(
        [windows, logs]
          .filter((query) => query.isError)
          .map((query) => query.refetch({ cancelRefetch: false })),
      ),
  };
}

/** What each printer needs and what is planned for it. */
export function useFleetCare() {
  const enabled = useSignedIn();
  useMaintenanceResync(enabled);
  return useQuery({
    queryKey: careKeys.overview,
    queryFn: ({ signal }) => getFleetCare({ signal }),
    staleTime: 30_000,
    enabled,
  });
}

/** What was done, newest first, on one printer or on all of them. */
export function useServices(printerId: number | null) {
  return useInfiniteQuery({
    queryKey: careKeys.services(printerId),
    queryFn: ({ pageParam, signal }) =>
      listServices({ printerId, limit: SERVICES_PAGE, offset: pageParam }, { signal }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const read = pages.reduce((count, page) => count + page.items.length, 0);
      return last.items.length > 0 && read < last.total ? read : undefined;
    },
    staleTime: 30_000,
    enabled: useSignedIn(),
  });
}

type MaintenanceChange =
  | {
      kind: "plan";
      printerId: number;
      payload: Parameters<typeof createMaintenanceWindow>[1];
    }
  | { kind: "record"; printerId: number; payload: Parameters<typeof recordService>[1] }
  | { kind: "delete-window"; printerId: number; id: number }
  | { kind: "delete-log"; printerId: number; id: number }
  | { kind: "intervals"; printHours: Parameters<typeof updateCareIntervals>[0] }
  | { kind: "routing"; printerId: number; payload: Parameters<typeof updatePrinterRouting>[1] };

/** Send one change and name the reads it makes old. */
async function sendMaintenanceChange(
  change: MaintenanceChange,
): Promise<readonly (readonly unknown[])[]> {
  switch (change.kind) {
    case "plan":
      await createMaintenanceWindow(change.printerId, change.payload);
      return [printerKeys.windows(change.printerId), careKeys.overview];
    case "record":
      await recordService(change.printerId, change.payload);
      return [printerKeys.log(change.printerId), careKeys.all];
    case "delete-window":
      await deleteMaintenanceWindow(change.printerId, change.id);
      return [printerKeys.windows(change.printerId), careKeys.overview];
    case "delete-log":
      await deleteMaintenanceLog(change.printerId, change.id);
      return [printerKeys.log(change.printerId), careKeys.all];
    case "intervals":
      await updateCareIntervals(change.printHours);
      return [careKeys.overview];
    case "routing":
      await updatePrinterRouting(change.printerId, change.payload);
      return [
        printerKeys.detail(change.printerId),
        printerKeys.all,
        ["printers", "dashboard"],
        ["fleet", "queue"],
        ["fleet", "summary"],
      ];
  }
}

/** Reconcile acknowledged changes only, fencing cancellation/invalidation across scope retirement. */
export function useMaintenanceMutation() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (change: MaintenanceChange) =>
      withSessionRequest(async (request) => {
        const keys = (await sendMaintenanceChange(change)).map((queryKey) => ({
          queryKey,
          exact: queryKey !== careKeys.all,
        }));
        request.assertCurrent();
        await Promise.all(keys.map((filter) => client.cancelQueries(filter)));
        request.assertCurrent();
        await Promise.all(keys.map((filter) => client.invalidateQueries(filter)));
        request.assertCurrent();
      }),
  });
}

export function printerDetailOptions(id: number | null) {
  return queryOptions({
    queryKey: id === null ? [...printerKeys.all, "detail", "empty"] : printerKeys.detail(id),
    queryFn: ({ signal }) => {
      if (id === null) throw new Error("Printer id is required");
      return getPrinter(id, { signal });
    },
    enabled: id !== null,
    staleTime: 30_000,
  });
}
export const PRINTER_JOBS_STALE_MS = 30_000;

export function printerJobsOptions(id: number) {
  return queryOptions({
    queryKey: printerKeys.jobs(id),
    queryFn: ({ signal }) => listPrinterJobs(id, 50, { signal }),
    staleTime: PRINTER_JOBS_STALE_MS,
  });
}
export function printerJobOptions(id: number, jobId: number | null) {
  return queryOptions({
    queryKey: printerKeys.job(id, jobId),
    queryFn: ({ signal }) => {
      if (jobId === null) throw new Error("Print job id is required");
      return getPrinterJob(id, jobId, { signal });
    },
    staleTime: PRINTER_JOBS_STALE_MS,
  });
}
const PHOTO_REFRESH_MS = 3_000;
const PHOTO_WAIT_MS = 60_000;

function awaitsFinishPhoto(jobs: readonly PrintJobRead[] | undefined, now: number) {
  return Boolean(
    jobs?.some((job) => {
      if (job.finish_photo_id != null) return false;
      if (job.state !== "completed" && job.state !== "failed") return false;
      const finished = parseApiInstant(job.finished_at);
      return finished !== null && now - finished.getTime() < PHOTO_WAIT_MS;
    }),
  );
}

/** Reads the jobs again until the photo of a print that just ended is there. */
export function useFinishPhotoArrival(id: number, photographsFinish: boolean) {
  useQuery({
    ...printerJobsOptions(id),
    enabled: photographsFinish,
    refetchInterval: ({ state }) =>
      awaitsFinishPhoto(state.data, Date.now()) ? PHOTO_REFRESH_MS : false,
  });
}

export function printerFilesOptions(id: number) {
  return queryOptions({
    queryKey: printerKeys.files(id),
    queryFn: ({ signal }) => listPrinterFiles(id, { signal }),
    staleTime: 30_000,
  });
}
export function printerDiagnosticsOptions(id: number) {
  return queryOptions({
    queryKey: printerKeys.diagnostics(id),
    queryFn: ({ signal }) => getPrinterDiagnostics(id, { signal }),
    staleTime: 30_000,
  });
}
/** Reaches the printer, so it runs only when an administrator asks and is never repeated. */
export function printerReportOptions(id: number) {
  return queryOptions({
    queryKey: printerKeys.report(id),
    queryFn: ({ signal }) => getPrinterDiagnosticReport(id, { signal }),
    enabled: false,
    retry: false,
    gcTime: 0,
  });
}
export function printerMessagesOptions(id: number) {
  return queryOptions({
    queryKey: printerKeys.messages(id),
    queryFn: ({ signal }) => getPrinterMessages(id, { signal }),
    staleTime: 0,
    refetchOnWindowFocus: false,
  });
}
export function printerConfigOptions(id: number) {
  return queryOptions({
    queryKey: printerKeys.config(id),
    queryFn: ({ signal }) => getMoonrakerConfig(id, { signal }),
    staleTime: 30_000,
  });
}

/** HTTP state is shared; route snapshots seed only the incarnation that received them. */
export function usePrinterResources(
  id: number,
  initialPrinter: PrinterRead | undefined,
  inspection: "config" | "diagnostics" | null,
) {
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const [initialSession] = useState(session);
  const enabled = isLoggedIn();
  const client = useQueryClient();
  const detail = useQuery({
    ...printerDetailOptions(id),
    enabled,
    initialData:
      session === initialSession && initialPrinter?.id === id ? initialPrinter : undefined,
    initialDataUpdatedAt: 0,
  });
  const accessDenied =
    detail.error instanceof ApiError &&
    (detail.error.status === 403 || detail.error.status === 404);
  const allowed = enabled && !accessDenied;
  const printer = allowed ? (detail.data ?? null) : null;
  const jobs = useQuery({ ...printerJobsOptions(id), enabled: allowed });
  const files = useQuery({ ...printerFilesOptions(id), enabled: allowed });
  const canAdmin = allowed && Boolean(printer?.access.can_admin);
  const diagnostics = useQuery({
    ...printerDiagnosticsOptions(id),
    enabled: canAdmin && inspection === "diagnostics",
  });
  const canConfigure = canAdmin && printer?.provider === "moonraker";
  const config = useQuery({
    ...printerConfigOptions(id),
    enabled: canConfigure && inspection === "config",
  });
  const refresh = useCallback(
    async (queryKey: readonly unknown[]) => {
      await client.invalidateQueries({ queryKey, exact: true }, { cancelRefetch: false });
    },
    [client],
  );
  const refreshAll = useCallback(async () => {
    if (accessDenied) {
      await refresh(printerKeys.detail(id));
      return;
    }
    await Promise.all(
      [
        printerKeys.detail(id),
        printerKeys.jobs(id),
        printerKeys.files(id),
        printerKeys.diagnostics(id),
        printerKeys.config(id),
      ].map(refresh),
    );
  }, [accessDenied, id, refresh]);
  useEffect(() => {
    if (!enabled) return;
    return subscribeEvents((event) => {
      if (event.type === "resync") void refreshAll();
    });
  }, [enabled, refreshAll]);
  return {
    printer,
    accessDenied,
    jobs: allowed ? (jobs.data ?? []) : [],
    files: allowed ? (files.data ?? []) : [],
    diagnostics: canAdmin ? (diagnostics.data ?? null) : null,
    config: canConfigure ? (config.data ?? null) : null,
    checkingDiagnostics: diagnostics.isFetching,
    diagnosticsCheckedAt: diagnostics.dataUpdatedAt,
    diagnosticsError: canAdmin ? diagnostics.error : null,
    loadingConfig: config.isFetching,
    configError: canConfigure ? config.error : null,
    error: [detail, jobs, files].find((query) => query.error)?.error ?? null,
    refresh,
    refreshAll,
  };
}

type PrinterFileChange =
  | { kind: "sync"; printerId: number; signal: AbortSignal }
  | {
      kind: "delete";
      printerId: number;
      file: Pick<PrinterFileRead, "id" | "delete_etag">;
      signal: AbortSignal;
    }
  | { kind: "start"; printerId: number; payload: StartPrinterFile; signal: AbortSignal };

/** Acknowledged file lists replace cancelled obsolete reads, within the caller's view lifetime. */
export function usePrinterFileMutation() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (change: PrinterFileChange) =>
      withSessionRequest(async (request) => {
        if (change.kind === "start") {
          const job = await startPrinterFile(change.printerId, change.payload, {
            signal: request.signal,
          });
          request.assertCurrent();
          await Promise.all(
            [printerKeys.jobs(change.printerId), printerKeys.detail(change.printerId)].map(
              async (queryKey) => {
                await client.cancelQueries({ queryKey, exact: true });
                request.assertCurrent();
                await client.invalidateQueries({ queryKey, exact: true });
              },
            ),
          );
          request.assertCurrent();
          return job;
        }
        const files =
          change.kind === "sync"
            ? await syncPrinterFiles(change.printerId, { signal: request.signal })
            : await deletePrinterFile(change.printerId, change.file, { signal: request.signal });
        request.assertCurrent();
        await client.cancelQueries({ queryKey: printerKeys.files(change.printerId), exact: true });
        request.assertCurrent();
        client.setQueryData(printerKeys.files(change.printerId), files);
        await client.cancelQueries({ queryKey: printerKeys.detail(change.printerId), exact: true });
        request.assertCurrent();
        await client.invalidateQueries({
          queryKey: printerKeys.detail(change.printerId),
          exact: true,
        });
        request.assertCurrent();
        return null;
      }, change.signal),
  });
}

/** Catalog membership changes revalidate all printer choices and dashboards. */
export function usePrinterCatalogCommands() {
  const client = useQueryClient();
  async function change<T>(write: () => Promise<T>): Promise<T> {
    return withSessionRequest(async (request) => {
      const receipt = await write();
      request.assertCurrent();
      await client.cancelQueries({ queryKey: printerKeys.all });
      request.assertCurrent();
      void client.invalidateQueries({ queryKey: printerKeys.all });
      return receipt;
    });
  }
  return {
    createPrinter: (...args: Parameters<typeof createPrinter>) =>
      change(() => createPrinter(...args)),
    deletePrinter: (...args: Parameters<typeof deletePrinter>) =>
      change(() => deletePrinter(...args)),
  };
}

export const FLEET_LIVE_REFRESH_MS = 2_000;

/** Queue acknowledgements affect fleet summaries and the printer dashboard. */
export function refreshFleet(client: QueryClient, session: number): void {
  if (session !== getSessionVersion()) return;
  for (const queryKey of [queryKeys.printers, queryKeys.fleetQueue, queryKeys.fleetSummary])
    void client.invalidateQueries({ queryKey });
}
