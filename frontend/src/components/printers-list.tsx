"use client";

import {
  PrinterConnectionFields,
  type MonitorCredentials,
} from "@/components/printer-connection-fields";
import { NO_PRINTER_SECRETS, printerConnection } from "@/components/printer-credentials";
import { PrinterCredentialFields } from "@/components/printer-credential-fields";
import { PrinterReleaseChoice } from "@/components/printer-release-choice";
import { FleetAnalytics } from "@/components/fleet-analytics";
import { useQueryClient } from "@tanstack/react-query";
import { queryKeys } from "@/lib/query-client";
import {
  useCameraCatalog,
  useFleetCameraPrinters,
  CameraViewer,
} from "@/features/printers/cameras";
import { usePrinterSettingsCommand } from "@/features/printers/settings-edit";
import { PrinterSettingsReview } from "@/features/printers/settings-review";

import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { lazy, Suspense, useId, useMemo, useRef, useState } from "react";
import type { OutletChange } from "@/features/printers/energy";
import {
  FoundCount,
  FoundPrinters,
  candidateDetail,
  candidateName,
  connectionProblem,
  listedModel,
  setupKindOf,
} from "@/features/printers/discovery";
import { useOctoPrintKey } from "@/features/printers/octoprint-key";
import { testPrinterConnection, type DiscoveredPrinter } from "@/lib/api/printer-discovery";
import { PrinterRead, type FleetSpoolLevel, type PrinterCreate } from "@/types";
import { useObservedText } from "@/features/printers/observed";
import { FLEET_LIVE_REFRESH_MS, usePrinterCatalogCommands } from "@/features/printers/queries";
import { useFleetSpoolLevels, useFleetSummary, usePrinters } from "@/lib/queries";
import { toast } from "@/lib/toast";
import { useAuth } from "@/lib/auth-context";
import {
  PRINTER_MODEL_OPTIONS,
  PRINTER_SETUP_OPTIONS,
  asksForBedRelease,
  canSchedulePrinter,
  setupProviderFields,
  type PrinterSetupKind,
} from "@/lib/printer-providers";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/error-state";
import { userMessage } from "@/lib/errors";
import { NoMatchingPrinters, NoPrinters } from "@/components/printers-empty";
import { Button } from "@/components/ui/button";
import { FieldErrors } from "@/components/ui/field-errors";
import { useFormValidation } from "@/lib/form-validation";
import { FormField } from "@/components/ui/form-field";
import { Input, inputClasses } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { PageHeader } from "@/components/ui/page-header";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { TabBar } from "@/components/ui/tabs";
import { Localized } from "@/components/ui/localized";
import { useOptionalI18n } from "@/lib/i18n";
import { translateUiText } from "@/lib/locale";
import {
  groupOptionName,
  groupOptionValue,
  printerGroup,
  readFleetScope,
  writeFleetScope,
  type FleetScope,
} from "@/components/fleet-scope";
import { FleetQueuePanel, type FleetQueueView } from "@/components/fleet-panels";
import { FleetMaintenance } from "@/features/printers/care";
import { usePrinterArtworkPreference } from "@/lib/printer-card-display";
import { formatNumber } from "@/lib/format";
import { FleetPrinterCard } from "@/components/fleet-printer-card";
import { FleetMetrics } from "@/components/fleet-metrics";
import {
  isReady,
  liveStatus,
  needsAttention,
  STATUS_PRIORITY,
} from "@/components/fleet-printer-state";
import { Check, Layers, Plus, RefreshCw, Search } from "lucide-react";
import { Printer3D } from "@/components/ui/printer-3d";

const FleetAddJobDialog = lazy(() =>
  import("./fleet-add-job").then((module) => ({ default: module.FleetAddJobDialog })),
);

const PrinterOutletSettings = lazy(() =>
  import("@/features/printers/energy").then((module) => ({
    default: module.PrinterOutletSettings,
  })),
);
const PrinterConnectionForm = lazy(() =>
  import("./printer-settings/printer-settings").then((module) => ({
    default: module.PrinterSettings,
  })),
);

const FLEET_GROUPING_KEY = "printstash.fleet.group-printers";

const FLEET_VIEWS = ["fleet", "queue", "maintenance", "analytics"] as const;
type FleetView = (typeof FLEET_VIEWS)[number];

/** Unknown or missing `tab` values open the fleet, the page's home view. */
function fleetView(tab: string | null): FleetView {
  return FLEET_VIEWS.find((view) => view === tab) ?? "fleet";
}

const NO_LEVELS: ReadonlyMap<string, FleetSpoolLevel> = new Map();

function groupPrinters(printers: PrinterRead[]) {
  const groups = new Map<string | null, PrinterRead[]>();
  for (const printer of printers) {
    const name = printerGroup(printer);
    const members = groups.get(name);
    if (members) members.push(printer);
    else groups.set(name, [printer]);
  }
  return [...groups.entries()].sort(([a], [b]) => {
    if (a === null) return 1;
    if (b === null) return -1;
    return a.localeCompare(b);
  });
}

/** Resolve a <select> value back to the setup kind it was rendered from. */
function parseSetupKind(value: string): PrinterSetupKind | null {
  return PRINTER_SETUP_OPTIONS.find((option) => option.value === value)?.value ?? null;
}

function levelsByPrinter(levels: readonly FleetSpoolLevel[]) {
  const byPrinter = new Map<number, Map<string, FleetSpoolLevel>>();
  for (const level of levels) {
    const slots = byPrinter.get(level.printer_id) ?? new Map<string, FleetSpoolLevel>();
    slots.set(level.slot_key, level);
    byPrinter.set(level.printer_id, slots);
  }
  return byPrinter;
}

export function PrintersPage() {
  const { deletePrinter } = usePrinterCatalogCommands();
  const queryClient = useQueryClient();
  useUiLocale();
  const { user } = useAuth();
  const cameraPrinters = useFleetCameraPrinters(Boolean(user));
  const [cameraTarget, setCameraTarget] = useState<PrinterRead | null>(null);
  const locale = useOptionalI18n()?.locale ?? "en";
  // Shared printers cache: catalog commands invalidate
  // queryKeys.printers, so this list refetches itself after add/delete.
  const printersQuery = usePrinters({ refetchInterval: 15_000 });
  const printers = useMemo(() => printersQuery.data ?? [], [printersQuery.data]);
  const permittedPrinters = useMemo(
    () => printers.filter((printer) => printer.access.can_print),
    [printers],
  );
  const loading = printersQuery.isLoading;
  const [addOpen, setAddOpen] = useState(false);
  const [addJobOpen, setAddJobOpen] = useState(false);
  const settingsFormId = useId();
  const [settingsFooter, setSettingsFooter] = useState<HTMLDivElement | null>(null);
  const [settingsTarget, setSettingsTarget] = useState<PrinterRead | null>(null);
  // The outlet change picked in the connection editor, applied on its Save.
  const [outlet, setOutlet] = useState<OutletChange>(null);
  const [savingSettings, setSavingSettings] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<PrinterRead | null>(null);
  const [modelTarget, setModelTarget] = useState<PrinterRead | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const artworkPreference = usePrinterArtworkPreference();
  const [grouped, setGrouped] = useState(() => {
    try {
      return localStorage.getItem(FLEET_GROUPING_KEY) === "true";
    } catch {
      return false;
    }
  });
  const searchParams = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  // The URL owns the tab so a reload or shared link reopens the same view.
  const requestedView = fleetView(searchParams.get("tab"));
  const scope = useMemo(() => readFleetScope(searchParams), [searchParams]);
  const selectedGroup = scope.group;
  function replaceSearch(target: URLSearchParams) {
    router.replace(target.size ? `${pathname}?${target}` : pathname, { resetScroll: false });
  }
  function setActiveView(next: FleetView) {
    const target = new URLSearchParams(searchParams);
    target.delete("job");
    target.delete("printer");
    if (next === "fleet") target.delete("tab");
    else target.set("tab", next);
    replaceSearch(target);
  }
  function setScope(next: FleetScope) {
    const target = new URLSearchParams(searchParams);
    writeFleetScope(target, next);
    replaceSearch(target);
  }
  const [queueView, setQueueView] = useState<FleetQueueView>(
    searchParams.get("queue") === "recent" ? "recent" : "queued",
  );
  const [healthFilter, setHealthFilter] = useState<"ready" | "attention" | null>(null);
  const canSeeQueue = Boolean(user?.is_superuser || permittedPrinters.length);
  const queuePrinters = useMemo(
    () => permittedPrinters.filter(canSchedulePrinter),
    [permittedPrinters],
  );
  const addJob =
    queuePrinters.length || printers.length === 0 ? () => setAddJobOpen(true) : undefined;
  const manageablePrinters = printers.filter((printer) => printer.access.can_admin);
  const canManagePrinters = Boolean(user?.is_superuser || manageablePrinters.length);
  const viewAllowed = {
    fleet: true,
    analytics: Boolean(user?.is_superuser),
    queue: canSeeQueue,
    maintenance: canManagePrinters,
  } satisfies Record<FleetView, boolean>;
  const activeView = viewAllowed[requestedView] ? requestedView : "fleet";
  const summaryQuery = useFleetSummary({
    refetchInterval: activeView === "fleet" ? FLEET_LIVE_REFRESH_MS : undefined,
  });
  const summary = summaryQuery.data;
  const fleetRows = useMemo(
    () => new Map(summary?.printers.map((row) => [row.printer_id, row])),
    [summary],
  );
  const hasTrackedSpools = Boolean(
    summary?.printers.some((row) =>
      row.loaded_material_slots?.some((slot) => slot.spool_id != null),
    ),
  );
  const levelsQuery = useFleetSpoolLevels({ enabled: activeView === "fleet" && hasTrackedSpools });
  const spoolLevels = useMemo(
    () => levelsByPrinter(levelsQuery.data?.levels ?? []),
    [levelsQuery.data],
  );
  const visiblePrinters = useMemo(
    () =>
      printers
        .filter((printer) => {
          const row = fleetRows.get(printer.id);
          return (
            (selectedGroup === null || groupOptionValue(printerGroup(printer)) === selectedGroup) &&
            (healthFilter === null ||
              (healthFilter === "ready" && isReady(printer, row)) ||
              (healthFilter === "attention" && needsAttention(printer, row)))
          );
        })
        .sort(
          (a, b) =>
            STATUS_PRIORITY[liveStatus(a, fleetRows.get(a.id))] -
              STATUS_PRIORITY[liveStatus(b, fleetRows.get(b.id))] || a.name.localeCompare(b.name),
        ),
    [printers, fleetRows, selectedGroup, healthFilter],
  );
  const printerGroups = useMemo(() => groupPrinters(printers), [printers]);
  const visibleGroups = useMemo(
    () => (grouped ? groupPrinters(visiblePrinters) : []),
    [grouped, visiblePrinters],
  );
  const attentionCount = printers.filter((printer) =>
    needsAttention(printer, fleetRows.get(printer.id)),
  ).length;
  const readyCount = printers.filter((printer) =>
    isReady(printer, fleetRows.get(printer.id)),
  ).length;
  function openQueue(view: FleetQueueView) {
    setQueueView(view);
    setActiveView("queue");
  }

  function toggleGrouping() {
    const next = !grouped;
    setGrouped(next);
    try {
      localStorage.setItem(FLEET_GROUPING_KEY, String(next));
    } catch {
      // The current page still applies the layout if storage is unavailable.
    }
  }

  function renderCards(list: PrinterRead[]) {
    return list.map((printer) => (
      <FleetPrinterCard
        key={printer.id}
        printer={printer}
        row={fleetRows.get(printer.id)}
        levels={spoolLevels.get(printer.id) ?? NO_LEVELS}
        artworkPreference={artworkPreference}
        grouped={grouped}
        onSettings={setSettingsTarget}
        onCamera={
          cameraPrinters.data?.includes(printer.id) ? () => setCameraTarget(printer) : undefined
        }
        onRemove={setDeleteTarget}
        onEditModel={setModelTarget}
      />
    ));
  }

  async function confirmDelete() {
    if (!deleteTarget) return;
    const printer = deleteTarget;
    setDeleteBusy(true);
    try {
      await deletePrinter(printer.id);
      toast.success(uiText('Printer "{value1}" removed', { value1: String(printer.name) }));
      setDeleteTarget(null);
    } catch (e) {
      toast.error(e);
    } finally {
      setDeleteBusy(false);
    }
  }

  return (
    <Localized>
      <>
        {addJobOpen && (
          <Suspense fallback={null}>
            <FleetAddJobDialog
              open
              onClose={() => setAddJobOpen(false)}
              printers={queuePrinters}
              scope={scope}
            />
          </Suspense>
        )}
        <ConfirmModal
          open={!!deleteTarget}
          onClose={() => setDeleteTarget(null)}
          onConfirm={confirmDelete}
          busy={deleteBusy}
          title={uiText("Remove printer?")}
          description={
            deleteTarget
              ? uiText('"{value1}" will be removed from PrintStash.', {
                  value1: String(deleteTarget.name),
                })
              : uiText("This printer will be removed from PrintStash.")
          }
          confirmLabel={uiText("Remove")}
        />
        <div className="@container/fleet flex w-full min-w-0 flex-col gap-4">
          <PageHeader
            title={uiText("Printers")}
            description={uiText(
              activeView === "queue"
                ? "Route saved G-code and follow jobs across the fleet."
                : activeView === "maintenance"
                  ? "maintenance.subtitle"
                  : "Live activity, queued work and maintenance in one place.",
            )}
            actions={
              <>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    void printersQuery.refetch();
                    void summaryQuery.refetch();
                    void queryClient.invalidateQueries({ queryKey: queryKeys.fleetQueue });
                  }}
                >
                  <RefreshCw className="h-4 w-4" aria-hidden />
                  {uiText("Refresh")}
                </Button>
                {activeView === "queue" ? (
                  addJob && (
                    <Button size="sm" onClick={addJob} disabled={queuePrinters.length === 0}>
                      <Plus className="h-4 w-4" aria-hidden />
                      {uiText("Add to queue")}
                    </Button>
                  )
                ) : (
                  <>
                    <FoundCount onOpen={() => setAddOpen(true)} />
                    <Button
                      size="sm"
                      onClick={() => setAddOpen(true)}
                      disabled={!user?.is_superuser}
                    >
                      <Plus className="h-4 w-4" aria-hidden />
                      {uiText(user?.is_superuser ? "Add printer" : "Admin required")}
                    </Button>
                  </>
                )}
              </>
            }
          />

          <div className="flex flex-col items-stretch gap-5">
            <TabBar
              variant="framed"
              tabs={[
                { key: "fleet", label: translateUiText(locale, "Fleet") },
                ...(user?.is_superuser
                  ? [{ key: "analytics" as const, label: uiText("fleet.analytics") }]
                  : []),
                ...(canSeeQueue
                  ? [{ key: "queue" as const, label: translateUiText(locale, "Queue") }]
                  : []),
                ...(canManagePrinters
                  ? [
                      {
                        key: "maintenance" as const,
                        label: translateUiText(locale, "Maintenance"),
                      },
                    ]
                  : []),
              ]}
              active={activeView}
              onChange={setActiveView}
              className="self-start"
            />
            {activeView === "fleet" && printers.length > 0 && (
              <section
                aria-label={uiText("Fleet summary")}
                className="@container/fleet flex flex-wrap items-center justify-between gap-3"
              >
                <FleetMetrics
                  readyCount={readyCount}
                  attentionCount={attentionCount}
                  summary={summary}
                  healthFilter={healthFilter}
                  onHealthFilter={setHealthFilter}
                  openQueue={canSeeQueue ? openQueue : undefined}
                />
                <div className="flex min-w-0 max-w-full flex-wrap items-center gap-3 @max-[24rem]/fleet:w-full">
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    aria-pressed={grouped}
                    onClick={toggleGrouping}
                    className="aria-pressed:bg-accent aria-pressed:text-accent-foreground dark:aria-pressed:bg-surface-bright"
                  >
                    {grouped ? (
                      <Check className="h-4 w-4" aria-hidden />
                    ) : (
                      <Layers className="h-4 w-4" aria-hidden />
                    )}
                    {uiText("Group printers")}
                  </Button>
                  <select
                    aria-label={uiText("Group")}
                    value={selectedGroup ?? ""}
                    onChange={(event) =>
                      setScope({ printer: null, group: event.target.value || null })
                    }
                    className="min-h-8 w-44 min-w-0 px-2.5 py-1 text-sm text-foreground wrap-anywhere @max-[24rem]/fleet:flex-[1_1_10rem]"
                  >
                    <option value="">{uiText("All groups")}</option>
                    {printerGroups.map(([name]) => (
                      <option key={groupOptionValue(name)} value={groupOptionValue(name)}>
                        {name ?? uiText("Ungrouped")}
                      </option>
                    ))}
                    {selectedGroup !== null &&
                      !printerGroups.some(([name]) => groupOptionValue(name) === selectedGroup) && (
                        <option value={selectedGroup}>
                          {groupOptionName(selectedGroup) ?? uiText("Ungrouped")}
                        </option>
                      )}
                  </select>
                </div>
              </section>
            )}
          </div>

          {activeView === "fleet" && (
            <>
              {summaryQuery.isError && (
                <p role="status" className="text-xs text-muted-foreground">
                  {uiText("Fleet job data unavailable")}
                </p>
              )}

              {loading ? (
                <div className="grid animate-panel-in grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
                  {Array.from({ length: 3 }).map((_, i) => (
                    <div key={i} className="bg-card border border-border rounded-lg p-5 space-y-3">
                      <Skeleton className="h-5 w-32" />
                      <Skeleton className="h-4 w-48" />
                      <Skeleton className="h-4 w-24" />
                    </div>
                  ))}
                </div>
              ) : printersQuery.isError ? (
                <ErrorState
                  layout="block"
                  className="animate-panel-in rounded-lg border border-border bg-card"
                  message={uiText("Printers could not be loaded.")}
                  retryLabel={uiText("Retry")}
                  retrying={printersQuery.isFetching}
                  onRetry={() => void printersQuery.refetch()}
                />
              ) : printers.length === 0 ? (
                <NoPrinters onAdd={user?.is_superuser ? () => setAddOpen(true) : null} />
              ) : (
                <div className="min-w-0">
                  {visiblePrinters.length === 0 ? (
                    <NoMatchingPrinters
                      onClear={() => {
                        setHealthFilter(null);
                        setScope({ printer: null, group: null });
                      }}
                    />
                  ) : grouped ? (
                    <div className="flex flex-wrap items-start gap-5 pt-2">
                      {visibleGroups.map(([name, members]) => {
                        const label = name ?? uiText("Ungrouped");
                        return (
                          <section
                            key={groupOptionValue(name)}
                            aria-label={label}
                            className="relative w-fit max-w-full rounded-xl border-2 border-dotted border-border-strong bg-card/35 p-3 sm:p-4"
                          >
                            <h2 className="absolute inset-x-3 top-0 -translate-y-1/2 text-xs font-medium">
                              <span className="inline-flex max-w-full items-center gap-1.5 rounded-sm bg-background px-1.5">
                                <span className="min-w-0 truncate">{label}</span>
                                <span className="shrink-0 tabular-nums text-muted-foreground">
                                  {formatNumber(members.length)}
                                </span>
                              </span>
                            </h2>
                            <div className="flex min-w-0 flex-wrap gap-4">
                              {renderCards(members)}
                            </div>
                          </section>
                        );
                      })}
                    </div>
                  ) : (
                    <div className="grid min-w-0 gap-4 grid-cols-[repeat(auto-fit,minmax(min(100%,26rem),1fr))]">
                      {renderCards(visiblePrinters)}
                    </div>
                  )}
                </div>
              )}
            </>
          )}

          {activeView === "analytics" && <FleetAnalytics />}
          {activeView === "queue" && (
            <FleetQueuePanel
              initialView={queueView}
              onAdd={addJob}
              printers={printers}
              scope={scope}
              onScopeChange={setScope}
            />
          )}
          {activeView === "maintenance" && (
            <FleetMaintenance
              printers={manageablePrinters}
              onPrintersChanged={() => {
                void printersQuery.refetch();
              }}
            />
          )}

          <Modal
            open={settingsTarget !== null}
            onClose={() => setSettingsTarget(null)}
            title={uiText("Edit printer connection")}
            description={settingsTarget?.name}
            footer={<div ref={setSettingsFooter} className="contents" />}
          >
            {settingsTarget && (
              <Suspense fallback={<Skeleton className="h-52 w-full" />}>
                <PrinterConnectionForm
                  printer={settingsTarget}
                  canEdit={settingsTarget.access.can_admin}
                  modalActions={{
                    formId: settingsFormId,
                    target: settingsFooter,
                    saveBlocked: outlet === "blocked",
                    saving: savingSettings,
                    setSaving: setSavingSettings,
                  }}
                  onCancel={() => setSettingsTarget(null)}
                  onSaved={() => setSettingsTarget(null)}
                  afterSave={outlet && outlet !== "blocked" ? outlet.commit : undefined}
                  onRemove={() => {
                    setDeleteTarget(settingsTarget);
                    setSettingsTarget(null);
                  }}
                />
                {/* Outside the connection form: the outlet editor submits its own form. */}
                <PrinterOutletSettings
                  printerId={settingsTarget.id}
                  saving={savingSettings}
                  onChange={setOutlet}
                />
              </Suspense>
            )}
          </Modal>
          {cameraTarget && (
            <FleetCameraDialog
              key={cameraTarget.id}
              printer={cameraTarget}
              onClose={() => setCameraTarget(null)}
            />
          )}
          {modelTarget && (
            <PrinterModelEditor
              key={modelTarget.id}
              printer={modelTarget}
              onClose={() => setModelTarget(null)}
            />
          )}
          {addOpen && user?.is_superuser && (
            <AddPrinterModal
              onClose={() => setAddOpen(false)}
              onCreated={() => {
                // createPrinter already invalidated queryKeys.printers; just close.
                setAddOpen(false);
              }}
            />
          )}
        </div>
      </>
    </Localized>
  );
}

function FleetCameraDialog({ printer, onClose }: { printer: PrinterRead; onClose: () => void }) {
  const cameras = useCameraCatalog(printer.id);
  return (
    <Modal open onClose={onClose} title={printer.name} className="sm:max-w-3xl">
      {cameras.isError ? (
        <ErrorState message={userMessage(cameras.error)} onRetry={() => void cameras.refetch()} />
      ) : cameras.data ? (
        <CameraViewer printer={printer.id} cameras={cameras.data.cameras} />
      ) : (
        <Skeleton className="aspect-video w-full" />
      )}
    </Modal>
  );
}

const OTHER_MODEL_OPTION = "__other__";

function PrinterModelEditor({
  printer: initialPrinter,
  onClose,
}: {
  printer: PrinterRead;
  onClose: () => void;
}) {
  const [printer, setPrinter] = useState(initialPrinter);
  const command = usePrinterSettingsCommand(printer.id);
  const displayModel = printer.model_name || printer.detected_model;
  const [selected, setSelected] = useState(() =>
    displayModel && PRINTER_MODEL_OPTIONS.includes(displayModel)
      ? displayModel
      : displayModel
        ? OTHER_MODEL_OPTION
        : "",
  );
  const [customValue, setCustomValue] = useState(
    displayModel && !PRINTER_MODEL_OPTIONS.includes(displayModel) ? displayModel : "",
  );
  const saving = command.busy;

  async function save(revised = false, chosen?: string) {
    const modelName = chosen ?? (selected === OTHER_MODEL_OPTION ? customValue.trim() : selected);
    if (!modelName) return;
    try {
      await command.save(printer, { model_name: modelName }, revised);
      onClose();
    } catch (err) {
      if (!(err instanceof Error && err.name === "AbortError")) toast.error(err);
    }
  }

  return (
    <div>
      <PrinterModelPicker
        key={`${printer.edit_epoch}:${printer.edit_version}`}
        selected={selected}
        customValue={customValue}
        saving={saving}
        blocked={command.blocked}
        onSelectedChange={setSelected}
        onCustomValueChange={setCustomValue}
        onClose={onClose}
        onSave={(chosen) => {
          if (chosen) {
            setSelected(chosen);
          }
          void save(false, chosen);
        }}
      >
        <PrinterSettingsReview
          canSave={Boolean(selected && (selected !== OTHER_MODEL_OPTION || customValue.trim()))}
          state={command.state}
          original={printer}
          onReview={() => {
            void command.review().catch((err) => {
              if (!(err instanceof Error && err.name === "AbortError")) toast.error(err);
            });
          }}
          onAdopt={() => {
            const latest = command.adopt();
            setPrinter(latest);
            const model = latest.model_name || latest.detected_model;
            setSelected(
              model && PRINTER_MODEL_OPTIONS.includes(model)
                ? model
                : model
                  ? OTHER_MODEL_OPTION
                  : "",
            );
            setCustomValue(model && !PRINTER_MODEL_OPTIONS.includes(model) ? model : "");
          }}
          onSave={() => {
            void save(true);
          }}
        />
      </PrinterModelPicker>
    </div>
  );
}

const MODEL_BRANDS = [
  "Bambu Lab",
  "Prusa",
  "Elegoo",
  "Creality",
  "Voron",
  "RatRig",
  "Sovol",
  "Snapmaker",
  "Anycubic",
  "Flashforge",
  "UltiMaker",
  "Qidi",
];

/** Group model names under their manufacturer, in the list's own order. */
function groupModelsByBrand(models: string[]): [string, string[]][] {
  const groups = new Map<string, string[]>();
  for (const model of models) {
    const brand =
      MODEL_BRANDS.find((name) => model.startsWith(`${name} `) || model === name) ??
      model.split(" ")[0]!;
    groups.set(brand, [...(groups.get(brand) ?? []), model]);
  }
  return [...groups];
}

function PrinterModelPicker({
  selected,
  customValue,
  saving,
  blocked,
  children,
  onSelectedChange,
  onCustomValueChange,
  onClose,
  onSave,
}: {
  selected: string;
  customValue: string;
  saving: boolean;
  blocked: boolean;
  children: React.ReactNode;
  onSelectedChange: (model: string) => void;
  onCustomValueChange: (value: string) => void;
  onClose: () => void;
  onSave: (model?: string) => void;
}) {
  useUiLocale();
  const [query, setQuery] = useState("");
  const [custom, setCustom] = useState(false);
  const [manufacturer, setManufacturer] = useState("");
  const models = PRINTER_MODEL_OPTIONS.filter((model) =>
    model.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()),
  );
  const groups = groupModelsByBrand(models);
  const modelHintId = useId();
  return (
    <Localized>
      <Modal
        open
        onClose={onClose}
        title={custom ? uiText("Custom printer model") : uiText("Choose printer model")}
        description={
          custom
            ? uiText("Describe a printer that is not in the model list.")
            : uiText("Choose the hardware model for this connection.")
        }
        className="max-w-160"
        footer={
          <>
            <Button variant="outline" disabled={saving} onClick={onClose}>
              {uiText("Back to printer")}
            </Button>
            {custom ? (
              <Button
                loading={saving}
                disabled={!customValue.trim() || blocked}
                onClick={() =>
                  onSave([manufacturer.trim(), customValue.trim()].filter(Boolean).join(" "))
                }
              >
                {uiText("Use this model")}
              </Button>
            ) : (
              <Button
                variant="outline"
                disabled={saving || blocked}
                onClick={() => {
                  setCustom(true);
                  onSelectedChange(OTHER_MODEL_OPTION);
                }}
              >
                {uiText("Use custom model")}
              </Button>
            )}
          </>
        }
      >
        {custom ? (
          <div className="space-y-4">
            <h3 className="text-field font-semibold">{uiText("Hardware")}</h3>
            <FormField label={uiText("Manufacturer")}>
              <Input
                value={manufacturer}
                onChange={(event) => setManufacturer(event.target.value)}
                disabled={saving}
              />
            </FormField>
            <FormField
              label={uiText("Model")}
              hint={uiText("Enter the model printed on the machine.")}
              hintId={modelHintId}
            >
              <Input
                autoFocus
                value={customValue}
                aria-describedby={modelHintId}
                onChange={(event) => onCustomValueChange(event.target.value)}
                disabled={saving}
                required
              />
            </FormField>
          </div>
        ) : (
          <>
            <div className="relative">
              <Search
                aria-hidden="true"
                className="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
              />
              <Input
                autoFocus
                type="search"
                aria-label={uiText("Search manufacturer / model")}
                placeholder={uiText("Search manufacturer / model")}
                disabled={saving}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                className="ps-9"
              />
            </div>
            <div className="mt-3 max-h-96 space-y-4 overflow-y-auto pe-1">
              {groups.length ? (
                groups.map(([brand, brandModels]) => (
                  <section key={brand} aria-label={brand}>
                    <h3 className="px-2 pb-1 text-xs font-medium text-muted-foreground">{brand}</h3>
                    <ul className="space-y-0.5">
                      {brandModels.map((model) => (
                        <li key={model}>
                          <button
                            type="button"
                            disabled={saving || blocked}
                            aria-pressed={selected === model}
                            onClick={() => {
                              onSelectedChange(model);
                              onSave(model);
                            }}
                            className="flex min-h-10 w-full items-center justify-between gap-3 rounded-md px-3 py-2 text-left text-sm hover:bg-muted focus-visible:bg-accent focus-visible:outline-none disabled:pointer-events-none disabled:opacity-60 aria-pressed:bg-accent aria-pressed:text-accent-foreground aria-pressed:font-medium"
                          >
                            {model}
                            {selected === model && (
                              <Check aria-hidden="true" className="size-4 shrink-0 text-primary" />
                            )}
                          </button>
                        </li>
                      ))}
                    </ul>
                  </section>
                ))
              ) : (
                <p className="py-4 text-sm text-muted-foreground">
                  {uiText("No printer models match your search.")}
                </p>
              )}
            </div>
          </>
        )}
        {children}
      </Modal>
    </Localized>
  );
}

function ChosenPrinter({
  printer,
  disabled,
  onEdit,
  onChooseAnother,
}: {
  printer: DiscoveredPrinter;
  disabled: boolean;
  onEdit: (() => void) | null;
  onChooseAnother: () => void;
}) {
  return (
    <div className="mb-5 flex items-center gap-3 rounded-md border border-border bg-muted/30 p-3">
      <Printer3D className="size-5 shrink-0 text-muted-foreground" aria-hidden />
      <p className="min-w-0 flex-1 wrap-anywhere text-sm">{candidateDetail(printer)}</p>
      {onEdit && (
        <Button type="button" variant="ghost" size="sm" disabled={disabled} onClick={onEdit}>
          {uiText("printerDiscovery.editDetails")}
        </Button>
      )}
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={disabled}
        onClick={onChooseAnother}
      >
        {uiText("printerDiscovery.chooseAnother")}
      </Button>
    </div>
  );
}

function AddPrinterModal({ onClose, onCreated }: { onClose: () => void; onCreated: () => void }) {
  const formId = useId();
  const { createPrinter } = usePrinterCatalogCommands();
  useUiLocale();
  const [name, setName] = useState("");
  const [modelChoiceOpen, setModelChoiceOpen] = useState(false);
  const [modelChoice, setModelChoice] = useState("");
  const [customModel, setCustomModel] = useState("");
  const [modelName, setModelName] = useState("");
  const [setupKind, setSetupKind] = useState<PrinterSetupKind>("moonraker");
  const [url, setUrl] = useState("");
  const setup = setupProviderFields(setupKind);
  const [credentials, setCredentials] = useState<MonitorCredentials>({});
  const [secrets, setSecrets] = useState(NO_PRINTER_SECRETS);
  const [notes, setNotes] = useState("");
  const [releaseRequired, setReleaseRequired] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const submittingRef = useRef(false);
  const [err, setErr] = useState<string | null>(null);
  const explain = useObservedText();
  const [found, setFound] = useState<DiscoveredPrinter | null>(null);
  const [editingFound, setEditingFound] = useState(false);
  const [untested, setUntested] = useState(false);
  const nameInput = useRef<HTMLInputElement>(null);
  const [settledUrl, setSettledUrl] = useState("");
  const octoprint = useOctoPrintKey(
    setup.provider === "octoprint" && settledUrl === url ? url : null,
  );
  const validation = useFormValidation();
  const compact = found !== null && !editingFound;

  function choose(printer: DiscoveredPrinter | null) {
    const model = listedModel(printer?.model ?? null);
    setFound(printer);
    setEditingFound(false);
    setUntested(false);
    setErr(null);
    setSetupKind(printer ? setupKindOf(printer) : "moonraker");
    setName(printer ? candidateName(printer) : "");
    setUrl(printer?.address ?? "");
    setSettledUrl(printer?.address ?? "");
    setModelName(model);
    setModelChoice(model);
    setSecrets({
      ...NO_PRINTER_SECRETS,
      bambuSerial: printer?.serial ?? "",
      centauriMainboardId: printer?.serial ?? "",
    });
    setCredentials({});
    nameInput.current?.focus();
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (submittingRef.current) return;
    const { nativeEvent } = e;
    const skipTest =
      nativeEvent instanceof SubmitEvent && nativeEvent.submitter?.dataset.skipTest === "true";
    submittingRef.current = true;
    setSubmitting(true);
    setErr(null);
    setUntested(false);
    try {
      const payload: PrinterCreate = {
        name: name.trim(),
        model_name: modelName || undefined,
        ...setup,
        notes: notes || undefined,
        operator_release_required: asksForBedRelease(setup.provider) ? releaseRequired : undefined,
        ...printerConnection(setupKind, url.trim(), credentials, secrets, octoprint),
      };
      if ((found || payload.octoprint_key_request) && !skipTest) {
        const test = await testPrinterConnection(payload);
        if (!test.ok) {
          setErr(connectionProblem(test.code, payload.provider ?? "moonraker", explain));
          setUntested(true);
          return;
        }
      }
      await createPrinter(payload);
      octoprint.used();
      toast.success(uiText('Printer "{value1}" added', { value1: String(name.trim()) }));
      onCreated();
    } catch (e: unknown) {
      setErr(userMessage(e));
    } finally {
      submittingRef.current = false;
      setSubmitting(false);
    }
  }

  return (
    <Localized>
      <Modal
        open={!modelChoiceOpen}
        onClose={() => {
          if (!submitting) onClose();
        }}
        title={uiText("Add printer")}
        description={uiText("Connect your printer using its local integration.")}
        footer={
          <>
            <Button type="button" variant="outline" onClick={onClose} disabled={submitting}>
              {uiText("Cancel")}
            </Button>
            <Button type="submit" form={formId} loading={submitting}>
              {uiText("Add printer")}
            </Button>
          </>
        }
      >
        {found ? (
          <ChosenPrinter
            printer={found}
            disabled={submitting}
            onEdit={
              compact
                ? () => {
                    setEditingFound(true);
                    nameInput.current?.focus();
                  }
                : null
            }
            onChooseAnother={() => choose(null)}
          />
        ) : (
          <FoundPrinters onChoose={choose} />
        )}
        <form
          id={formId}
          {...validation.formProps}
          onSubmit={(event) => validation.handle(event, submit)}
          className="space-y-5"
        >
          <FieldErrors errors={validation.errors}>
            {!found && (
              <h3 className="text-field font-semibold">{uiText("printerDiscovery.byHand")}</h3>
            )}
            <div className={compact ? "grid gap-4" : "grid gap-4 sm:grid-cols-2"}>
              <FormField htmlFor="printer-name" label={uiText("Printer name")}>
                <Input
                  id="printer-name"
                  ref={nameInput}
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  required
                />
              </FormField>
              {!compact && (
                <FormField htmlFor="printer-integration" label={uiText("Integration")}>
                  <select
                    id="printer-integration"
                    value={setupKind}
                    onChange={(e) => {
                      const kind = parseSetupKind(e.target.value);
                      if (kind === null) return;
                      setSetupKind(kind);
                      setUrl("");
                      setCredentials({});
                    }}
                    className={inputClasses}
                  >
                    {PRINTER_SETUP_OPTIONS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                </FormField>
              )}
            </div>
            <div className={compact ? "space-y-4" : "space-y-4 border-y border-border py-4"}>
              {!compact && (
                <>
                  <div>
                    <h3 className="text-field font-semibold">{uiText("Connection")}</h3>
                    <p className="mt-1 text-xs text-muted-foreground">
                      {
                        PRINTER_SETUP_OPTIONS.find((option) => option.value === setupKind)
                          ?.description
                      }
                    </p>
                  </div>
                  <PrinterConnectionFields
                    setup={setup}
                    url={url}
                    setUrl={setUrl}
                    onUrlSettled={() => setSettledUrl(url)}
                    credentials={credentials}
                    setCredentials={setCredentials}
                  />
                </>
              )}
              <PrinterCredentialFields
                setupKind={setupKind}
                compact={compact}
                value={secrets}
                onChange={setSecrets}
                octoprint={octoprint}
                disabled={submitting}
              />
            </div>
            <PrinterReleaseChoice
              provider={setup.provider}
              checked={releaseRequired}
              onChange={setReleaseRequired}
              disabled={submitting}
            />
            {!compact && (
              <div className="grid gap-4">
                <div className="flex flex-col gap-3 rounded-md border border-border bg-muted/30 p-3 sm:flex-row sm:items-center">
                  <Printer3D className="size-5 shrink-0 text-muted-foreground" aria-hidden />
                  <div className="min-w-0 flex-1">
                    <p className="text-field font-medium">
                      {uiText("Printer model")}{" "}
                      <span className="font-normal text-muted-foreground">
                        {uiText("(optional)")}
                      </span>
                    </p>
                    <p className="wrap-anywhere text-xs text-muted-foreground">
                      {modelName || uiText("printers.modelPurpose")}
                    </p>
                  </div>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="w-full sm:w-auto"
                    onClick={() => setModelChoiceOpen(true)}
                  >
                    {uiText("Choose printer model")}
                  </Button>
                </div>
                <FormField htmlFor="printer-notes" label={uiText("Notes")} optional>
                  <textarea
                    id="printer-notes"
                    value={notes}
                    onChange={(e) => setNotes(e.target.value)}
                    className={inputClasses}
                    rows={2}
                  />
                </FormField>
              </div>
            )}
            {err && (
              <div className="flex items-center justify-between gap-3">
                <p role="alert" className="text-sm text-destructive">
                  {err}
                </p>
                {untested && (
                  <Button
                    type="submit"
                    variant="outline"
                    size="sm"
                    className="shrink-0"
                    data-skip-test="true"
                    loading={submitting}
                  >
                    {uiText("printerDiscovery.addAnyway")}
                  </Button>
                )}
              </div>
            )}
          </FieldErrors>
        </form>
      </Modal>
      {modelChoiceOpen && (
        <PrinterModelPicker
          selected={modelChoice}
          customValue={customModel}
          saving={false}
          blocked={false}
          onSelectedChange={setModelChoice}
          onCustomValueChange={setCustomModel}
          onClose={() => setModelChoiceOpen(false)}
          onSave={(chosen) => {
            setModelName(
              chosen ?? (modelChoice === OTHER_MODEL_OPTION ? customModel.trim() : modelChoice),
            );
            setModelChoiceOpen(false);
          }}
        >
          {null}
        </PrinterModelPicker>
      )}
    </Localized>
  );
}
