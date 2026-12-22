"use client";

import { useQuery } from "@tanstack/react-query";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/skeleton";

import {
  useCameraCatalog,
  cameraAccessDenied,
  CameraSettings,
  CameraViewer,
} from "@/features/printers/cameras";

import { knownUiText, uiMessage, uiText, type MessageDescriptor } from "@/lib/locale";
import { formatNumber } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";

import {
  lazy,
  memo,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { Link } from "@/lib/link";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import type { ProviderJsonObject, ProviderJsonValue } from "@/types/printers";
import { PrinterFileRead, PrinterRead, PrinterSnapshot, PrinterDiagnostics } from "@/types";
import {
  cancelPrinter,
  emergencyStopPrinter,
  openPrinterWS,
  pausePrinter,
  resumePrinter,
  setPrinterTemperature,
} from "@/lib/api";
import {
  FLEET_LIVE_REFRESH_MS,
  PRINTER_JOBS_STALE_MS,
  printerKeys,
  usePrinterResources,
  usePrinterFileMutation,
} from "@/features/printers/queries";
import { getSessionVersion } from "@/lib/session-transport";
import { ApiError, parseApiError, userMessage } from "@/lib/errors";
import { isLoggedIn, onAuthChange } from "@/lib/auth-store";
import { copyText } from "@/lib/clipboard";
import { toast } from "@/lib/toast";
import { PrintInsights } from "@/components/print-insights";
import { useRequireAuth } from "@/lib/use-require-auth";
import { formatDuration } from "@/lib/format";
import { Button, buttonVariants } from "@/components/ui/button";
import { PageFailure } from "@/components/page-failure";
import { PrinterConfigWorkspace } from "@/features/printers/config-workspace";
import { TabBar } from "@/components/ui/tabs";
import { PageHeader } from "@/components/ui/page-header";
import { Modal } from "@/components/ui/modal";
import { useProjectFeeds } from "@/components/project-feed-picker";
import { gcodePlatesOptions } from "@/lib/queries/file-plates";
import type { FeedSelection } from "@/types/printers";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { PrinterServiceWorkspace } from "@/components/printer-service-workspace";
import { PrinterDiagnosticsPanel } from "@/components/printer-diagnostics";
import {
  PrinterFiles,
  PrinterJobHistory,
  PrinterRecentRuns,
} from "@/components/printer-file-history";
import {
  identifyPrintJob,
  identifyRunningPrint,
  printerArtifactInventory,
} from "@/features/printers/artifact-identity";
import { Localized } from "@/components/ui/localized";
import { HeaterChart, PartCoolingFan } from "@/components/printer-telemetry";
import { PrinterProgress } from "@/components/printer-progress";
import { PrinterTelemetryHistory } from "@/components/printer-telemetry-history";
import { PrinterEnergyPanel } from "@/features/printers/energy";
import {
  CommandReceipt,
  HeaterTarget,
  PrinterControls,
  ThermalPresets,
  type CommandReceipts,
} from "@/components/printer-controls";
import { PrinterConsole } from "./printer-console";
import { MachineIdentity, MachineMaterials, MachinePortrait } from "@/components/printer-machine";
import { PrinterStatusBadge } from "@/components/printer-status-badge";
import {
  PREHEAT_PRESETS,
  printerControlAvailability,
  type PrinterCommandPanel,
} from "@/features/printers/controls";
import { useMachineSetup } from "@/features/printers/materials";
import { usePrinterHeaterHistory } from "@/features/printers/inspection";
import { PrinterBedSurface, type CommandResult } from "@/components/printer-bed-surface";
import {
  activePrintState,
  emptyHeaterHistory,
  finiteReading,
  observeHeaters,
} from "@/features/printers/telemetry";
import { PrinterSettings } from "./printer-settings/printer-settings";
import "./printer-detail-content.css";
import "./printer-detail.css";
import "./printer-sections.css";
import { providerLabel } from "@/lib/printer-providers";
import { ListOrdered, OctagonAlert, Pause, Play, RefreshCw, Square } from "lucide-react";

const FleetAddJobDialog = lazy(() =>
  import("./fleet-add-job").then((module) => ({ default: module.FleetAddJobDialog })),
);

const PRINTER_TABS = [
  "status",
  "telemetry",
  "files",
  "jobs",
  "materials",
  "maintenance",
  "config",
  "diagnostics",
  "cameras",
  "settings",
] as const;
type PrinterTab = (typeof PRINTER_TABS)[number];

type CommandSuccess = MessageDescriptor | { target: number };

type CommandOutcome =
  | { kind: "success"; message: CommandSuccess }
  | Extract<CommandResult, { kind: "error" }>;

function displayCommandReceipts(
  outcomes: Partial<Record<keyof CommandReceipts, CommandOutcome>>,
): CommandReceipts {
  const receipts: CommandReceipts = {};
  for (const key of Object.keys(outcomes)) {
    // SAFETY: the keys are printer command panels or the emergency stop.
    const panel = key as keyof CommandReceipts;
    const outcome = outcomes[panel];
    if (!outcome) continue;
    if (outcome.kind === "error") {
      receipts[panel] = { kind: "error", message: userMessage(outcome.error) };
      continue;
    }
    const { message } = outcome;
    receipts[panel] = {
      kind: "success",
      message:
        "target" in message
          ? uiText("Target command sent for {value1} °C", { value1: formatNumber(message.target) })
          : uiText(message.key, message.values),
    };
  }
  return receipts;
}

function allowedPrinterTab(
  tab: string | null,
  printer: PrinterRead | null,
  canViewCameras: boolean,
  canManageCameras: boolean,
): PrinterTab {
  const requested = PRINTER_TABS.find((candidate) => candidate === tab);
  switch (requested) {
    case "materials":
      return printer?.access.can_print || printer?.access.can_admin ? requested : "status";
    case "config":
      return printer?.provider === "moonraker" && printer.access.can_admin ? requested : "status";
    case "diagnostics":
    case "maintenance":
      return printer?.access.can_admin ? requested : "status";
    case "settings":
      return printer?.access.can_admin || canManageCameras ? requested : "status";
    case "cameras":
      return canViewCameras ? requested : "status";
    default:
      return requested ?? "status";
  }
}

/**
 * A nested printer object inside a snapshot. `instanceof Object` is false for every
 * JSON scalar and for null, and `Array.isArray` peels off `toolhead.position` and
 * friends, leaving exactly the values that are worth merging into.
 */
function isSnapshotSection(value: ProviderJsonValue): value is ProviderJsonObject {
  return value instanceof Object && !Array.isArray(value);
}

/**
 * Fold one field of a Moonraker `update` patch over the field the snapshot already
 * holds. A patch carries only what changed, so two nested objects merge key-by-key;
 * arrays and scalars replace the previous value wholesale.
 */
function mergeSnapshotField(
  previous: ProviderJsonValue,
  next: ProviderJsonValue,
): ProviderJsonValue {
  if (!isSnapshotSection(previous) || !isSnapshotSection(next)) return next;
  const merged: ProviderJsonObject = { ...previous };
  for (const k of Object.keys(next)) merged[k] = mergeSnapshotField(previous[k], next[k]);
  return merged;
}

/** Apply a Moonraker `update` patch to the held snapshot without dropping untouched fields. */
function mergeSnapshot(previous: PrinterSnapshot, patch: PrinterSnapshot): PrinterSnapshot {
  const previousState = previous.print_stats?.state;
  const startsNewPrint =
    previousState !== undefined &&
    !activePrintState(previousState) &&
    activePrintState(patch.print_stats?.state) !== null;
  // An idle frame may still name the preceding job and report its final layer.
  const base: PrinterSnapshot = startsNewPrint
    ? { ...previous, print_stats: undefined, virtual_sdcard: undefined }
    : previous;
  const out: PrinterSnapshot = { ...base };
  for (const key of Object.keys(patch)) out[key] = mergeSnapshotField(base[key], patch[key]);
  return out;
}

type PrintStats = NonNullable<PrinterSnapshot["print_stats"]> & ProviderJsonObject;

// Match the provider identity fields used by the hub. A repeated filename
// can still be a new attempt, including providers with only an elapsed clock.
function printChanged(previous: PrintStats, current: PrintStats) {
  return (
    [
      "state",
      "filename",
      "run_id",
      "run_started_at",
      "external_task_id",
      "external_subtask_id",
      "external_project_id",
    ].some((key) => previous[key] !== current[key]) ||
    (previous.print_duration != null &&
      current.print_duration != null &&
      current.print_duration < previous.print_duration)
  );
}

export function PrinterDetailPage({
  printerId,
  initialPrinter,
}: {
  printerId: number;
  initialPrinter?: PrinterRead;
}) {
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const [initialSession] = useState(session);
  return (
    <PrinterDetailView
      key={`${printerId}:${session}`}
      printerId={printerId}
      initialPrinter={session === initialSession ? initialPrinter : undefined}
    />
  );
}

// Live telemetry reconnects quickly after a blip and backs off during a long outage.
const RECONNECT_MIN_MS = 3_000;
const RECONNECT_MAX_MS = 30_000;

function PrinterDetailView({
  printerId,
  initialPrinter,
}: {
  printerId: number;
  initialPrinter?: PrinterRead;
}) {
  useUiLocale();
  const auth = useRequireAuth();
  const searchParams = useSearchParams();
  const requestedTab = searchParams.get("tab");
  const resources = usePrinterResources(
    printerId,
    initialPrinter,
    requestedTab === "config" || requestedTab === "diagnostics" ? requestedTab : null,
  );
  const fileMutation = usePrinterFileMutation();
  const { refresh, refreshAll } = resources;
  const {
    printer,
    accessDenied,
    jobs,
    files: printerFiles,
    diagnostics,
    config: moonrakerConfig,
    checkingDiagnostics,
    loadingConfig,
  } = resources;
  const [snapshot, setSnapshot] = useState<PrinterSnapshot>({});
  const [telemetry, setTelemetry] = useState<"waiting" | "live" | "offline">("waiting");
  const [heaterHistory, setHeaterHistory] = useState(emptyHeaterHistory);
  const displayHeaterHistory = usePrinterHeaterHistory(printer, heaterHistory);
  const telemetryConnection = useRef(0);
  const [addJobOpen, setAddJobOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [machineBusy, setMachineBusy] = useState<PrinterCommandPanel | null>(null);
  const [outcomes, setOutcomes] = useState<Partial<Record<keyof CommandReceipts, CommandOutcome>>>(
    {},
  );
  const receipts = displayCommandReceipts(outcomes);
  const commandPending = useRef<symbol | null>(null);
  const emergencyStopPending = useRef<symbol | null>(null);
  const [emergencyStopBusy, setEmergencyStopBusy] = useState(false);
  const pathname = usePathname();
  const router = useRouter();
  const cameraQuery = useCameraCatalog(printerId, auth.isAuthenticated);
  const cameraCatalog = cameraAccessDenied(cameraQuery.error) ? undefined : cameraQuery.data;
  const canManageCameras = cameraCatalog?.role === "manage";
  const canViewCameras = Boolean(cameraCatalog?.cameras.some((camera) => camera.enabled));
  const [cameraSettingsOpen, setCameraSettingsOpen] = useState(
    () => searchParams.get("settings") === "cameras",
  );
  const activeTab = allowedPrinterTab(requestedTab, printer, canViewCameras, canManageCameras);
  const [settingsVisited, setSettingsVisited] = useState(() => requestedTab === "settings");

  const reportsMaterials =
    printer?.provider === "bambu_lan" || Boolean(printer?.capabilities.can_report_material_state);
  const machineSetup = useMachineSetup(
    printerId,
    activeTab === "status" &&
      printer?.access.can_view === true &&
      (printer.provider === "moonraker" || reportsMaterials),
  );

  const tabUrl = useCallback(
    (tab: PrinterTab) => {
      const next = new URLSearchParams(searchParams);
      if (tab === "status") next.delete("tab");
      else next.set("tab", tab);
      const query = next.toString();
      return query ? `${pathname}?${query}` : pathname;
    },
    [pathname, searchParams],
  );

  const setActiveTab = useCallback(
    (tab: PrinterTab) => {
      if (tab === activeTab) return;
      if (tab === "settings") setSettingsVisited(true);
      router.push(tabUrl(tab), { resetScroll: false });
    },
    [activeTab, router, tabUrl],
  );
  const showDiagnostics = useCallback(() => setActiveTab("diagnostics"), [setActiveTab]);
  const showMaintenance = useCallback(() => setActiveTab("maintenance"), [setActiveTab]);

  const [startTarget, setStartTarget] = useState<PrinterFileRead | null>(null);
  const targetPlates = useQuery(gcodePlatesOptions(startTarget?.file_id ?? null));
  const remoteFeeds = useProjectFeeds(
    String(startTarget?.id ?? ""),
    startTarget && printer ? [printer] : [],
    startTarget?.plate_index == null
      ? []
      : (targetPlates.data?.filaments_by_plate?.[startTarget.plate_index] ?? []),
  );
  const [startingFileId, setStartingFileId] = useState<number | null>(null);
  const [deletingFileId, setDeletingFileId] = useState<number | null>(null);
  const [syncingFiles, setSyncingFiles] = useState(false);
  const [confirmEmergencyStop, setConfirmEmergencyStop] = useState(false);
  const [confirmCancelPrint, setConfirmCancelPrint] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<PrinterFileRead | null>(null);
  const lifetime = useRef(0);

  const viewRequests = useRef(new AbortController());
  const loadJobs = useCallback(() => refresh(printerKeys.jobs(printerId)), [refresh, printerId]);
  const loadDiagnostics = () => resources.refresh(printerKeys.diagnostics(printerId));
  const loadMoonrakerConfig = () => resources.refresh(printerKeys.config(printerId));

  useEffect(() => {
    let disposed = false;
    let generation = 0;
    let socket: WebSocket | null = null;
    let controller: AbortController | null = null;
    let reconnect: ReturnType<typeof setTimeout> | null = null;
    let opened = false;
    let failures = 0;
    let latest: PrinterSnapshot = {};
    let lastJobRead = 0;

    function retire() {
      generation += 1;
      lifetime.current += 1;
      viewRequests.current.abort();
      viewRequests.current = new AbortController();
      controller?.abort();
      controller = null;
      if (reconnect !== null) clearTimeout(reconnect);
      reconnect = null;
      const previous = socket;
      socket = null;
      if (previous) {
        previous.onopen = null;
        previous.onclose = null;
        previous.onmessage = null;
        previous.onerror = null;
        previous.close();
      }
    }

    // A lost socket or a failed ticket request is a transient outage (a
    // server restart, a proxy drop, the laptop waking up): keep retrying with
    // backoff while the header says Reconnecting. Only a refusal is final.
    function scheduleReconnect() {
      const delay = Math.min(RECONNECT_MAX_MS, RECONNECT_MIN_MS * 2 ** failures);
      failures += 1;
      reconnect = setTimeout(() => {
        reconnect = null;
        void connect();
      }, delay);
    }

    function disconnect(state: "waiting" | "offline") {
      telemetryConnection.current += 1;
      latest = {};
      setSnapshot(latest);
      setTelemetry(state);
    }

    async function connect() {
      if (disposed || accessDenied || !isLoggedIn()) return;
      const version = generation;
      const ticket = new AbortController();
      controller = ticket;
      try {
        const ws = await openPrinterWS(printerId, ticket.signal);
        if (disposed || version !== generation) {
          ws.close();
          return;
        }
        controller = null;
        socket = ws;
        const current = () => !disposed && version === generation && socket === ws;
        ws.onopen = () => {
          if (!current()) return;
          failures = 0;
          setError(null);
          if (opened) void refreshAll();
          opened = true;
        };
        ws.onclose = () => {
          if (!current()) return;
          socket = null;
          ws.onopen = null;
          ws.onclose = null;
          ws.onmessage = null;
          ws.onerror = null;
          disconnect("waiting");
          scheduleReconnect();
        };
        ws.onerror = () => {};
        ws.onmessage = (ev) => {
          if (!current()) return;
          try {
            const msg = JSON.parse(ev.data);
            if (msg.type === "offline") {
              disconnect("offline");
              return;
            }
            if (msg.type !== "snapshot" && msg.type !== "update") return;
            if (!isSnapshotSection(msg.data)) return;
            const data: PrinterSnapshot = msg.data;
            const connection = telemetryConnection.current;
            const at = Date.now();
            setTelemetry("live");
            const previous = latest.print_stats;
            latest = msg.type === "snapshot" ? data : mergeSnapshot(latest, data);
            setSnapshot(latest);
            setHeaterHistory((history) =>
              observeHeaters(history, data, at, connection, msg.type === "snapshot"),
            );
            // Some providers repeat the whole print state on every heater
            // tick. Reconcile transitions immediately, but bound unchanged
            // reports by the fleet cadence or idle history freshness.
            const stats = latest.print_stats;
            if (data.print_stats && stats?.state) {
              const interval = activePrintState(stats.state)
                ? FLEET_LIVE_REFRESH_MS
                : PRINTER_JOBS_STALE_MS;
              if (!previous || printChanged(previous, stats) || at - lastJobRead >= interval) {
                lastJobRead = at;
                void loadJobs();
              }
            }
          } catch {
            /* Ignore malformed frames. */
          }
        };
      } catch (e) {
        if (disposed || version !== generation) return;
        controller = null;
        const { status } = parseApiError(e);
        if (status === 401 || status === 403 || status === 404) {
          setError(
            uiText("WS error: {value1}", { value1: String(e instanceof Error ? e.message : e) }),
          );
          return;
        }
        disconnect("waiting");
        scheduleReconnect();
      }
    }

    retire();
    void connect();
    const stopAuth = onAuthChange(() => {
      retire();
      disconnect("waiting");
      setHeaterHistory(emptyHeaterHistory);
      setError(null);
      if (isLoggedIn()) void connect();
    });
    return () => {
      disposed = true;
      stopAuth();
      retire();
    };
  }, [accessDenied, printerId, loadJobs, refreshAll]);

  const printControl = {
    pause: () =>
      machineAction("job", () => pausePrinter(printerId), uiMessage("Pause command sent")),
    resume: () =>
      machineAction("job", () => resumePrinter(printerId), uiMessage("Resume command sent")),
    // Cancelling discards a running print for good, so it asks first, like Emergency stop.
    cancel: () => setConfirmCancelPrint(true),
  };

  async function confirmCancelPrintAction() {
    await machineAction("job", () => cancelPrinter(printerId), uiMessage("Cancel command sent"));
    setConfirmCancelPrint(false);
  }

  async function machineAction<T>(
    key: PrinterCommandPanel,
    fn: () => Promise<T>,
    success: CommandSuccess,
    report?: (result: CommandResult) => void,
  ) {
    if (!auth.isAuthenticated) {
      auth.showAuthRequiredToast();
      return;
    }
    if (commandPending.current || emergencyStopPending.current) return;
    const operation = Symbol(key);
    commandPending.current = operation;
    const version = lifetime.current;
    setMachineBusy(key);
    setOutcomes((previous) => ({ ...previous, [key]: undefined }));
    try {
      await fn();
      if (version !== lifetime.current) return;
      if (report) report({ kind: "success" });
      else
        setOutcomes((previous) => ({ ...previous, [key]: { kind: "success", message: success } }));
    } catch (e) {
      if (version !== lifetime.current) return;
      const result: CommandResult = { kind: "error", error: parseApiError(e) };
      if (report) report(result);
      else setOutcomes((previous) => ({ ...previous, [key]: result }));
    } finally {
      if (commandPending.current === operation) {
        commandPending.current = null;
        setMachineBusy(null);
      }
    }
  }

  function preheat(p: (typeof PREHEAT_PRESETS)[number]) {
    void machineAction(
      "thermal-presets",
      async () => {
        const version = lifetime.current;
        await setPrinterTemperature(printerId, "extruder", p.hotend);
        if (version === lifetime.current) await setPrinterTemperature(printerId, "bed", p.bed);
      },
      uiMessage("{value1} preheat command sent", { value1: p.name }),
    );
  }

  function cooldown() {
    void machineAction(
      "thermal-presets",
      async () => {
        const version = lifetime.current;
        await setPrinterTemperature(printerId, "extruder", 0);
        if (version === lifetime.current) await setPrinterTemperature(printerId, "bed", 0);
      },
      uiMessage("Cooldown command sent"),
    );
  }

  function emergencyStop() {
    if (!auth.isAuthenticated) {
      auth.showAuthRequiredToast();
      return;
    }
    setConfirmEmergencyStop(true);
  }

  async function confirmEmergencyStopAction() {
    if (emergencyStopPending.current) return;
    if (
      !auth.isAuthenticated ||
      telemetry !== "live" ||
      !printer?.access.can_control ||
      !printer.capabilities.can_send_gcode
    ) {
      setConfirmEmergencyStop(false);
      return;
    }
    // Emergency stop deliberately bypasses the lock for normal printer commands.
    const operation = Symbol("emergency stop");
    emergencyStopPending.current = operation;
    const version = lifetime.current;
    setEmergencyStopBusy(true);
    setOutcomes((previous) => ({ ...previous, emergency: undefined }));
    try {
      await emergencyStopPrinter(printerId);
      if (version === lifetime.current) {
        const message = uiMessage("Emergency stop command sent");
        setOutcomes((previous) => ({ ...previous, emergency: { kind: "success", message } }));
      }
    } catch (error) {
      if (version === lifetime.current) {
        setOutcomes((previous) => ({
          ...previous,
          emergency: { kind: "error", error: parseApiError(error) },
        }));
      }
    } finally {
      if (emergencyStopPending.current === operation) {
        emergencyStopPending.current = null;
        setEmergencyStopBusy(false);
        setConfirmEmergencyStop(false);
      }
    }
  }

  async function syncFiles() {
    if (!auth.isAuthenticated) {
      auth.showAuthRequiredToast();
      return;
    }
    const version = lifetime.current;
    setSyncingFiles(true);
    setError(null);
    try {
      await fileMutation.mutateAsync({
        kind: "sync",
        printerId,
        signal: viewRequests.current.signal,
      });
      if (version !== lifetime.current) return;
      toast.success(uiText("Printer files synced"));
    } catch (e) {
      if (version === lifetime.current) toast.error(e);
    } finally {
      if (version === lifetime.current) setSyncingFiles(false);
    }
  }

  async function startRemoteFile(file: PrinterFileRead, feedAssignment?: FeedSelection[]) {
    if (!auth.isAuthenticated) {
      auth.showAuthRequiredToast();
      return;
    }
    const version = lifetime.current;
    setStartingFileId(file.id);
    setError(null);
    try {
      const job = await fileMutation.mutateAsync({
        kind: "start",
        printerId,
        signal: viewRequests.current.signal,
        payload: {
          remote_filename: file.remote_filename,
          file_id: file.file_id,
          feed_assignment: feedAssignment?.length ? feedAssignment : undefined,
        },
      });
      if (version !== lifetime.current || !job) return;
      toast.success(uiText("Print started (job #{value1})", { value1: String(job.id) }));
      setActiveTab("status");
      setStartTarget(null);
    } catch (e) {
      if (version === lifetime.current) toast.error(e);
    } finally {
      if (version === lifetime.current) setStartingFileId(null);
    }
  }

  function deleteRemoteFile(file: PrinterFileRead) {
    if (!auth.isAuthenticated) {
      auth.showAuthRequiredToast();
      return;
    }
    setDeleteTarget(file);
  }

  async function confirmDeleteRemoteFile() {
    if (!deleteTarget) return;
    const file = deleteTarget;
    const version = lifetime.current;
    setDeletingFileId(file.id);
    setError(null);
    try {
      await fileMutation.mutateAsync({
        kind: "delete",
        printerId,
        fileId: file.id,
        signal: viewRequests.current.signal,
      });
      if (version !== lifetime.current) return;
      toast.success(uiText("Printer file deleted"));
    } catch (e) {
      if (version === lifetime.current) toast.error(e);
    } finally {
      if (version === lifetime.current) {
        setDeletingFileId(null);
        setDeleteTarget(null);
      }
    }
  }

  const ps = snapshot.print_stats;
  const elapsed = finiteReading(ps?.total_duration);
  const printTime = finiteReading(ps?.print_duration);
  const activeState = activePrintState(ps?.state);
  const artifactInventory = useMemo(() => printerArtifactInventory(printerFiles), [printerFiles]);
  const runningPrint = activeState
    ? identifyRunningPrint(printerId, ps?.filename, jobs, artifactInventory)
    : null;
  const progressFraction = finiteReading(snapshot.virtual_sdcard?.progress);
  const progress = progressFraction === null ? null : progressFraction * 100;
  const progressLabel =
    progress === null ? "—" : `${formatNumber(progress, { maximumFractionDigits: 1 })}%`;
  const currentLayer = finiteReading(ps?.external_current_layer);
  const totalLayers = finiteReading(ps?.external_total_layers);
  const lastJob = jobs.find((job) => job.printer_id === printerId && job.finished_at !== null);

  if (!printer) {
    if (cameraCatalog?.role && accessDenied) {
      return (
        <div className="space-y-4">
          <h1 className="text-xl font-semibold">{cameraCatalog.printer_name}</h1>
          {canManageCameras && (
            <TabBar
              variant="framed"
              tabs={[
                { key: "viewer", label: uiText("Cameras") },
                { key: "settings", label: uiText("Camera settings") },
              ]}
              active={cameraSettingsOpen ? "settings" : "viewer"}
              onChange={(tab) => setCameraSettingsOpen(tab === "settings")}
            />
          )}
          {canManageCameras && cameraSettingsOpen ? (
            <CameraSettings printer={printerId} catalog={cameraCatalog} />
          ) : (
            <CameraViewer printer={printerId} cameras={cameraCatalog.cameras} />
          )}
        </div>
      );
    }
    if (resources.error)
      return (
        <PageFailure
          kind={
            resources.error instanceof ApiError && resources.error.status === 401
              ? "authentication"
              : resources.error instanceof ApiError && resources.error.status === 403
                ? "forbidden"
                : resources.error instanceof ApiError && resources.error.status === 404
                  ? "not-found"
                  : resources.error instanceof ApiError &&
                      resources.error.code === "network_unreachable"
                    ? "offline"
                    : "unavailable"
          }
          description={userMessage(resources.error)}
          onRetry={() => void resources.refreshAll()}
        />
      );
    return (
      <div className="w-full space-y-4">
        <div className="h-8 w-48 animate-pulse rounded bg-muted" />
        <div className="h-64 w-full animate-pulse rounded bg-muted" />
      </div>
    );
  }

  const bambu = printer.provider === "bambu_lan";
  const availability = printerControlAvailability(printer, snapshot, telemetry === "live");
  const commandsBusy = machineBusy !== null || emergencyStopBusy;
  const connectionLabel =
    telemetry === "live"
      ? uiText("Live")
      : telemetry === "offline" || printer.status === "offline"
        ? uiText("Offline")
        : uiText("Reconnecting…");
  const nextJob = jobs
    .filter((job) => job.printer_id === printerId && job.state === "queued")
    .sort((left, right) => left.queue_position - right.queue_position)[0];

  const currentWork = (
    <section aria-label={uiText("Current job")} className="printer-desk-section">
      <div className="printer-desk-heading">
        <h2>{uiText("Current job")}</h2>
        <span>
          {activeState
            ? knownUiText(activeState)
            : availability.readyIdle
              ? uiText("Ready")
              : connectionLabel}
        </span>
      </div>
      <div className="printer-current-work-row flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className="min-w-0">
          <p className="break-words text-base font-semibold">
            {activeState
              ? (runningPrint?.title ?? uiText("Print name not reported"))
              : ps?.state
                ? uiText("No active print")
                : uiText("Waiting for printer status")}
          </p>
          {runningPrint && runningPrint.title !== runningPrint.filename && (
            <p className="break-all text-xs text-muted-foreground">{runningPrint.filename}</p>
          )}
          {!bambu && !activeState && lastJob && (
            <p className="break-words text-xs text-muted-foreground">
              {uiText("Last job")} · {identifyPrintJob(lastJob, artifactInventory).title} ·{" "}
              {knownUiText(lastJob.state)}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {activeState ? (
            <>
              {activeState === "printing" && printer.capabilities.can_pause && (
                <ControlButton
                  onClick={printControl.pause}
                  disabled={!availability.connected || commandsBusy}
                  icon={Pause}
                  label={uiText("Pause")}
                />
              )}
              {activeState === "paused" && printer.capabilities.can_resume && (
                <ControlButton
                  onClick={printControl.resume}
                  disabled={!availability.connected || commandsBusy}
                  icon={Play}
                  label={uiText("Resume")}
                />
              )}
              {printer.capabilities.can_cancel && (
                <ControlButton
                  onClick={printControl.cancel}
                  disabled={!availability.connected || commandsBusy}
                  icon={Square}
                  label={uiText("Cancel")}
                  destructive
                />
              )}
            </>
          ) : (
            <>
              {printer.access.can_print &&
                printer.capabilities.can_upload &&
                printer.capabilities.can_start && (
                  <Button size="xs" onClick={() => setAddJobOpen(true)}>
                    {uiText("Add to queue")}
                  </Button>
                )}
              {printer.capabilities.can_list_files && (
                <Button variant="outline" size="xs" onClick={() => setActiveTab("files")}>
                  {uiText("Browse files")}
                </Button>
              )}
            </>
          )}
        </div>
      </div>
      <CommandReceipt receipt={receipts.job} pending={machineBusy === "job"} />
      {activeState && (
        <div className="flex flex-wrap items-end gap-x-6 gap-y-2">
          <div className="min-w-32 space-y-1">
            <StatusMetric label={uiText("Progress")} value={progressLabel} />
            {progress !== null && <PrinterProgress value={progress} />}
          </div>
          {currentLayer !== null && (
            <StatusMetric
              label={uiText("Layer")}
              value={
                totalLayers !== null && totalLayers > 0
                  ? `${formatNumber(currentLayer)} / ${formatNumber(totalLayers)}`
                  : formatNumber(currentLayer)
              }
            />
          )}
          {ps?.remaining_minutes != null && (
            <StatusMetric
              label={uiText("Time remaining")}
              value={uiText("{value1} min", { value1: formatNumber(ps.remaining_minutes) })}
            />
          )}
          {elapsed !== null && (
            <StatusMetric label={uiText("Elapsed")} value={formatDuration(elapsed)} />
          )}
          {printTime !== null && (
            <StatusMetric
              label={uiText(
                printer.provider === "moonraker" || elapsed !== null ? "Print time" : "Elapsed",
              )}
              value={formatDuration(printTime)}
            />
          )}
        </div>
      )}
      <div className="printer-current-work-row flex flex-wrap items-center justify-between gap-2 border-t border-border pt-2">
        <p className="min-w-0 break-words text-xs text-muted-foreground">
          {nextJob
            ? uiText("Up next: {value1}", {
                value1: identifyPrintJob(nextJob, artifactInventory).title,
              })
            : uiText("No queued job for this printer")}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          {activeState && printer.capabilities.can_list_files && (
            <Button variant="outline" size="xs" onClick={() => setActiveTab("files")}>
              {uiText("Browse files")}
            </Button>
          )}
          {printer.access.can_print && (
            <Link
              href="/printers?tab=queue"
              className={buttonVariants({ variant: "outline", size: "xs" })}
            >
              <ListOrdered className="size-3.5" aria-hidden="true" />
              {uiText("View queue")}
            </Link>
          )}
          {!bambu && (
            <Button size="xs" variant="outline" onClick={() => setActiveTab("jobs")}>
              {uiText("Print history")}
            </Button>
          )}
        </div>
      </div>
    </section>
  );

  const statusRail = (
    <PrinterStatusRail
      printer={printer}
      setup={machineSetup}
      chamber={snapshot["temperature_sensor chamber"]?.temperature}
      cardPresent={snapshot.bambu_storage?.card_present}
      reportsMaterials={reportsMaterials}
      connectionLabel={connectionLabel}
      live={telemetry === "live"}
      openMaterials={() => setActiveTab("materials")}
      openSettings={() => setActiveTab("settings")}
      inspection={
        printer.provider === "moonraker" ? (
          <>
            <PrinterBedSurface
              printerId={printer.id}
              control={{
                printer,
                snapshot,
                live: telemetry === "live",
                busy: commandsBusy,
                run: machineAction,
              }}
            />
            {availability.moonraker && printer.access.can_admin && (
              <PrinterConsole
                key={printer.id}
                printerId={printer.id}
                live={telemetry === "live"}
                busy={commandsBusy}
              />
            )}
          </>
        ) : undefined
      }
      fan={
        !availability.moonraker && !bambu ? (
          <PartCoolingFan speed={snapshot.fan?.speed} />
        ) : undefined
      }
    />
  );

  return (
    <Localized>
      <>
        {addJobOpen && printer.access.can_print && (
          <Suspense fallback={null}>
            <FleetAddJobDialog
              open
              onClose={() => setAddJobOpen(false)}
              printers={[printer]}
              fixedPrinterId={printerId}
            />
          </Suspense>
        )}
        <Modal
          open={startTarget !== null}
          onClose={() => setStartTarget(null)}
          title={uiText("Start printer file")}
          description={startTarget?.remote_filename}
          dismissible={startingFileId === null}
          footer={
            startTarget && (
              <>
                <Button
                  variant="outline"
                  disabled={startingFileId !== null}
                  onClick={() => setStartTarget(null)}
                >
                  {uiText("Cancel")}
                </Button>
                <Button
                  disabled={remoteFeeds.invalid || targetPlates.isPending || targetPlates.isError}
                  loading={startingFileId === startTarget.id}
                  onClick={() =>
                    void startRemoteFile(startTarget, remoteFeeds.assignments[printerId])
                  }
                >
                  {uiText("Start")}
                </Button>
              </>
            )
          }
        >
          {targetPlates.isPending ? (
            <div className="grid gap-2" role="status" aria-label={uiText("Loading sliced plates…")}>
              <Skeleton className="h-5 w-40" />
              <Skeleton className="h-9 w-full" />
              <Skeleton className="h-9 w-full" />
            </div>
          ) : targetPlates.isError ? (
            <ErrorState
              title={uiText("Couldn’t load sliced plates")}
              message={uiText("Feed choices need the file’s plate details.")}
              onRetry={() => void targetPlates.refetch()}
              retrying={targetPlates.isFetching}
            />
          ) : (
            (remoteFeeds.fields ?? (
              <p className="text-sm text-muted-foreground">
                {uiText("The printer uses the filament it has loaded.")}
              </p>
            ))
          )}
        </Modal>
        <ConfirmModal
          open={confirmCancelPrint}
          onClose={() => setConfirmCancelPrint(false)}
          onConfirm={confirmCancelPrintAction}
          busy={machineBusy === "job"}
          title={uiText("Cancel this print?")}
          description={uiText("The running print stops and can't be resumed.")}
          confirmLabel={uiText("Cancel print")}
        />
        <ConfirmModal
          open={confirmEmergencyStop}
          onClose={() => {
            if (!emergencyStopBusy) setConfirmEmergencyStop(false);
          }}
          onConfirm={confirmEmergencyStopAction}
          busy={emergencyStopBusy}
          title={uiText("Emergency stop printer?")}
          description={uiText(
            "This halts the printer immediately and requires a firmware restart.",
          )}
          confirmLabel={uiText("Emergency stop")}
        />
        <ConfirmModal
          open={!!deleteTarget}
          onClose={() => {
            if (deletingFileId === null) setDeleteTarget(null);
          }}
          onConfirm={confirmDeleteRemoteFile}
          busy={deletingFileId !== null}
          title={uiText("Delete printer file?")}
          description={
            deleteTarget
              ? uiText("{value1} will be deleted from {value2}.", {
                  value1: String(deleteTarget.remote_filename),
                  value2: String(printer.name),
                })
              : uiText("This file will be deleted from the printer.")
          }
        />
        <div className="w-full space-y-6">
          <div className="flex items-start gap-4">
            <MachinePortrait printer={printer} />
            <div className="min-w-0 flex-1">
              <PageHeader
                title={printer.name}
                description={
                  <span className="inline-flex flex-wrap items-center gap-2">
                    <PrinterStatusBadge status={printer.status} />
                    {providerLabel(printer)} · {connectionLabel}
                    {printer.capabilities.support_level === "beta" && (
                      <span className="inline-flex rounded-full bg-foreground/10 px-2 py-0.5 text-2xs font-medium text-foreground/80">
                        {uiText("Beta")}
                      </span>
                    )}
                  </span>
                }
                actions={
                  activeTab === "cameras" ||
                  activeTab === "materials" ||
                  activeTab === "maintenance" ||
                  activeTab === "diagnostics" ||
                  (activeTab === "files" && printer.capabilities.can_list_files) ? null : (
                    <>
                      {activeTab === "status" &&
                        availability.moonraker &&
                        printer.access.can_control && (
                          <div className="flex flex-wrap items-center gap-2">
                            <CommandReceipt
                              receipt={receipts.emergency}
                              pending={emergencyStopBusy}
                            />
                            <Button
                              size="sm"
                              variant="danger"
                              disabled={!availability.connected || emergencyStopBusy}
                              onClick={emergencyStop}
                            >
                              <OctagonAlert className="size-3.5" aria-hidden="true" />
                              {uiText("Emergency stop")}
                            </Button>
                          </div>
                        )}
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => {
                          if (activeTab === "config") void loadMoonrakerConfig();
                          else void refreshAll();
                        }}
                        disabled={activeTab === "config" && loadingConfig}
                      >
                        <RefreshCw className="h-4 w-4" aria-hidden />
                        {uiText("Refresh")}
                      </Button>
                    </>
                  )
                }
              />
            </div>
          </div>

          {(error || resources.error) && (
            <ErrorState
              message={error ?? userMessage(resources.error)}
              onRetry={resources.error ? () => void resources.refreshAll() : undefined}
              retryLabel={uiText("Retry")}
            />
          )}

          <div>
            <TabBar
              variant="framed"
              overflowLabel={uiText("More tabs")}
              tabs={[
                {
                  key: "status" as const,
                  get label() {
                    return uiText("Status");
                  },
                },
                {
                  key: "telemetry" as const,
                  get label() {
                    return uiText("Telemetry");
                  },
                },
                {
                  key: "files" as const,
                  get label() {
                    return uiText("Files");
                  },
                },
                {
                  key: "jobs" as const,
                  get label() {
                    return uiText("Jobs");
                  },
                },
                ...(printer.access.can_print || printer.access.can_admin
                  ? [
                      {
                        key: "materials" as const,
                        get label() {
                          return uiText("Materials & maintenance");
                        },
                      },
                    ]
                  : []),
                ...(printer.provider === "moonraker" && printer.access.can_admin
                  ? [
                      {
                        key: "config" as const,
                        get label() {
                          return uiText("Config");
                        },
                      },
                    ]
                  : []),
                ...(canViewCameras ? [{ key: "cameras" as const, label: uiText("Cameras") }] : []),
                ...(printer.access.can_admin
                  ? [
                      {
                        key: "diagnostics" as const,
                        get label() {
                          return uiText("Diagnostics");
                        },
                      },
                    ]
                  : []),
                ...(printer.access.can_admin || canManageCameras
                  ? [{ key: "settings" as const, label: uiText("Settings") }]
                  : []),
              ]}
              active={activeTab === "maintenance" ? "materials" : activeTab}
              onChange={setActiveTab}
              className="w-fit"
            />
          </div>

          {activeTab === "status" && (
            <div
              className="printer-workbench"
              data-layout={bambu ? "bambu" : availability.moonraker ? "klipper" : "overview"}
            >
              {bambu && statusRail}
              <div className="printer-workbench-column">
                {currentWork}
                <section className="printer-desk-section" aria-label={uiText("Temperatures")}>
                  <div className="printer-desk-heading">
                    <h2>{uiText("Temperatures")}</h2>
                    {bambu && <PartCoolingFan speed={snapshot.fan?.speed} variant="reading" />}
                  </div>
                  {telemetry !== "live" && printer.status === "offline" && (
                    <p className="text-xs text-muted-foreground">
                      {uiText(
                        "Printer is offline. Check its address and connection before sending commands.",
                      )}
                    </p>
                  )}
                  <HeaterChart
                    snapshot={snapshot}
                    history={displayHeaterHistory.history}
                    recorded={displayHeaterHistory.recorded}
                    live={telemetry === "live"}
                    renderTarget={
                      availability.moonraker && printer.access.can_control
                        ? (series) => {
                            const heater = series === "extruder" ? "extruder" : "bed";
                            const panel = heater === "extruder" ? "hotend" : "bed";
                            return (
                              <HeaterTarget
                                label={uiText(
                                  heater === "extruder" ? "Hotend target" : "Bed target",
                                )}
                                disabled={!availability.tuning}
                                busy={commandsBusy}
                                pending={machineBusy === panel}
                                receipt={receipts[panel]}
                                onApply={(target, clear) =>
                                  machineAction(
                                    panel,
                                    () => setPrinterTemperature(printerId, heater, target),
                                    { target },
                                    (result) => {
                                      if (result.kind === "success") clear();
                                      setOutcomes((previous) => ({
                                        ...previous,
                                        [panel]:
                                          result.kind === "success"
                                            ? { kind: "success", message: { target } }
                                            : result,
                                      }));
                                    },
                                  )
                                }
                              />
                            );
                          }
                        : undefined
                    }
                  />
                  {availability.moonraker && printer.access.can_control && (
                    <ThermalPresets
                      disabled={!availability.idle || commandsBusy}
                      activePrint={activeState !== null}
                      preheat={preheat}
                      cooldown={cooldown}
                      pending={machineBusy === "thermal-presets"}
                      receipt={receipts["thermal-presets"]}
                    />
                  )}
                </section>
                {bambu && (
                  <PrinterRecentRuns
                    printerId={printer.id}
                    jobs={jobs}
                    inventory={artifactInventory}
                    jobsHref={tabUrl("jobs")}
                  />
                )}
              </div>
              {availability.moonraker && (
                <PrinterControls
                  printer={printer}
                  snapshot={snapshot}
                  live={telemetry === "live"}
                  busy={commandsBusy}
                  pending={machineBusy}
                  receipts={receipts}
                  setup={machineSetup}
                  materialsHref={
                    printer.access.can_print || printer.access.can_admin
                      ? tabUrl("materials")
                      : undefined
                  }
                  run={machineAction}
                />
              )}
              {!bambu && statusRail}
            </div>
          )}

          {activeTab === "telemetry" && (
            <div className="printer-workbench" data-layout="telemetry">
              <div className="printer-workbench-column">
                <PrinterTelemetryHistory key={printerId} printerId={printerId} jobs={jobs} />
              </div>
              <PrinterEnergyPanel printerId={printerId} canView={printer.access.can_view} />
            </div>
          )}
          {activeTab === "files" && (
            <PrinterFiles
              printer={printer}
              files={printerFiles}
              activeFilename={runningPrint?.filename}
              authBlockReason={auth.blockReason}
              startingId={startingFileId}
              deletingId={deletingFileId}
              syncing={syncingFiles}
              onSync={syncFiles}
              onStart={(file) => {
                if (
                  bambu &&
                  file.plate_index != null &&
                  file.remote_filename.toLowerCase().endsWith(".3mf")
                ) {
                  setStartTarget(file);
                } else {
                  void startRemoteFile(file);
                }
              }}
              onDelete={deleteRemoteFile}
              onOpenJobs={() => setActiveTab("jobs")}
              notes={
                ((!bambu && printer.capabilities.support_notes.length > 0) ||
                  (printer.last_error && printer.status === "offline")) && (
                  <div className="printer-explorer-provider-notes">
                    {!bambu && <PrinterProviderNotes printer={printer} />}
                    {printer.last_error && printer.status === "offline" && (
                      <p className="text-sm text-destructive">
                        {uiText(
                          "Could not connect to the printer. Check its address and network connection, then retry.",
                        )}
                      </p>
                    )}
                  </div>
                )
              }
            />
          )}

          {activeTab === "cameras" && cameraCatalog && (
            <div className="max-w-4xl">
              <CameraViewer printer={printerId} cameras={cameraCatalog.cameras} />
            </div>
          )}

          {(settingsVisited || activeTab === "settings") && printer.access.can_admin && (
            <div hidden={activeTab !== "settings"}>
              <RetainedPrinterSettings
                printer={printer}
                canEdit={printer.access.can_admin}
                key={printer.id}
                onDiagnostics={showDiagnostics}
                onMaintenance={showMaintenance}
              />
            </div>
          )}
          {activeTab === "settings" && cameraCatalog && canManageCameras && (
            <div id="camera-settings" className="max-w-4xl">
              <CameraSettings
                printer={printerId}
                provider={printer.provider}
                catalog={cameraCatalog}
              />
            </div>
          )}

          {(activeTab === "materials" || activeTab === "maintenance") && (
            <PrinterServiceWorkspace
              printer={printer}
              section={activeTab}
              onRoutingChanged={() => void resources.refresh(printerKeys.detail(printerId))}
            />
          )}

          {activeTab === "jobs" && (
            <div className="space-y-4">
              <PrintInsights printerId={printerId} />
              <StableJobHistory printer={printer} jobs={jobs} files={printerFiles} />
            </div>
          )}

          {activeTab === "config" &&
            printer.provider === "moonraker" &&
            printer.access.can_admin && (
              <PrinterConfigWorkspace
                key={printerId}
                printerId={printerId}
                data={moonrakerConfig}
                error={resources.configError ? userMessage(resources.configError) : null}
                loading={loadingConfig}
                onRefresh={() => void loadMoonrakerConfig()}
                onCopy={(data) => void copyProviderJson(data)}
              />
            )}

          {activeTab === "diagnostics" && (
            <PrinterDiagnosticsPanel
              printer={printer}
              result={diagnostics}
              checkedAt={resources.diagnosticsCheckedAt}
              error={resources.diagnosticsError ? userMessage(resources.diagnosticsError) : null}
              running={checkingDiagnostics}
              onRun={() => void loadDiagnostics()}
              onCopy={diagnostics ? () => void copyProviderJson(diagnostics) : undefined}
            />
          )}
        </div>
      </>
    </Localized>
  );
}

// Neither the retained settings draft nor the history table consumes
// live sensor frames. Both still subscribe to their own data and locale.
const RetainedPrinterSettings = memo(PrinterSettings);
const StableJobHistory = memo(PrinterJobHistory);

async function copyProviderJson(data: ProviderJsonObject | PrinterDiagnostics) {
  try {
    const text = JSON.stringify(data, null, 2);
    if (text === undefined) throw new Error("provider_json_missing");
    await copyText(text);
    toast.success(uiText("migration.copied"));
  } catch {
    toast.error(uiText("Could not copy JSON."));
  }
}

function PrinterProviderNotes({ printer }: { printer: PrinterRead }) {
  if (!printer.capabilities.support_notes.length) return null;
  return (
    <section
      aria-label={uiText("Provider support")}
      className="space-y-1 border-l-2 border-border pl-3 text-xs text-muted-foreground"
    >
      {printer.capabilities.support_notes.map((note) => (
        <p key={note}>{knownUiText(note)}</p>
      ))}
    </section>
  );
}

function PrinterStatusRail({
  printer,
  chamber,
  cardPresent,
  setup,
  reportsMaterials,
  connectionLabel,
  live,
  openMaterials,
  openSettings,
  inspection,
  fan,
}: {
  printer: PrinterRead;
  chamber?: number;
  cardPresent?: boolean;
  setup: ReturnType<typeof useMachineSetup>;
  reportsMaterials: boolean;
  connectionLabel: string;
  live: boolean;
  openMaterials: () => void;
  openSettings: () => void;
  inspection: React.ReactNode;
  fan: React.ReactNode;
}) {
  return (
    <aside className="printer-workbench-column">
      <MachineIdentity
        printer={printer}
        status={connectionLabel}
        nozzle={setup.nozzle}
        summary={{
          chamber,
          cardPresent,
          live,
          openSettings: printer.access.can_admin ? openSettings : undefined,
        }}
      />
      {inspection}
      {printer.provider !== "moonraker" && (reportsMaterials || printer.access.can_print) && (
        <MachineMaterials
          setup={setup}
          reportsMaterials={reportsMaterials}
          openMaterials={
            printer.access.can_print || printer.access.can_admin ? openMaterials : undefined
          }
        />
      )}
      {fan && <div className="printer-desk-section">{fan}</div>}
    </aside>
  );
}

function StatusMetric({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="break-words font-mono text-sm font-semibold tabular-nums">{value}</div>
    </div>
  );
}

function ControlButton({
  onClick,
  disabled,
  icon: Icon,
  label,
  destructive,
}: {
  onClick: () => void;
  disabled?: boolean;
  icon: React.ComponentType<{ className?: string }>;
  label: string;
  destructive?: boolean;
}) {
  useUiLocale();
  return (
    <Button
      size="sm"
      variant={destructive ? "danger" : "default"}
      onClick={onClick}
      disabled={disabled}
    >
      <Icon className="size-3.5" aria-hidden="true" />
      {label}
    </Button>
  );
}
