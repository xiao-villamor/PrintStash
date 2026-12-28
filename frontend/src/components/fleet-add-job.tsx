import {
  mismatchReviewFacts,
  reviewedMismatches,
  type ReviewedMismatch,
} from "@/features/printers/compatibility-confirmation";
import { ComposerReservationPreview } from "@/components/composer-reservation-preview";
import { refreshReservations, useReservationPreview } from "@/features/printers/spool-reservations";
import { useProjectFeeds } from "@/components/project-feed-picker";
import { useQueueAdvice } from "@/lib/queries/insights";
import {
  skipToken,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryKey,
} from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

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
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Modal } from "@/components/ui/modal";
import { printHistoryChanged } from "@/features/library/model-detail";
import { fleetCompatibilityOptions } from "@/features/printers/materials";
import { refreshFleet } from "@/features/printers/queries";
import { QueueStartField } from "@/features/printers/start-field";
import { newStartDraft, plannedStart, useStartSchedule } from "@/features/printers/start-schedule";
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
import { createRequestKeys } from "@/lib/request-key";
import { onAuthChange } from "@/lib/auth-store";
import { useAuth } from "@/lib/auth-context";
import { parseApiError, userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { currentPickerStock, useSpoolmanStatus, useSpools } from "@/lib/queries";
import { queryKeys } from "@/lib/query-client";
import { isSpoolSelectionTargetChanged, spoolmanErrorMessage } from "@/lib/spoolman-failures";
import { gcodePlatesOptions } from "@/lib/queries/file-plates";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type {
  CompatibilityPolicy,
  JobPriority,
  PrinterRead,
  PrintJobState,
  QueueJobCreate,
  RoutingStrategy,
} from "@/types";

class SpoolReviewRequired extends Error {}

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
  const [mismatchReview, setMismatchReview] = useState<{
    draft: symbol;
    key: string;
    mismatch: ReviewedMismatch;
  } | null>(null);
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
  const spoolPlan = useSpoolPlan({
    session,
    canReadSpools: administrator,
    canReadPrevious: administrator && manualTarget?.access.can_view === true,
    fileId: plateReady ? (file?.id ?? null) : null,
    printerId: manualTarget?.id ?? null,
    plateIndex: repeatedPlate,
    sourceJobId: repeatRevision?.sourceJobId ?? null,
  });
  const [startDraft, setStartDraft] = useState(newStartDraft);
  const start = useStartSchedule({
    draft: startDraft,
    target:
      file && plateReady
        ? {
            fileId: file.id,
            plateIndex: repeatedPlate,
            strategy: effectiveStrategy,
            printerId: manualTarget?.id ?? null,
            targetGroup: group || null,
          }
        : null,
  });
  const placement: Omit<QueueJobCreate, "start"> | null =
    file &&
    plateReady &&
    !feeds.invalid &&
    !spoolPlan.blocked &&
    (effectiveStrategy !== "manual" || target)
      ? {
          file_id: file.id,
          plate_index: repeatedPlate ?? undefined,
          strategy: effectiveStrategy,
          printer_id: manualTarget?.id,
          target_group: group || null,
          ...(manualTarget &&
            feeds.assignments[manualTarget.id]?.length && {
              feed_assignment: feeds.assignments[manualTarget.id],
            }),
          priority,
          compatibility_policy: policy,
          ...spoolPlan.payload,
        }
      : null;
  const draft: QueueJobCreate | null =
    placement && start.request
      ? { ...placement, ...(start.request.mode !== "asap" && { start: start.request }) }
      : null;
  const reservationInput =
    placement?.spool_selection_target && !feeds.loading && !pickerOpen
      ? { ...placement, mode: "queue" as const }
      : null;
  const reservation = useReservationPreview(reservationInput);
  const draftKey = draft && !pickerOpen && !feeds.loading ? JSON.stringify(draft) : null;
  if (mismatchReview && mismatchReview.key !== draftKey) setMismatchReview(null);
  const latestDraft = useRef<symbol | null>(null);
  useLayoutEffect(() => {
    latestDraft.current = draftKey === null ? null : Symbol();
    return () => {
      latestDraft.current = null;
    };
  }, [draftKey]);

  const [requestKeys] = useState(createRequestKeys);
  const enqueue = useMutation({
    retry: false,
    mutationFn: async (command: {
      payload: QueueJobCreate;
      intent: QueueJobCreate;
      session: number;
      stockStillCurrent: () => boolean;
    }) => {
      requireSessionVersion(command.session);
      if (!command.stockStillCurrent()) throw new SpoolReviewRequired();
      const result = await enqueueFleetJob(
        command.payload,
        requestKeys.keyFor(JSON.stringify([command.session, command.intent])),
      );
      requestKeys.settle();
      requireSessionVersion(command.session);
      return result;
    },
    onSuccess: (result, command) => {
      refreshFleet(client, command.session);
      if (command.session === getSessionVersion()) printHistoryChanged(client, result.model_id);
    },
  });
  function close() {
    if (!submitting.current) onClose();
  }
  const canSubmit = draftKey !== null;
  async function submit(review?: NonNullable<typeof mismatchReview>) {
    const submittedDraft = latestDraft.current;
    if (
      submitting.current ||
      !draft ||
      draftKey === null ||
      submittedDraft === null ||
      feeds.loading ||
      (review && review.draft !== submittedDraft)
    )
      return;
    const preview = reservationInput
      ? { input: reservationInput, refetch: reservation.refetch }
      : undefined;
    submitting.current = true;
    setBusy(true);
    setError(null);
    try {
      requireSessionVersion(session);
      if (!review && manualTarget && (policy === "safe" || draft.spool_selection_target)) {
        const report =
          repeatedPlate == null
            ? await checkFleetCompatibility(draft.file_id, [manualTarget.id])
            : await checkFleetCompatibility(draft.file_id, [manualTarget.id], repeatedPlate);
        requireSessionVersion(session);
        if (latestDraft.current !== submittedDraft) return;
        const assessment = report.printers.find(
          (printer) => printer.printer_id === manualTarget.id,
        );
        if (report.file_id !== draft.file_id || !assessment) {
          setError(uiText("Compatibility check failed"));
          return;
        }
        if (policy === "allow_mismatch") {
          const mismatches = reviewedMismatches(report, draft.file_id, [manualTarget.id]);
          if (!mismatches) {
            setError(uiText("Compatibility check failed"));
            return;
          }
          if (mismatches[0]) {
            setMismatchReview({ draft: submittedDraft, key: draftKey, mismatch: mismatches[0] });
            return;
          }
        } else if (assessment.verdict === "mismatch") {
          setError(
            uiText(
              "The selected G-code material or nozzle does not match the printer’s known loaded state. Continuing records an audited override. Color differences alone do not block printing.",
            ),
          );
          return;
        }
      }
      const saved = await enqueue.mutateAsync({
        session,
        stockStillCurrent: spoolPlan.stockStillCurrent,
        intent: draft,
        payload: review
          ? { ...draft, compatibility_confirmation: review.mismatch.compatibility_confirmation }
          : draft,
      });
      requireSessionVersion(session);
      const closesDraft = alive.current && latestDraft.current === submittedDraft;
      if (draft.spool_selection_target)
        void refreshReservations(client, session, closesDraft ? preview : undefined);
      if (alive.current) {
        toast.success(
          uiText(saved.stock_held ? "reservations.queuedHeld" : "Added to fleet queue"),
        );
        if (closesDraft) onClose();
      }
    } catch (cause) {
      if (parseApiError(cause).code === "enqueue_request_conflict") requestKeys.settle();
      if (
        session === getSessionVersion() &&
        alive.current &&
        latestDraft.current === submittedDraft
      ) {
        if (isSpoolSelectionTargetChanged(cause)) spoolPlan.reject();
        else if (cause instanceof SpoolReviewRequired) {
          // A failed read already has inline recovery controls. A different
          // successful read during preflight still needs a fresh confirmation.
          if (currentPickerStock(client)) setError(uiText("spoolman.selection.footer"));
        } else setError(userMessage(cause));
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
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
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
                      onChange={() => {
                        setChosenPlate(plate);
                        spoolPlan.reset();
                        setError(null);
                      }}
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
          {spoolPlan.checkingPrevious && (
            <p role="status" className="text-sm text-muted-foreground">
              {uiText("spoolman.repeat.checking")}
            </p>
          )}
          {spoolPlan.retryPrevious && (
            <ErrorState
              title={
                spoolPlan.reviewInventory ? uiText("Couldn't load Spoolman spools.") : undefined
              }
              message={
                spoolPlan.reviewInventory
                  ? spoolmanErrorMessage(spoolPlan.inventory.error)
                  : uiText("spoolman.repeat.unavailable")
              }
              retryLabel={uiText("Retry")}
              onRetry={spoolPlan.retryPrevious}
              actions={
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    spoolPlan.continueWithoutSpools();
                    setError(null);
                  }}
                >
                  {uiText("spoolman.repeat.continueWithoutSpools")}
                </Button>
              }
            />
          )}
          {spoolPlan.inventoryFailed && !spoolPlan.checkingPrevious && !spoolPlan.retryPrevious && (
            <ErrorState
              title={uiText("Couldn't load Spoolman spools.")}
              message={spoolmanErrorMessage(spoolPlan.inventory.error)}
              retryLabel={uiText("Retry")}
              onRetry={() => void spoolPlan.inventory.refetch()}
              retrying={spoolPlan.inventory.isFetching}
            />
          )}
          {spoolPlan.field && (
            <PrintSpoolPlanField
              {...spoolPlan.field}
              onChange={(key, id) => {
                const current = spoolPlan.field;
                current?.onChange(key, id);
                setError(null);
                if (reservation.isEnabled && id !== null && current?.selection[key] === id)
                  void reservation.refetch();
              }}
            />
          )}
          {reservationInput && (
            <ComposerReservationPreview
              query={reservation}
              printer={(id) => printers.find((printer) => printer.id === id)?.name}
              group={group || null}
            />
          )}
          {spoolPlan.previous && <ReportedSpoolmanHint reported={spoolPlan.previous.reported} />}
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
          {spoolPlan.choicesBlocked && !spoolPlan.field && !spoolPlan.retryPrevious && (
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
          <QueueStartField
            draft={startDraft}
            schedule={start}
            onChange={(next) => {
              setStartDraft(next);
              setError(null);
            }}
          />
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
          start={plannedStart(start)}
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
      <ConfirmModal
        open={mismatchReview !== null && mismatchReview.key === draftKey}
        onClose={() => setMismatchReview(null)}
        onConfirm={() => {
          setMismatchReview(null);
          if (mismatchReview) void submit(mismatchReview);
        }}
        title={uiText("Print with a known material mismatch?")}
        description={uiText(
          "The selected G-code material or nozzle does not match the printer’s known loaded state. Continuing records an audited override. Color differences alone do not block printing.",
        )}
        confirmLabel={uiText("Print anyway")}
      >
        {mismatchReview && file && (
          <ul className="space-y-1 text-sm wrap-anywhere">
            {mismatchReviewFacts(
              `${revisionLabel(file)} · ${file.original_filename}`,
              repeatedPlate,
              [mismatchReview.mismatch],
              (id) => (manualTarget?.id === id ? manualTarget.name : undefined),
            ).map(({ key, text }) => (
              <li key={key}>{text}</li>
            ))}
          </ul>
        )}
      </ConfirmModal>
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
  session,
  canReadSpools,
  canReadPrevious,
  fileId,
  printerId,
  plateIndex,
  sourceJobId,
}: {
  session: number;
  canReadSpools: boolean;
  canReadPrevious: boolean;
  fileId: number | null;
  printerId: number | null;
  plateIndex: number | null;
  sourceJobId: number | null;
}) {
  const client = useQueryClient();
  const [withoutSpools, setWithoutSpools] = useState(false);
  const status = useSpoolmanStatus({ enabled: canReadSpools });
  const statusDenied = !canReadSpools || [401, 403].includes(parseApiError(status.error).status);
  const spoolman = !statusDenied && status.data?.enabled === true && !!status.data.base_url;
  const manual = fileId !== null && printerId !== null;
  const active = spoolman && manual && !withoutSpools;
  const inventory = useSpools({ enabled: active });
  const previousKey = ["fleet", "queue", sourceJobId, "spools", session, printerId];
  const readsPrevious = canReadPrevious && sourceJobId !== null;
  const previous = useQuery({
    queryKey: previousKey,
    // This endpoint includes private plan labels as well as the printer report.
    queryFn: readsPrevious
      ? ({ signal }) => {
          requireSessionVersion(session);
          return getPrintJobSpools(sourceJobId, { signal });
        }
      : skipToken,
    refetchOnMount: "always",
    retry: false,
  });
  const previousSpools =
    readsPrevious && previous.isSuccess && previous.isFetchedAfterMount ? previous.data : undefined;
  const previousPlan =
    previousSpools?.selection_target && previousSpools.planned.length > 0
      ? previousSpools.planned
      : undefined;

  // The compatibility report carries the revision's declared tools.
  const toolsOptions = fleetCompatibilityOptions(fileId, printerId, plateIndex);
  const tools = useQuery({ ...toolsOptions, enabled: active });
  const rows = useMemo(
    () => (tools.data ? planRows(tools.data.requirements, previousPlan) : null),
    [tools.data, previousPlan],
  );
  const reviewPrevious = readsPrevious && manual && !withoutSpools;
  const inventoryOff =
    status.isSuccess && status.fetchStatus === "idle" && status.data?.enabled === false;
  const historyReady = previousSpools !== undefined && previous.fetchStatus === "idle";
  function unresolvedRepeatRead() {
    if (!reviewPrevious || inventoryOff || (historyReady && !previousPlan)) return null;
    if (!status.isSuccess || !spoolman || status.fetchStatus !== "idle") return status;
    if (!historyReady) return previous;
    if (!inventory.data || inventory.fetchStatus !== "idle") return inventory;
    if (!tools.isSuccess || tools.fetchStatus !== "idle") return tools;
    return null;
  }
  const reviewRead = unresolvedRepeatRead();
  const unmapped =
    reviewPrevious &&
    !inventoryOff &&
    reviewRead === null &&
    previousPlan?.some((entry) => !rows?.some((row) => row.toolIndex === entry.tool_index)) ===
      true;
  const retryPrevious =
    reviewRead?.fetchStatus === "idle" &&
    (reviewRead.isError || (reviewRead === status && !spoolman))
      ? () => void reviewRead.refetch()
      : unmapped
        ? () => void tools.refetch()
        : null;

  // Keep the draft across failed reads. Hide history-derived choices whenever
  // the source attempt cannot currently be read.
  const [edits, setEdits] = useState<Record<string, SpoolChoice | null>>({});
  const [rejectedTarget, setRejectedTarget] = useState<string>();
  const [initial, setInitial] = useState<{
    fileId: number;
    sourceJobId: number;
    plateIndex: number | null;
    choices: Record<string, SpoolChoice>;
  }>();
  const prefill = useMemo(
    () =>
      rows && inventory.data && previousSpools && !withoutSpools
        ? prefillPlan(rows, previousSpools, inventory.data)
        : new Map<string, SpoolPlanEntry>(),
    [rows, inventory.data, previousSpools, withoutSpools],
  );
  const sameRepeat =
    initial?.fileId === fileId &&
    initial.sourceJobId === sourceJobId &&
    initial.plateIndex === plateIndex;
  if (
    !sameRepeat &&
    reviewPrevious &&
    reviewRead === null &&
    !unmapped &&
    fileId !== null &&
    sourceJobId !== null &&
    rows &&
    inventory.data &&
    previousPlan
  ) {
    const choices: Record<string, SpoolChoice> = {};
    for (const [key, offered] of prefill) {
      const current = inventory.data.find((spool) => spool.id === offered.spoolId);
      if (current) choices[key] = chooseSpool(current);
    }
    setInitial({ fileId, sourceJobId, plateIndex, choices });
  }
  const savedChoices = previousSpools && sameRepeat ? initial?.choices : undefined;
  const selections = { ...savedChoices, ...edits };
  // A missing entry in a verified plan is not a choice to omit it. Keep
  // each unresolved tool visible until the operator picks or clears it.
  const missing = new Map<string, SpoolPlanNotice>();
  if (reviewPrevious && !inventoryOff && !reviewRead && !unmapped) {
    for (const entry of previousPlan ?? []) {
      const key = rowKey({ toolIndex: entry.tool_index });
      if (!(key in selections)) {
        missing.set(
          key,
          prefill.get(key)?.notice ?? {
            kind: "previous",
            spoolId: entry.spool_id,
            spoolName: entry.spool_name,
          },
        );
      }
    }
  }
  const reset = () => {
    setEdits({});
    setInitial(undefined);
    setRejectedTarget(undefined);
  };
  const continueWithoutSpools = () => {
    reset();
    setWithoutSpools(true);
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
  const unmappedChoice = Object.entries(selections).some(
    ([key, choice]) => choice !== null && !rows?.some((row) => rowKey(row) === key),
  );
  const choicesBlocked =
    manual && (unmappedChoice || choices.some(changed) || proof.kind === "mixed");
  const blocked = choicesBlocked || reviewRead !== null || unmapped || missing.size > 0;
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
  function stockStillCurrent() {
    const stock =
      submitted.length > 0 || (reviewPrevious && !inventoryOff && previousPlan)
        ? currentPickerStock(client)
        : undefined;
    if (submitted.length > 0 && (!stock || choices.some((choice) => !currentSpool(choice, stock))))
      return false;
    if (!reviewPrevious) return true;

    // A read may enter a new fetch or lose permission while preflight runs.
    // Compare the exact reads that resolved the draft before admitting it.
    function currentRead<T>(key: QueryKey, data: T) {
      const state = client.getQueryState<T>(key);
      return state?.status === "success" && state.fetchStatus === "idle" && state.data === data;
    }
    if (inventoryOff) return currentRead(queryKeys.spoolmanStatus, status.data);
    if (!currentRead(previousKey, previousSpools)) return false;
    return (
      !previousPlan ||
      (currentRead(queryKeys.spoolmanStatus, status.data) &&
        stock !== undefined &&
        currentRead(queryKeys.spools, inventory.data) &&
        currentRead(toolsOptions.queryKey, tools.data))
    );
  }
  const base = {
    payload,
    stockStillCurrent,
    previous: previousSpools,
    checkingPrevious: reviewRead !== null && !retryPrevious,
    retryPrevious,
    reviewInventory: reviewRead === inventory,
    continueWithoutSpools,
    reset,
    clear,
    reject,
    inventory,
    inventoryFailed,
    blocked,
    choicesBlocked,
    mixed: manual && proof.kind === "mixed",
  };
  if (
    withoutSpools ||
    !manual ||
    !rows?.length ||
    unmappedChoice ||
    accessDenied ||
    ((!active || !data.length) && !choices.length && !missing.size)
  )
    return { ...base, field: null };
  const selectedIds: Record<string, number | null> = {};
  const notices: Record<string, SpoolPlanNotice | null> = {};
  for (const row of rows) {
    const key = rowKey(row);
    const choice = selections[key];
    const stale = choice && changed(choice);
    selectedIds[key] = choice && !stale ? choice.spool_id : null;
    const unresolved = missing.get(key);
    if (stale) notices[key] = { kind: "selection_changed", spoolName: choice.spool_name };
    else if (unresolved) notices[key] = { ...unresolved, requiresDecision: true };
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
