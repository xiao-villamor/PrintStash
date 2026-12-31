import {
  mismatchReviewCopy,
  mismatchReviewFacts,
  mismatchText,
  otherMachine,
  reviewedMismatches,
  type ReviewedMismatch,
} from "@/features/printers/compatibility-confirmation";
import { inFleetScope, WHOLE_FLEET, type FleetScope } from "@/components/fleet-scope";
import { ComposerReservationPreview } from "@/components/composer-reservation-preview";
import { refreshReservations, useReservationPreview } from "@/features/printers/spool-reservations";
import { useProjectFeeds } from "@/components/project-feed-picker";
import { useStartOptions } from "@/features/printers/bambu/use-start-options";
import { useQueueAdvice } from "@/lib/queries/insights";
import {
  skipToken,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryKey,
} from "@tanstack/react-query";
import { useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import { ReportedSpoolmanHint } from "@/components/print-job-spools";
import { PrintSpoolPlanField } from "@/components/print-spool-plan";
import { PrinterRecordedSlots } from "@/components/printer-recorded-slots";
import { QueueHistoryAdvice } from "@/components/queue-advice";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import {
  useSavedRevision,
  revisionLabel,
  isSlicedRevision,
  printFormat,
  type RevisionSelection,
} from "@/features/printers/saved-revision";
import { SavedRevisionPicker } from "@/components/saved-revision-picker";
import { copyCount, plateFacts, printDialogSize, queueSummary } from "@/components/print-dialog";
import {
  PrintDialogColumns,
  PrintDialogFooter,
  QueueCompatibilityField,
  QueueCopiesField,
  QueueDestinationField,
  QueueFixedPrinter,
  QueuePriorityField,
} from "@/components/queue-composer";
import { SlicedPlateField } from "@/components/sliced-plate-field";
import { suggestPrinter } from "@/features/printers/suggested-printer";
import { useFailedDestination } from "@/components/use-failed-destination";
import { FailedDestinationNote } from "@/components/failed-destination";
import { useElsewhereReview } from "@/components/use-elsewhere-review";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Modal } from "@/components/ui/modal";
import { printHistoryChanged } from "@/features/library/model-detail";
import { MismatchAdvice } from "@/components/mismatch-advice";
import { fleetCompatibilityOptions } from "@/features/printers/materials";
import { printerDetailOptions, refreshFleet } from "@/features/printers/queries";
import { QueueStartField } from "@/features/printers/start-field";
import { useQueueStart, type QueueRoute } from "@/features/printers/start-schedule";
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
import {
  checkFleetCompatibility,
  createFleetBatch,
  enqueueFleetJob,
  getPrintJobSpools,
} from "@/lib/api/fleet";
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
  BatchCreate,
  CompatibilityPolicy,
  JobPriority,
  PrinterRead,
  PrintJobState,
  QueueJobCreate,
  RoutingStrategy,
} from "@/types";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";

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
  scope = WHOLE_FLEET,
}: {
  open: boolean;
  onClose: () => void;
  printers: readonly PrinterRead[];
  fixedPrinterId?: number;
  repeatRevision?: RepeatRevision;
  /** The part of the fleet the dialog was opened from. */
  scope?: FleetScope;
}) {
  const { user } = useAuth();
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const fixed = useQuery({
    ...printerDetailOptions(open && user ? (fixedPrinterId ?? null) : null),
    refetchOnMount: "always",
  });
  if (!open || !user) return null;
  return (
    <AddJobForm
      key={session}
      session={session}
      onClose={onClose}
      printers={fixedPrinterId === undefined || !fixed.data ? printers : [fixed.data]}
      administrator={user.is_superuser}
      fixedPrinterId={fixedPrinterId}
      repeatRevision={repeatRevision}
      scope={scope}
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
  scope,
}: {
  session: number;
  onClose: () => void;
  printers: readonly PrinterRead[];
  administrator: boolean;
  fixedPrinterId?: number;
  repeatRevision?: RepeatRevision;
  scope: FleetScope;
}) {
  useUiLocale();
  const client = useQueryClient();
  const lifecycle = useCommandLifecycle();
  const submitting = useRef(false);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [selection, setSelection] = useState<RevisionSelection | null>(null);
  const { query: chosen, file } = useSavedRevision(repeatRevision ?? selection, !!repeatRevision);
  const [chosenPlate, setChosenPlate] = useState<number | null>(null);
  const sliced = !!file && isSlicedRevision(file);
  const plates = useQuery(gcodePlatesOptions(sliced ? file.id : null));
  const onlyPlate = sliced && plates.data?.plates.length === 1 ? plates.data.plates[0] : null;
  const plateIndex = repeatRevision ? repeatRevision.plateIndex : (chosenPlate ?? onlyPlate);
  const plateReady = sliced
    ? plateIndex !== null && plates.isSuccess && plates.data.plates.includes(plateIndex)
    : plateIndex === null;
  const [copiesText, setCopiesText] = useState("1");
  const copies = copyCount(copiesText);
  const printable = printers.filter((printer) => printer.access.can_print);
  // A group is a destination of its own; a printer or the ungrouped ones are not.
  const scopedGroup =
    scope.printer === null && scope.group !== null
      ? (printable.find((printer) => inFleetScope(printer, scope))?.group ?? "")
      : "";
  const [strategy, setStrategy] = useState<RoutingStrategy>(
    scopedGroup.trim() ? "least_busy" : "manual",
  );
  const fixedPrinter = printers.find((printer) => printer.id === fixedPrinterId);
  const effectiveStrategy = administrator && fixedPrinterId === undefined ? strategy : "manual";
  const [printerId, setPrinterId] = useState<number | null>(null);
  const [group, setGroup] = useState(scopedGroup.trim() && scopedGroup);
  const [priority, setPriority] = useState<JobPriority>("normal");
  const [policy, setPolicy] = useState<CompatibilityPolicy>("safe");
  const [mismatchReview, setMismatchReview] = useState<{
    draft: symbol;
    key: string;
    mismatch: ReviewedMismatch;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const groups = Array.from(
    new Set(printable.flatMap((printer) => (printer.group ? [printer.group] : []))),
  ).sort();
  const format = file ? printFormat(file) : null;
  const targets = printable.filter(
    (printer) => !format || printer.capabilities.accepted_print_formats.includes(format),
  );
  const [suggestion, setSuggestion] = useState<{ format: typeof format; id: number } | null>(null);
  const proposable = targets.filter((printer) => inFleetScope(printer, scope));
  if (suggestion?.format !== format || suggestion === null) {
    const kept = proposable.some((printer) => printer.id === suggestion?.id);
    const next = kept ? suggestion?.id : suggestPrinter(proposable)?.id;
    if (next !== undefined) setSuggestion({ format, id: next });
  }
  const lastFailure = useFailedDestination(file?.id ?? null);
  const { failed } = lastFailure;
  const lastFailedId = proposable.find((printer) => printer.id === failed?.printer?.id)?.id;
  const suggested = lastFailure.problem ? undefined : failed ? lastFailedId : suggestion?.id;
  const requestedPrinterId = fixedPrinterId ?? printerId ?? suggested;
  const target = targets.find((printer) => printer.id === requestedPrinterId);
  const manualTarget = effectiveStrategy === "manual" ? target : undefined;
  const feedTargets =
    manualTarget?.provider === "bambu_lan" && plateIndex != null ? [manualTarget] : [];
  const feeds = useProjectFeeds(
    `${file?.id}/${plateIndex}`,
    feedTargets,
    plateIndex == null ? [] : (plates.data?.filaments_by_plate?.[plateIndex] ?? []),
  );
  const startOptions = useStartOptions(`${file?.id}/${plateIndex}`, feedTargets);
  const spoolPlan = useSpoolPlan({
    session,
    canReadSpools: administrator,
    canReadPrevious: administrator && manualTarget?.access.can_view === true,
    fileId: plateReady ? (file?.id ?? null) : null,
    printerId: manualTarget?.id ?? null,
    plateIndex: plateIndex,
    sourceJobId: repeatRevision?.sourceJobId ?? null,
  });
  const route: QueueRoute | null =
    file && plateReady
      ? {
          file_id: file.id,
          plate_index: plateIndex ?? undefined,
          strategy: effectiveStrategy,
          printer_id: manualTarget?.id,
          target_group: (effectiveStrategy === "least_busy" && group) || null,
        }
      : null;
  const start = useQueueStart(route, () => setError(null));
  const splitsSpools =
    copies !== null &&
    copies > 1 &&
    spoolPlan.payload.spool_plan?.some((entry) => entry.tool_index !== null) === true;
  const placement: Omit<QueueJobCreate, "start"> | null =
    route &&
    copies !== null &&
    !splitsSpools &&
    !feeds.invalid &&
    !spoolPlan.blocked &&
    (effectiveStrategy !== "manual" || target)
      ? {
          ...route,
          ...(manualTarget &&
            feeds.assignments[manualTarget.id]?.length && {
              feed_assignment: feeds.assignments[manualTarget.id],
            }),
          start_options: startOptions.of(manualTarget?.id),
          priority,
          compatibility_policy: policy,
          ...spoolPlan.payload,
        }
      : null;
  const draft = start.queue(placement);
  const reservationInput =
    placement?.spool_selection_target && !feeds.loading && !pickerOpen
      ? { ...placement, mode: "queue" as const, quantity: copies ?? 1 }
      : null;
  const reservation = useReservationPreview(reservationInput);
  const draftKey = draft && !pickerOpen && !feeds.loading ? JSON.stringify([draft, copies]) : null;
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
      copies: number;
      session: number;
      stockStillCurrent: () => boolean;
    }) => {
      requireSessionVersion(command.session);
      if (!command.stockStillCurrent()) throw new SpoolReviewRequired();
      const key = requestKeys.keyFor(
        JSON.stringify([command.session, command.intent, command.copies]),
      );
      const jobs =
        command.copies > 1
          ? (await createFleetBatch(copiesOf(command.payload, command.copies), key)).jobs
          : [await enqueueFleetJob(command.payload, key)];
      requestKeys.settle();
      requireSessionVersion(command.session);
      return jobs;
    },
    onSuccess: (jobs, command) => {
      refreshFleet(client, command.session);
      if (command.session !== getSessionVersion()) return;
      for (const id of new Set(jobs.map((job) => job.model_id))) printHistoryChanged(client, id);
    },
  });
  function close() {
    if (!submitting.current) onClose();
  }
  async function submit(review?: NonNullable<typeof mismatchReview>) {
    const submittedDraft = latestDraft.current;
    if (
      submitting.current ||
      !draft ||
      copies === null ||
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
      if (!review && manualTarget) {
        const report =
          plateIndex == null
            ? await checkFleetCompatibility(draft.file_id, [manualTarget.id])
            : await checkFleetCompatibility(draft.file_id, [manualTarget.id], plateIndex);
        requireSessionVersion(session);
        if (latestDraft.current !== submittedDraft) return;
        const assessment = report.printers.find(
          (printer) => printer.printer_id === manualTarget.id,
        );
        if (report.file_id !== draft.file_id || !assessment) {
          setError(uiText("Compatibility check failed"));
          return;
        }
        const machine = otherMachine(report);
        if (policy === "allow_mismatch" && (machine || draft.spool_selection_target)) {
          const mismatches = reviewedMismatches(report, draft.file_id, [manualTarget.id]);
          if (!mismatches) {
            setError(uiText("Compatibility check failed"));
            return;
          }
          if (mismatches[0]) {
            setMismatchReview({ draft: submittedDraft, key: draftKey, mismatch: mismatches[0] });
            return;
          }
        } else if (policy === "safe" && assessment.verdict === "mismatch") {
          setError(mismatchText(report));
          return;
        }
      }
      const saved = await enqueue.mutateAsync({
        session,
        stockStillCurrent: spoolPlan.stockStillCurrent,
        intent: draft,
        copies,
        payload: review
          ? { ...draft, compatibility_confirmation: review.mismatch.compatibility_confirmation }
          : draft,
      });
      requireSessionVersion(session);
      const closesDraft = lifecycle.isLive() && latestDraft.current === submittedDraft;
      if (draft.spool_selection_target)
        void refreshReservations(client, session, closesDraft ? preview : undefined);
      if (lifecycle.isLive()) {
        toast.success(
          saved.some((job) => job.stock_held)
            ? uiText("reservations.queuedHeld")
            : copies > 1
              ? uiText("Created {value1}-copy batch", { value1: String(copies) })
              : uiText("Added to fleet queue"),
        );
        if (closesDraft) onClose();
      }
    } catch (cause) {
      if (parseApiError(cause).code === "enqueue_request_conflict") requestKeys.settle();
      if (
        session === getSessionVersion() &&
        lifecycle.isLive() &&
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
      if (session === getSessionVersion() && lifecycle.isLive()) setBusy(false);
    }
  }

  const elsewhere = useElsewhereReview(lastFailure, [manualTarget], draftKey, () => void submit());
  const advice = useQueueAdvice(
    file && plateReady && manualTarget
      ? { fileId: file.id, printerId: manualTarget.id, plateIndex }
      : null,
  );
  const estimate = sliced
    ? plates.data?.plate_metadata?.find((plate) => plate.number === plateIndex)?.metadata
    : file?.metadata;
  const facts = file ? plateFacts(estimate, advice?.estimate?.corrected_seconds) : [];
  function missing(): string | null {
    if (!file && repeatRevision)
      return uiText(
        chosen.isFetching ? "Loading..." : "This Revision cannot be queued on this printer.",
      );
    if (!file) return uiText("queue.chooseModel");
    if (sliced && plates.isPending) return uiText("Loading sliced plates…");
    if (sliced && plates.isError) return uiText("Couldn’t load sliced plates");
    if (!plateReady) return uiText("modelDetail.chooseSlicedPlate");
    if (lastFailure.problem) return uiText(lastFailure.problem);
    if (copies === null) return uiText("Enter a whole number of copies, at least 1.");
    if (effectiveStrategy === "manual" && !target)
      return uiText(
        fixedPrinterId === undefined
          ? "modelDetail.chooseQueuePrinter"
          : "This Revision cannot be queued on this printer.",
      );
    if (feeds.loading) return uiText("Loading AMS feeds…");
    if (feeds.problem) return feeds.problem;
    if (spoolPlan.checkingPrevious) return uiText("spoolman.repeat.checking");
    if (spoolPlan.blocked) return uiText("spoolman.selection.footer");
    if (splitsSpools) return uiText("queue.copiesOneSpool");
    return start.problem ? uiText(start.problem) : null;
  }
  const blocked = missing();
  return (
    <Modal
      open
      onClose={close}
      title={uiText("Add to queue")}
      dismissible={!busy}
      {...printDialogSize}
      footer={
        <PrintDialogFooter
          blocked={blocked}
          summary={queueSummary({ priority, start: start.planned, copies: copies ?? 1, facts })}
          busy={busy}
          onClose={close}
          command={{ type: "submit", form: "fleet-add-job-form" }}
        >
          {busy ? uiText("Queuing…") : uiText("Add to queue")}
        </PrintDialogFooter>
      }
    >
      <form
        id="fleet-add-job-form"
        onSubmit={(event) => {
          event.preventDefault();
          elsewhere.ask();
        }}
      >
        <fieldset disabled={busy} className="min-w-0">
          <PrintDialogColumns
            error={error}
            what={
              <>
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
                          {uiText("Sliced plate")}: {plateIndex}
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
                    label={uiText("Model")}
                    emptyLabel={uiText("queue.chooseModelPlaceholder")}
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
                {!repeatRevision && file && (
                  <SlicedPlateField
                    sliced={sliced}
                    query={plates}
                    value={plateIndex}
                    facts={facts}
                    onChange={(plate) => {
                      setChosenPlate(plate);
                      spoolPlan.reset();
                      setError(null);
                    }}
                  />
                )}
                {spoolPlan.retryPrevious && (
                  <ErrorState
                    title={
                      spoolPlan.reviewInventory
                        ? uiText("Couldn't load Spoolman spools.")
                        : undefined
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
                {spoolPlan.inventoryFailed &&
                  !spoolPlan.checkingPrevious &&
                  !spoolPlan.retryPrevious && (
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
                    group={(effectiveStrategy === "least_busy" && group) || null}
                  />
                )}
                {spoolPlan.previous && (
                  <ReportedSpoolmanHint reported={spoolPlan.previous.reported} />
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
              </>
            }
            whereTitle={uiText("Where to queue")}
            where={
              <>
                <FailedDestinationNote {...lastFailure} />
                {fixedPrinterId === undefined ? (
                  <QueueDestinationField
                    administrator={administrator}
                    strategy={effectiveStrategy}
                    onStrategyChange={(value) => {
                      setStrategy(value);
                      setError(null);
                    }}
                    printers={targets}
                    printer={target}
                    onPrinterChange={(value) => {
                      setPrinterId(value);
                      setError(null);
                    }}
                    groups={groups}
                    group={group}
                    onGroupChange={(value) => {
                      setGroup(value);
                      setError(null);
                    }}
                  >
                    <QueueCopiesField value={copiesText} onChange={setCopiesText} />
                  </QueueDestinationField>
                ) : (
                  <>
                    {!repeatRevision && (
                      <QueueCopiesField value={copiesText} onChange={setCopiesText} />
                    )}
                    {fixedPrinter && <QueueFixedPrinter printer={fixedPrinter} />}
                  </>
                )}
                {manualTarget && (
                  <QueueHistoryAdvice risk={advice?.risk ?? null} printerId={manualTarget.id} />
                )}
                {feeds.fields}
                {startOptions.field}
                {manualTarget?.access.can_view &&
                  (((fixedPrinterId ?? printerId) != null &&
                    manualTarget.provider === "moonraker") ||
                    feeds.fields !== null ||
                    (spoolPlan.field && spoolPlan.field.inventory.length > 0)) && (
                    <PrinterRecordedSlots key={manualTarget.id} printerId={manualTarget.id} />
                  )}
                <QueuePriorityField value={priority} onChange={setPriority} />
                <QueueStartField {...start.field} />
                {file && plateReady && manualTarget && (
                  <MismatchAdvice
                    fileId={file.id}
                    printerId={manualTarget.id}
                    plateIndex={plateIndex}
                    alreadyShown={error}
                  />
                )}
                <QueueCompatibilityField
                  checked={policy === "allow_mismatch"}
                  onChange={(checked) => {
                    setPolicy(checked ? "allow_mismatch" : "safe");
                    setError(null);
                  }}
                />
              </>
            }
          />
        </fieldset>
      </form>
      {elsewhere.dialog}
      <ConfirmModal
        open={mismatchReview !== null && mismatchReview.key === draftKey}
        onClose={() => setMismatchReview(null)}
        onConfirm={() => {
          setMismatchReview(null);
          if (mismatchReview) elsewhere.recheck(() => void submit(mismatchReview));
        }}
        {...mismatchReviewCopy(mismatchReview ? [mismatchReview.mismatch] : [])}
        confirmLabel={uiText("Print anyway")}
      >
        {mismatchReview && file && (
          <ul className="space-y-1 text-sm wrap-anywhere">
            {mismatchReviewFacts(
              `${revisionLabel(file)} · ${file.original_filename}`,
              plateIndex,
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

function copiesOf({ spool_plan, ...payload }: QueueJobCreate, quantity: number): BatchCreate {
  const spool = spool_plan?.[0];
  return {
    ...payload,
    ...(spool && {
      spool_id: spool.spool_id,
      spool_name: spool.spool_name,
      spool_filament_id: spool.spool_filament_id,
    }),
    quantity,
  };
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
  const payload: Pick<QueueJobCreate, "spool_plan" | "spool_selection_target"> =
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
