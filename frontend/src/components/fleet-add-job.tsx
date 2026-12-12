import { useProjectFeeds } from "@/components/project-feed-picker";
import { useQueueAdvice } from "@/lib/queries/insights";
import { skipToken, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import { ReportedSpoolmanHint } from "@/components/print-job-spools";
import { PrintSpoolPlanField } from "@/components/print-spool-plan";
import { PrinterRecordedSlots } from "@/components/printer-recorded-slots";
import { QueueHistoryAdvice } from "@/components/queue-advice";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { OptionPicker } from "@/components/ui/option-picker";
import { RadioOption } from "@/components/ui/radio-option";
import {
  useSavedRevision,
  revisionLabel,
  isSlicedRevision,
  printFormat,
  type RevisionSelection,
} from "@/features/printers/saved-revision";
import { SavedRevisionPicker } from "@/components/saved-revision-picker";
import {
  QueueCompatibilityField,
  QueueDialogActions,
  QueueDispatchDetails,
  QueuePriorityField,
  QueueRevisionPanel,
  QueueRoutingField,
  QueueTargetGroupField,
} from "@/components/queue-composer";
import { providerLabel } from "@/lib/printer-providers";
import { knownUiText } from "@/lib/locale";
import { Modal } from "@/components/ui/modal";
import { modelPrintJobsOptions } from "@/features/library/model-detail";
import { refreshFleet } from "@/features/printers/queries";
import {
  chooseSpool,
  currentSpool,
  planRows,
  planToSubmit,
  prefillPlan,
  rowKey,
  spoolPlanTarget,
  type SpoolChoice,
  type SpoolPlanEntry,
  type SpoolPlanNotice,
} from "@/features/printers/spool-plan";
import { checkFleetCompatibility, enqueueFleetJob, getPrintJobSpools } from "@/lib/api/fleet";
import { onAuthChange } from "@/lib/auth-store";
import { useAuth } from "@/lib/auth-context";
import { parseApiError, userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { useSpoolmanStatus, useSpools } from "@/lib/queries";
import { isSpoolSelectionTargetChanged, spoolmanErrorMessage } from "@/lib/spoolman-failures";
import { gcodePlatesOptions } from "@/lib/queries/file-plates";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type {
  CompatibilityPolicy,
  JobPriority,
  PrinterRead,
  PrintJobSpoolsRead,
  PrintJobState,
  QueueJobCreate,
  RoutingStrategy,
} from "@/types";

interface RepeatRevision extends RevisionSelection {
  plateIndex: number | null;
  /** The attempt being repeated; its spool plan is offered again. */
  sourceJobId: number;
}

/** The facts of a recorded attempt that decide whether it can be queued again. */
export interface RepeatableAttempt {
  id: number;
  model_id: number;
  file_id: number;
  plate_index: number | null;
  printer_id: number | null;
  state: PrintJobState;
  started_at: string | null;
  source: string;
  artifact_evidence: string;
  batch_id?: number | null;
}

// Attempts of a saved revision: dispatched, imported from the printer's own
// history, or logged by hand. Captures of outside prints have no revision.
const REPEATABLE_SOURCES = new Set(["vault", "printer_history", "manual"]);
const FINISHED_STATES = new Set<PrintJobState>(["completed", "failed", "cancelled"]);

function canQueueAgain(job: RepeatableAttempt, printer: PrinterRead): boolean {
  return (
    printer.access.can_print &&
    job.printer_id === printer.id &&
    FINISHED_STATES.has(job.state) &&
    // Upload-only transfers also report completed, without a print start.
    !(job.source === "vault" && job.started_at === null) &&
    REPEATABLE_SOURCES.has(job.source) &&
    job.artifact_evidence === "vault" &&
    // Build attempts are fleet batch copies with separate unit accounting.
    job.batch_id == null &&
    job.model_id > 0 &&
    job.file_id > 0
  );
}

export function FleetQueueAgainAction({
  job,
  printer,
}: {
  job: RepeatableAttempt;
  printer: PrinterRead;
}) {
  const { user } = useAuth();
  if (!user || !canQueueAgain(job, printer)) return null;

  return (
    <QueueAgainButton
      printer={printer}
      revision={{
        modelId: job.model_id,
        fileId: job.file_id,
        plateIndex: job.plate_index,
        sourceJobId: job.id,
      }}
    />
  );
}

function QueueAgainButton({
  printer,
  revision,
}: {
  printer: PrinterRead;
  revision: RepeatRevision;
}) {
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const [openedInSession, setOpenedInSession] = useState<number | null>(null);
  const { file } = useSavedRevision(revision, true);
  const canRepeat =
    file &&
    isSlicedRevision(file) === (revision.plateIndex !== null) &&
    printer.capabilities.accepted_print_formats.includes(printFormat(file));

  return (
    <>
      <Button
        size="xs"
        variant="outline"
        disabled={!canRepeat}
        onClick={() => setOpenedInSession(session)}
      >
        {uiText("Queue again")}
      </Button>
      {openedInSession === session && (
        <FleetAddJobDialog
          open
          onClose={() => setOpenedInSession(null)}
          printers={[printer]}
          fixedPrinterId={printer.id}
          repeatRevision={revision}
        />
      )}
    </>
  );
}

/** Fleet owns the resulting queue; Library Query owners supply selectable revisions. */
export function FleetAddJobDialog({
  open,
  onClose,
  printers,
  fixedPrinterId,
  repeatRevision,
}: {
  open: boolean;
  onClose: () => void;
  printers: readonly PrinterRead[];
  fixedPrinterId?: number;
  repeatRevision?: RepeatRevision;
}) {
  const { user } = useAuth();
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  if (!open || !user) return null;
  return (
    <AddJobForm
      key={session}
      session={session}
      onClose={onClose}
      printers={printers}
      administrator={user.is_superuser}
      fixedPrinterId={fixedPrinterId}
      repeatRevision={repeatRevision}
    />
  );
}

function AddJobForm({
  session,
  onClose,
  printers,
  administrator,
  fixedPrinterId,
  repeatRevision,
}: {
  session: number;
  onClose: () => void;
  printers: readonly PrinterRead[];
  administrator: boolean;
  fixedPrinterId?: number;
  repeatRevision?: RepeatRevision;
}) {
  useUiLocale();
  const client = useQueryClient();
  const alive = useRef(true);
  const submitting = useRef(false);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [selection, setSelection] = useState<RevisionSelection | null>(null);
  const { query: chosen, file } = useSavedRevision(repeatRevision ?? selection, !!repeatRevision);
  const [chosenPlate, setChosenPlate] = useState<number | null>(null);
  const repeatedPlate = repeatRevision ? repeatRevision.plateIndex : chosenPlate;
  const sliced = !!file && isSlicedRevision(file);
  const plates = useQuery(gcodePlatesOptions(sliced ? file.id : null));
  const plateReady = sliced
    ? repeatedPlate !== null && plates.isSuccess && plates.data.plates.includes(repeatedPlate)
    : repeatedPlate === null;
  const [strategy, setStrategy] = useState<RoutingStrategy>("manual");
  const fixedPrinter = printers.find((printer) => printer.id === fixedPrinterId);
  const effectiveStrategy = administrator && fixedPrinterId === undefined ? strategy : "manual";
  const [printerId, setPrinterId] = useState<number | null>(null);
  const [group, setGroup] = useState("");
  const [priority, setPriority] = useState<JobPriority>("normal");
  const [policy, setPolicy] = useState<CompatibilityPolicy>("safe");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const printable = printers.filter((printer) => printer.access.can_print);
  const groups = Array.from(
    new Set(printable.flatMap((printer) => (printer.group ? [printer.group] : []))),
  ).sort();
  const targets = printable.filter(
    (printer) =>
      (!group || printer.group === group) &&
      (!file || printer.capabilities.accepted_print_formats.includes(printFormat(file))),
  );
  const requestedPrinterId = fixedPrinterId ?? printerId;
  const target =
    requestedPrinterId === null
      ? (targets.find((printer) => printer.is_default) ?? targets[0])
      : targets.find((printer) => printer.id === requestedPrinterId);
  const feeds = useProjectFeeds(
    `${file?.id}/${repeatedPlate}`,
    effectiveStrategy === "manual" && target?.provider === "bambu_lan" && repeatedPlate != null
      ? [target]
      : [],
    repeatedPlate == null ? [] : (plates.data?.filaments_by_plate?.[repeatedPlate] ?? []),
  );
  const manualTarget = effectiveStrategy === "manual" ? target : undefined;
  const sourceJobId = repeatRevision?.sourceJobId ?? null;
  const previousSpoolsKey = ["fleet", "queue", sourceJobId, "spools", session, manualTarget?.id];
  const canReadPrevious = administrator && manualTarget?.access.can_view === true;
  const previous = useQuery({
    queryKey: previousSpoolsKey,
    // This endpoint includes private plan labels as well as the printer report.
    queryFn:
      canReadPrevious && sourceJobId !== null
        ? ({ signal }) => {
            requireSessionVersion(session);
            return getPrintJobSpools(sourceJobId, { signal });
          }
        : skipToken,
    refetchOnMount: "always",
    retry: false,
  });
  const previousSpools =
    canReadPrevious && previous.isSuccess && previous.isFetchedAfterMount
      ? previous.data
      : undefined;
  const spoolPlan = useSpoolPlan({
    canReadSpools: administrator,
    fileId: file?.id ?? null,
    printerId: manualTarget?.id ?? null,
    sourceJobId,
    previous: previousSpools,
  });
  const enqueue = useMutation({
    retry: false,
    mutationFn: async (command: { payload: QueueJobCreate; session: number }) => {
      requireSessionVersion(command.session);
      const result = await enqueueFleetJob(command.payload);
      requireSessionVersion(command.session);
      return result;
    },
    onSuccess: (result, command) => {
      refreshFleet(client, command.session);
      if (command.session === getSessionVersion())
        void client.invalidateQueries({
          queryKey: modelPrintJobsOptions(result.model_id).queryKey,
        });
    },
  });
  function close() {
    if (!submitting.current) onClose();
  }
  const canSubmit =
    file !== undefined &&
    plateReady &&
    !feeds.invalid &&
    !spoolPlan.blocked &&
    !pickerOpen &&
    (effectiveStrategy !== "manual" || !!target);
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (submitting.current || !canSubmit) return;
    submitting.current = true;
    setBusy(true);
    setError(null);
    try {
      requireSessionVersion(session);
      if (effectiveStrategy === "manual" && target && policy === "safe") {
        const report =
          repeatedPlate == null
            ? await checkFleetCompatibility(file.id, [target.id])
            : await checkFleetCompatibility(file.id, [target.id], repeatedPlate);
        requireSessionVersion(session);
        const assessment = report.printers.find((printer) => printer.printer_id === target.id);
        if (report.file_id !== file.id || !assessment)
          throw new Error(uiText("Compatibility check failed"));
        if (assessment.verdict === "mismatch") {
          setError(
            uiText(
              "The selected G-code material or nozzle does not match the printer’s known loaded state. Continuing records an audited override. Color differences alone do not block printing.",
            ),
          );
          return;
        }
      }
      if (
        spoolPlan.usesPreviousPlan &&
        client.getQueryState(previousSpoolsKey)?.status !== "success"
      ) {
        setError(uiText("spoolman.selection.unavailable"));
        return;
      }
      await enqueue.mutateAsync({
        session,
        payload: {
          file_id: file.id,
          plate_index: repeatedPlate ?? undefined,
          strategy: effectiveStrategy,
          printer_id: effectiveStrategy === "manual" ? target?.id : undefined,
          target_group: group || null,
          ...(target &&
            feeds.assignments[target.id]?.length && {
              feed_assignment: feeds.assignments[target.id],
            }),
          priority,
          compatibility_policy: policy,
          ...spoolPlan.payload,
        },
      });
      requireSessionVersion(session);
      if (alive.current) {
        toast.success(uiText("Added to fleet queue"));
        onClose();
      }
    } catch (cause) {
      if (session === getSessionVersion() && alive.current) {
        if (isSpoolSelectionTargetChanged(cause)) spoolPlan.reject();
        else setError(userMessage(cause));
      }
    } finally {
      submitting.current = false;
      if (session === getSessionVersion() && alive.current) setBusy(false);
    }
  }
  const destination =
    effectiveStrategy === "manual"
      ? (target?.name ?? uiText("Choose printer"))
      : effectiveStrategy === "default"
        ? uiText("Default printer")
        : uiText("Least busy");
  return (
    <Modal
      open
      onClose={close}
      title={uiText("Add to queue")}
      dismissible={!busy}
      className="print-task-dialog max-w-240"
      bodyClassName="queue-compose-body flex-1 p-0"
      footer={
        <QueueDialogActions
          busy={busy}
          canSubmit={canSubmit}
          onClose={close}
          submit={{ form: "fleet-add-job-form" }}
        />
      }
    >
      <form
        id="fleet-add-job-form"
        onSubmit={(event) => void submit(event)}
        className="queue-compose min-h-full"
      >
        <fieldset disabled={busy} className="queue-compose-fields">
          <QueueRevisionPanel>
            {repeatRevision ? (
              <div className="grid gap-2">
                <p className="text-xs text-muted-foreground">{uiText("Revision")}</p>
                {file && chosen.data ? (
                  <p className="wrap-anywhere text-sm font-semibold">
                    {chosen.data.name} · {revisionLabel(file)}
                  </p>
                ) : chosen.isFetching ? (
                  <p role="status" className="text-sm">
                    {uiText("Loading...")}
                  </p>
                ) : (
                  <p role="alert" className="text-xs text-destructive">
                    {chosen.isError
                      ? userMessage(chosen.error)
                      : uiText("This Revision cannot be queued on this printer.")}
                  </p>
                )}
                {sliced && (
                  <>
                    <p className="text-sm">
                      {uiText("Sliced plate")}: {repeatedPlate}
                    </p>
                    {plates.isPending ? (
                      <p role="status" className="text-sm">
                        {uiText("Loading sliced plates…")}
                      </p>
                    ) : (
                      !plateReady && (
                        <p role="alert" className="text-xs text-destructive">
                          {plates.isError
                            ? userMessage(plates.error)
                            : uiText("This Revision cannot be queued on this printer.")}
                        </p>
                      )
                    )}
                  </>
                )}
              </div>
            ) : (
              <SavedRevisionPicker
                emptyLabel={uiText("Browse saved Revisions")}
                pickerOpen={pickerOpen}
                onOpenChange={setPickerOpen}
                onChoose={(revision) => {
                  setSelection(revision);
                  setChosenPlate(null);
                  spoolPlan.reset();
                  setError(null);
                }}
                file={file}
                chosen={chosen}
              />
            )}
          </QueueRevisionPanel>
          {!repeatRevision && sliced && (
            <fieldset className="queue-compose-group">
              <legend>{uiText("Sliced plate")}</legend>
              {plates.isError ? (
                <div role="alert">
                  <span>{userMessage(plates.error)}</span>{" "}
                  <Button
                    type="button"
                    size="xs"
                    variant="outline"
                    onClick={() => void plates.refetch()}
                  >
                    <RefreshCw className="h-4 w-4" aria-hidden />
                    {uiText("Retry")}
                  </Button>
                </div>
              ) : plates.isPending ? (
                <p role="status">{uiText("Loading sliced plates…")}</p>
              ) : (
                <div className="queue-options queue-plates">
                  {plates.data.plates.map((plate) => (
                    <RadioOption
                      key={plate}
                      name="queue-plate"
                      checked={chosenPlate === plate}
                      onChange={() => setChosenPlate(plate)}
                    >
                      {uiText("Plate {plate}", { plate })}
                    </RadioOption>
                  ))}
                </div>
              )}
            </fieldset>
          )}
          {fixedPrinterId === undefined && (
            <>
              {administrator && (
                <QueueRoutingField
                  value={strategy}
                  onChange={(value) => {
                    setStrategy(value);
                    setError(null);
                  }}
                />
              )}
              <QueueTargetGroupField
                groups={groups}
                value={group}
                onChange={(value) => {
                  setGroup(value);
                  setPrinterId(null);
                  setError(null);
                }}
              />
              {effectiveStrategy === "manual" && (
                <OptionPicker
                  label={uiText("Destination")}
                  searchPlaceholder={uiText("Search printers")}
                  placeholder={uiText(targets.length ? "Choose printer" : "No compatible printers")}
                  value={target?.id ?? null}
                  options={targets.map((printer) => ({
                    value: printer.id,
                    label: printer.name,
                    description: providerLabel(printer),
                  }))}
                  onChange={(value) => {
                    setPrinterId(value);
                    setError(null);
                  }}
                />
              )}
            </>
          )}
          {feeds.fields}
          {spoolPlan.inventoryFailed && (
            <ErrorState
              title={uiText("Couldn't load Spoolman spools.")}
              message={spoolmanErrorMessage(spoolPlan.inventory.error)}
              retryLabel={uiText("Retry")}
              onRetry={() => void spoolPlan.inventory.refetch()}
              retrying={spoolPlan.inventory.isFetching}
            />
          )}
          {spoolPlan.field && <PrintSpoolPlanField {...spoolPlan.field} />}
          {previousSpools && <ReportedSpoolmanHint reported={previousSpools.reported} />}
          {manualTarget?.access.can_view &&
            ((requestedPrinterId !== null && manualTarget.provider === "moonraker") ||
              feeds.fields !== null ||
              (spoolPlan.field && spoolPlan.field.inventory.length > 0)) && (
              <PrinterRecordedSlots key={manualTarget.id} printerId={manualTarget.id} />
            )}
          {spoolPlan.mixed && (
            <p role="status" className="text-sm text-muted-foreground">
              {uiText("spoolman.selection.mixed")}
            </p>
          )}
          {spoolPlan.blocked && !spoolPlan.field && (
            <div className="space-y-2">
              <p role="status" className="text-sm text-muted-foreground">
                {uiText("spoolman.selection.unavailable")}
              </p>
              <Button variant="outline" size="sm" onClick={spoolPlan.clear}>
                {uiText("spoolman.selection.clear")}
              </Button>
            </div>
          )}
          <QueuePriorityField value={priority} onChange={setPriority} />
          <QueueCompatibilityField
            checked={policy === "allow_mismatch"}
            onChange={(checked) => {
              setPolicy(checked ? "allow_mismatch" : "safe");
              setError(null);
            }}
          />
        </fieldset>
        <QueueDispatchDetails
          model={file ? chosen.data?.name : undefined}
          revision={file ? revisionLabel(file) : undefined}
          destination={fixedPrinter?.name ?? destination}
          destinationStatus={
            target && effectiveStrategy === "manual"
              ? target.drain_mode
                ? uiText("Draining")
                : knownUiText(target.status)
              : undefined
          }
          priority={priority}
          policy={policy}
          plate={repeatedPlate}
        >
          {file && target && effectiveStrategy === "manual" && (
            <FleetQueueRisk
              fileId={file.id}
              printerId={target.id}
              plateIndex={repeatedPlate ?? null}
            />
          )}
          {fixedPrinterId !== undefined && file && !target && (
            <p role="alert">{uiText("This Revision cannot be queued on this printer.")}</p>
          )}
        </QueueDispatchDetails>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
      </form>
    </Modal>
  );
}

function FleetQueueRisk({
  fileId,
  printerId,
  plateIndex,
}: {
  fileId: number;
  printerId: number;
  plateIndex: number | null;
}) {
  const advice = useQueueAdvice({ fileId, printerId, plateIndex });
  return <QueueHistoryAdvice risk={advice?.risk ?? null} printerId={printerId} />;
}

/**
 * The spool plan section of the queue form.
 *
 * Shown when Spoolman is on and the destination is a known printer. Rows come
 * from the revision's declared tools. A repeat starts from the previous
 * attempt's plan; until the operator changes a row, its selection follows
 * that prefill as the inventory and printer slot reads arrive.
 */
function useSpoolPlan({
  canReadSpools,
  fileId,
  printerId,
  sourceJobId,
  previous,
}: {
  canReadSpools: boolean;
  fileId: number | null;
  printerId: number | null;
  sourceJobId: number | null;
  previous: PrintJobSpoolsRead | undefined;
}) {
  const status = useSpoolmanStatus({ enabled: canReadSpools });
  const statusDenied = !canReadSpools || [401, 403].includes(parseApiError(status.error).status);
  const spoolman = !statusDenied && status.data?.enabled === true;
  const target = spoolman && fileId !== null && printerId !== null ? { fileId, printerId } : null;
  const active = target !== null;
  const inventory = useSpools({ enabled: active });
  // The compatibility report carries the revision's declared tools.
  const tools = useQuery({
    queryKey: ["fleet", "compatibility", fileId, printerId],
    queryFn: target ? () => checkFleetCompatibility(target.fileId, [target.printerId]) : skipToken,
    retry: false,
  });
  // Explicit choices survive inventory revalidation. Prefill lasts only while
  // the source attempt's plan remains available to the current session.
  const [edits, setEdits] = useState<Record<string, SpoolChoice | null>>({});
  const [rejectedTarget, setRejectedTarget] = useState<string>();
  const [initial, setInitial] = useState<{
    fileId: number;
    sourceJobId: number;
    choices: Record<string, SpoolChoice>;
  }>();
  const rows = useMemo(() => (tools.data ? planRows(tools.data.requirements) : null), [tools.data]);
  const prefill = useMemo(
    () =>
      rows && inventory.data && previous
        ? prefillPlan(rows, previous, inventory.data)
        : new Map<string, SpoolPlanEntry>(),
    [rows, inventory.data, previous],
  );
  const sameRepeat = initial?.fileId === fileId && initial?.sourceJobId === sourceJobId;
  if (!previous && initial) setInitial(undefined);
  if (
    !sameRepeat &&
    fileId !== null &&
    sourceJobId !== null &&
    rows &&
    inventory.data &&
    previous
  ) {
    const choices: Record<string, SpoolChoice> = {};
    for (const [key, offered] of prefill) {
      const current = inventory.data.find((spool) => spool.id === offered.spoolId);
      if (current) choices[key] = chooseSpool(current);
    }
    setInitial({ fileId, sourceJobId, choices });
  }
  const savedChoices = previous && sameRepeat ? initial?.choices : undefined;
  const usesPreviousPlan =
    savedChoices !== undefined && Object.keys(savedChoices).some((key) => !(key in edits));
  const selections = { ...savedChoices, ...edits };
  const reset = () => {
    setEdits({});
    setInitial(undefined);
    setRejectedTarget(undefined);
  };
  const clear = () => {
    setEdits(Object.fromEntries(Object.keys(selections).map((key) => [key, null])));
    setRejectedTarget(undefined);
  };
  const inventoryFailed = active && inventory.isError;
  const choices = Object.values(selections).filter((choice) => choice !== null);
  const proof = spoolPlanTarget(choices);
  const data = inventory.data ?? [];
  const accessDenied = statusDenied || [401, 403].includes(parseApiError(inventory.error).status);
  const changed = (choice: SpoolChoice) =>
    !spoolman ||
    accessDenied ||
    !currentSpool(choice, data) ||
    (rejectedTarget !== undefined && choice.spool_selection_target === rejectedTarget);
  const manual = fileId !== null && printerId !== null;
  const blocked =
    manual && ((choices.length > 0 && !rows) || choices.some(changed) || proof.kind === "mixed");
  const reject = () => {
    if (proof.kind === "bound") {
      setRejectedTarget(proof.target);
      void inventory.refetch();
    }
  };
  const submitted = !active || !rows || blocked ? [] : planToSubmit(rows, selections);
  const payload =
    submitted.length > 0
      ? {
          spool_plan: submitted,
          ...(proof.kind === "bound" && { spool_selection_target: proof.target }),
        }
      : {};
  const base = {
    payload,
    usesPreviousPlan,
    reset,
    clear,
    reject,
    inventory,
    inventoryFailed,
    blocked,
    mixed: manual && proof.kind === "mixed",
  };
  if (!manual || !rows || accessDenied || ((!active || !data.length) && !choices.length))
    return { ...base, field: null };
  const selectedIds: Record<string, number | null> = {};
  const notices: Record<string, SpoolPlanNotice | null> = {};
  for (const row of rows) {
    const key = rowKey(row);
    const choice = selections[key];
    const stale = choice && changed(choice);
    selectedIds[key] = choice && !stale ? choice.spool_id : null;
    if (stale) notices[key] = { kind: "selection_changed", spoolName: choice.spool_name };
    else notices[key] = key in selections ? null : (prefill.get(key)?.notice ?? null);
  }
  return {
    ...base,
    field: {
      rows,
      inventory: active && !accessDenied ? data : [],
      selection: selectedIds,
      notices,
      onChange: (key: string, spoolId: number | null) => {
        const spool = spoolId === null ? null : data.find((candidate) => candidate.id === spoolId);
        if (spool !== undefined)
          setEdits((current) => ({ ...current, [key]: spool ? chooseSpool(spool) : null }));
      },
    },
  };
}
