"use client";

import { useProjectFeeds } from "@/components/project-feed-picker";
import { SpoolPicker } from "@/components/spool-picker";
import { ComposerReservationPreview } from "@/components/composer-reservation-preview";
import { reservationReasonLabel, reservationRefusalReason } from "@/components/reservation-stock";
import { refreshReservations, useReservationPreview } from "@/features/printers/spool-reservations";
import {
  compatibilityConfirmationRequired,
  mismatchReviewFacts,
  reviewedMismatches,
  type ReviewedMismatch,
} from "@/features/printers/compatibility-confirmation";
import { useQueueAdvice } from "@/lib/queries/insights";
import { ReadFailure } from "@/components/read-failure";
import { ErrorState } from "@/components/ui/error-state";
import { parseApiError, userMessage } from "@/lib/errors";
import { isSpoolSelectionTargetChanged, spoolmanErrorMessage } from "@/lib/spoolman-failures";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { gcodePlatesOptions } from "@/lib/queries/file-plates";
import { occupiedDestinations, refusedBeforeStart } from "@/components/print-start";
import { StartAfterUploadField } from "@/components/start-after-upload-field";
import { refreshFleet } from "@/features/printers/queries";
import { QueueStartField } from "@/features/printers/start-field";
import { newStartDraft, plannedStart, useStartSchedule } from "@/features/printers/start-schedule";
import { chooseSpool, currentSpool, type SpoolChoice } from "@/features/printers/spool-plan";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { onAuthChange } from "@/lib/auth-store";

import { knownUiText } from "@/lib/locale";
import { uiMessage } from "@/lib/locale";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Link } from "@/lib/link";
import { ExternalLink, Info, Loader2, Minus, Plus, Send, WifiOff, X } from "lucide-react";
import { Printer3D } from "@/components/ui/printer-3d";

import {
  checkFleetCompatibility,
  createFleetBatch,
  enqueueFleetJob,
  sendToPrinter,
} from "@/lib/api";
import { currentPickerStock, usePrinters, useSpoolmanStatus, useSpools } from "@/lib/queries";
import { queryKeys } from "@/lib/query-client";
import { formatGrams } from "@/lib/format";
import { displayModelName } from "@/lib/display-name";
import { createTask, updateTask } from "@/lib/task-center";
import { toast } from "@/lib/toast";
import { createRequestKeys } from "@/lib/request-key";
import { useRequireAuth } from "@/lib/use-require-auth";
import { useAuth } from "@/lib/auth-context";
import {
  CompatibilityRead,
  FileRead,
  JobPriority,
  ModelPrinterFileRead,
  PrinterRead,
  QueueJobCreate,
  RoutingStrategy,
} from "@/types";
import { formatPlateEstimate } from "./format-plate-estimate";
import { revisionStatusLabel } from "./presentation";
import { ChoiceField } from "./choice-field";
import { PrintFilaments, PrintSlots } from "./print-materials";
import { QueueCorrectedEstimate, QueueHistoryAdvice } from "@/components/queue-advice";
import { revisionLabel } from "@/features/printers/saved-revision";
import {
  QueueCompatibilityField,
  QueueDialogActions,
  QueueDispatchDetails,
  QueuePriorityField,
  QueueRevisionPanel,
  QueueRoutingField,
  QueueTargetGroupField,
} from "@/components/queue-composer";
import { OptionPicker } from "@/components/ui/option-picker";
import { providerLabel } from "@/lib/printer-providers";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { Localized } from "@/components/ui/localized";
import { ConfirmModal } from "@/components/ui/confirm-modal";

function acceptsPrint(printer: PrinterRead, format: ReturnType<typeof printArtifactFormat> | null) {
  return (
    format !== null &&
    printer.access.can_print &&
    printer.capabilities.can_upload &&
    printer.capabilities.accepted_print_formats.includes(format)
  );
}

function online(printer: PrinterRead) {
  return printer.status !== "offline" && printer.status !== "unknown";
}

function printArtifactFormat(filename: string): "gcode_text" | "bgcode_binary" {
  return filename.toLowerCase().endsWith(".bgcode") ? "bgcode_binary" : "gcode_text";
}

/**
 * The four fleet commands this panel issues. Named as a seam so a test can
 * drive the panel and observe the submitted payload without a network; app
 * code never passes it and gets the real API client.
 */
export interface SendToCommands {
  checkFleetCompatibility: typeof checkFleetCompatibility;
  createFleetBatch: typeof createFleetBatch;
  enqueueFleetJob: typeof enqueueFleetJob;
  sendToPrinter: typeof sendToPrinter;
}

interface MismatchReview {
  draft: symbol;
  session: number;
  mismatches: ReviewedMismatch[];
}

const API_COMMANDS: SendToCommands = {
  checkFleetCompatibility,
  createFleetBatch,
  enqueueFleetJob,
  sendToPrinter,
};

function useDraftIdentity(draftKey: string | null) {
  // Reopening the same selections starts a new draft for receipt handling.
  const draftIdentity = useMemo(() => (draftKey === null ? null : Symbol()), [draftKey]);
  const latestDraft = useRef<symbol | null>(null);
  useLayoutEffect(() => {
    latestDraft.current = draftIdentity;
    return () => {
      latestDraft.current = null;
    };
  }, [draftIdentity]);

  return { draftIdentity, latestDraft };
}

export function SendToButtons({
  modelName,
  gcodeFiles,
  printerFiles,
  printerFilesUnavailable,
  open,
  onOpenChange,
  preselectFileId,
  preselectPlate,
  preselectPrinterId,
  commands = API_COMMANDS,
  compact = false,
  showPrinterStatus = true,
  initialDeliveryMode = "send",
  initialCopies = 1,
  dialogTitle,
  onDelivered,
  onJobs,
}: {
  modelName?: string;
  gcodeFiles: Pick<
    FileRead,
    | "id"
    | "original_filename"
    | "version"
    | "gcode_revision_number"
    | "revision_status"
    | "revision_label"
    | "is_recommended"
    | "metadata"
  >[];
  printerFiles: ModelPrinterFileRead[];
  /** Set when the copies already on printers could not be read. */
  printerFilesUnavailable?: { error: unknown; retry: () => void; retrying: boolean };
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  preselectPlate?: number | null;
  preselectFileId?: number;
  preselectPrinterId?: number;
  commands?: SendToCommands;
  compact?: boolean;
  showPrinterStatus?: boolean;
  initialDeliveryMode?: "send" | "queue";
  /** How many copies the queue form starts with. */
  initialCopies?: number;
  /** Matches the entry action that opened the composer, e.g. "Prepare print". */
  dialogTitle?: string;
  onDelivered?: (fileId: number, message: string) => void;
  /** Told every job a delivery made, also when some of its printers refused. */
  onJobs?: (jobIds: number[]) => void;
}) {
  const locale = useUiLocale();
  const preparingModel = onDelivered !== undefined;
  const commandClient = useQueryClient();
  const auth = useRequireAuth();
  const { user } = useAuth();
  const [internalOpen, setInternalOpen] = useState(false);
  const showSend = open ?? internalOpen;
  const setShowSend = onOpenChange ?? setInternalOpen;
  const defaultFile = gcodeFiles.find((f) => f.is_recommended) ?? gcodeFiles.at(-1);
  // The dialog also owns pending receipts and spool choices across openings.
  // Reset only the revision draft before committing a different opening intent.
  function initialRevision() {
    return {
      open: showSend,
      edited: false,
      preselectFileId,
      preselectPlate,
      fileId: preselectFileId ?? defaultFile?.id ?? null,
      plate: preselectFileId == null ? null : (preselectPlate ?? null),
    };
  }
  const [revision, setRevision] = useState(initialRevision);
  const selectedFileDetails = gcodeFiles.find((file) => file.id === revision.fileId);
  const selectedFile = selectedFileDetails?.id ?? null;
  const openingChanged = revision.open !== showSend;
  if (openingChanged) {
    setRevision(initialRevision());
  } else if (showSend && revision.fileId !== null && !selectedFileDetails) {
    // A withdrawn choice must stay empty even if a later refresh restores it.
    setRevision({ ...revision, edited: true, fileId: null, plate: null });
  } else if (
    !revision.edited &&
    revision.preselectFileId !== preselectFileId &&
    preselectFileId !== undefined
  ) {
    setRevision(initialRevision());
  } else if (
    !revision.edited &&
    (revision.preselectFileId !== preselectFileId || revision.preselectPlate !== preselectPlate)
  ) {
    setRevision({
      ...revision,
      preselectFileId,
      preselectPlate,
      plate: selectedFile === preselectFileId ? (preselectPlate ?? null) : revision.plate,
    });
  }
  const fileContext = modelName
    ? displayModelName(modelName)
    : selectedFileDetails?.original_filename;
  const selectedFileFormat = selectedFileDetails
    ? printArtifactFormat(selectedFileDetails.original_filename)
    : null;
  const sliced =
    selectedFileDetails?.original_filename.toLowerCase().endsWith(".gcode.3mf") === true;
  const platesQuery = useQuery(gcodePlatesOptions(showSend && sliced ? selectedFile : null));
  const plates = platesQuery.data?.plates ?? [];
  const plateIndex = sliced
    ? revision.plate !== null && plates.includes(revision.plate)
      ? revision.plate
      : plates.length === 1
        ? plates[0]
        : null
    : null;
  const plateReady =
    !sliced || (!platesQuery.isPending && !platesQuery.isError && plateIndex !== null);

  const [startPrint, setStartPrint] = useState(false);
  const [deliveryMode, setDeliveryMode] = useState<"send" | "queue">(initialDeliveryMode);
  const [previousMode, setPreviousMode] = useState(initialDeliveryMode);
  if (openingChanged || previousMode !== initialDeliveryMode) {
    setPreviousMode(initialDeliveryMode);
    setDeliveryMode(initialDeliveryMode);
  }
  const [requestedStrategy, setRoutingStrategy] = useState<RoutingStrategy>(
    preparingModel ? "manual" : "least_busy",
  );
  const routingStrategy = user?.is_superuser ? requestedStrategy : "manual";
  const [copies, setCopies] = useState(String(initialCopies));
  const quantity = Number(copies);
  const validQuantity = Number.isSafeInteger(quantity) && quantity > 0;
  const copiesErrorId = useId();
  const estimate = sliced
    ? platesQuery.data?.plate_metadata?.find((plate) => plate.number === plateIndex)?.metadata
    : selectedFileDetails?.metadata;
  const [priority, setPriority] = useState<JobPriority>("normal");
  const [startDraft, setStartDraft] = useState(newStartDraft);
  const [queueAllowMismatch, setQueueAllowMismatch] = useState(false);
  const [targetGroup, setTargetGroup] = useState("");
  const [queuePrinterId, setQueuePrinterId] = useState<number | null>(null);
  const deliveryModeName = useId();
  const [compatibility, setCompatibility] = useState<CompatibilityRead | null>(null);
  const [mismatchReview, setMismatchReview] = useState<MismatchReview | null>(null);
  const directRetryProofs = useRef(new Map<number, { scope: string; proof: string }>());
  // Spoolman inventory — only surfaced when the integration is enabled.
  const canReadSpools = user?.is_superuser === true;
  const spoolmanStatus = useSpoolmanStatus({ enabled: canReadSpools });
  const statusDenied = [401, 403].includes(parseApiError(spoolmanStatus.error).status);
  const spoolmanEnabled = canReadSpools && !statusDenied && spoolmanStatus.data?.enabled === true;
  const spoolsQuery = useSpools({ enabled: spoolmanEnabled });
  const spools = spoolsQuery.data ?? [];
  const [spoolChoice, setSpoolChoice] = useState<SpoolChoice | null>(null);
  const [rejectedSpoolTarget, setRejectedSpoolTarget] = useState<string>();
  const spoolAccessDenied =
    !canReadSpools || statusDenied || [401, 403].includes(parseApiError(spoolsQuery.error).status);
  const canChooseSpools = spoolmanEnabled && !spoolAccessDenied && spools.length > 0;
  const matchingSpool =
    spoolChoice && spoolmanEnabled && !spoolAccessDenied
      ? currentSpool(spoolChoice, spools)
      : undefined;
  const spoolChanged =
    spoolChoice !== null &&
    (!matchingSpool ||
      (rejectedSpoolTarget !== undefined &&
        spoolChoice.spool_selection_target === rejectedSpoolTarget));
  const selectedSpool = spoolChanged ? undefined : matchingSpool;
  const usesSpoolChoice = deliveryMode !== "queue" || quantity <= 1 || routingStrategy === "manual";
  const printersQuery = usePrinters({ refetchOnWindowFocus: showSend ? "always" : true });
  const printers = printersQuery.data ?? [];
  const printersLoading = printersQuery.isLoading;
  const [selectedPrinterIds, setSelectedPrinterIds] = useState<number[]>([]);
  // Keep successful or uncertain destinations out of a simple retry of the
  // same start action. A new dialog is a separate operator intent.
  const [retiredDirectIds, setRetiredDirectIds] = useState<number[]>([]);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submitting = useRef<number | null>(null);
  useEffect(
    () =>
      onAuthChange(() => {
        submitting.current = null;
        setSending(false);
        setError(null);
        setMismatchReview(null);
        directRetryProofs.current.clear();
        setRetiredDirectIds([]);
        setSpoolChoice(null);
        setRejectedSpoolTarget(undefined);
      }),
    [],
  );
  // Send failures live in local `error`; surface a printers load failure too.
  const displayError = error ?? (printersQuery.error ? userMessage(printersQuery.error) : null);

  const availablePrinters = printers.filter((printer) => acceptsPrint(printer, selectedFileFormat));
  // Capture an automatic destination once per revision. A fleet refresh can
  // revoke that destination, but must never choose a different one for us.
  const [destination, setDestination] = useState<{
    preselectPrinterId: number | undefined;
    fileId: number | null;
    edited: boolean;
  } | null>(null);
  if (openingChanged) setStartDraft(newStartDraft());
  if (openingChanged && !showSend) {
    setDestination(null);
    setQueueAllowMismatch(false);
    setRetiredDirectIds([]);
    setMismatchReview(null);
  }
  if (
    showSend &&
    selectedFile !== null &&
    !printersLoading &&
    (!destination ||
      (!destination.edited &&
        (destination.preselectPrinterId !== preselectPrinterId ||
          destination.fileId !== selectedFile)))
  ) {
    const suggested =
      preselectPrinterId !== undefined
        ? availablePrinters.find((printer) => printer.id === preselectPrinterId)
        : !preparingModel || availablePrinters.length === 1
          ? availablePrinters[0]
          : undefined;
    setDestination({ preselectPrinterId, fileId: selectedFile, edited: false });
    setSelectedPrinterIds(suggested ? [suggested.id] : []);
    setQueuePrinterId(preparingModel ? (suggested?.id ?? null) : null);
  }

  function editDestination() {
    setDestination({ preselectPrinterId, fileId: selectedFile, edited: true });
  }
  const verifiedDirectStart = startPrint && !!spoolChoice?.spool_selection_target;
  const retiredForStart = startPrint && retiredDirectIds.length > 0;
  const directSelection = showSend
    ? selectedPrinterIds.filter(
        (id) =>
          availablePrinters.some((printer) => printer.id === id) &&
          !(retiredForStart && retiredDirectIds.includes(id)),
      )
    : availablePrinters.slice(0, 1).map((printer) => printer.id);
  const selectedPrinters = availablePrinters.filter((printer) =>
    directSelection.includes(printer.id),
  );
  const selectedPrintersCanStart = selectedPrinters.every(
    (printer) => printer.capabilities.can_start,
  );
  const occupied = occupiedDestinations(selectedPrinters);
  const onlineCount = selectedPrinters.filter(online).length;
  const selectedUploads = printerFiles.filter(
    (row) =>
      row.file_id === selectedFile &&
      directSelection.includes(row.printer_id) &&
      !row.missing_since,
  );

  const groups = Array.from(
    new Set(
      printers
        .filter((printer) => printer.access.can_print)
        .flatMap((printer) => (printer.group ? [printer.group] : [])),
    ),
  ).sort();
  const queuePrinters = availablePrinters.filter(
    (printer) => !targetGroup || printer.group === targetGroup,
  );
  const requestedQueuePrinterId = queuePrinterId ?? preselectPrinterId ?? selectedPrinters[0]?.id;
  const queuePrinter = preparingModel
    ? queuePrinters.find((printer) => printer.id === queuePrinterId)
    : (queuePrinters.find((printer) => printer.id === requestedQueuePrinterId) ??
      (queuePrinterId === null && preselectPrinterId === undefined ? queuePrinters[0] : undefined));
  const missingGroup =
    preparingModel && routingStrategy !== "manual" && !groups.includes(targetGroup);

  const plateFilaments = sliced
    ? plateIndex === null
      ? []
      : (platesQuery.data?.filaments_by_plate?.[plateIndex] ?? [])
    : null;
  const feedTargets =
    !showSend || !sliced || plateIndex == null
      ? []
      : deliveryMode === "queue"
        ? routingStrategy === "manual" && queuePrinter?.provider === "bambu_lan"
          ? [queuePrinter]
          : []
        : startPrint
          ? selectedPrinters.filter((printer) => printer.provider === "bambu_lan")
          : [];
  const feeds = useProjectFeeds(`${selectedFile}/${plateIndex}`, feedTargets, plateFilaments ?? []);
  const explicitPrinter =
    deliveryMode === "queue"
      ? routingStrategy === "manual"
        ? queuePrinter
        : undefined
      : selectedPrinters.length === 1
        ? selectedPrinters[0]
        : undefined;
  const choice = usesSpoolChoice ? spoolChoice : null;
  const spoolPayload = choice ?? { spool_id: null, spool_name: null, spool_filament_id: null };
  const start = useStartSchedule({
    draft: startDraft,
    target:
      showSend && deliveryMode === "queue" && selectedFile && plateReady
        ? {
            fileId: selectedFile,
            plateIndex: sliced ? plateIndex : null,
            strategy: routingStrategy,
            printerId: routingStrategy === "manual" ? (queuePrinter?.id ?? null) : null,
            targetGroup: targetGroup.trim() || null,
          }
        : null,
  });
  const placement: Omit<QueueJobCreate, "start"> | null =
    selectedFile &&
    plateReady &&
    validQuantity &&
    !missingGroup &&
    (routingStrategy !== "manual" || queuePrinter)
      ? {
          file_id: selectedFile,
          plate_index: sliced ? plateIndex : undefined,
          strategy: routingStrategy,
          printer_id: routingStrategy === "manual" ? queuePrinter?.id : undefined,
          ...spoolPayload,
          feed_assignment:
            queuePrinter && feeds.assignments[queuePrinter.id]?.length
              ? feeds.assignments[queuePrinter.id]
              : undefined,
          priority,
          target_group: targetGroup.trim() || null,
          compatibility_policy: queueAllowMismatch ? "allow_mismatch" : "safe",
        }
      : null;
  const queueDraft: QueueJobCreate | null =
    placement && start.request
      ? { ...placement, ...(start.request.mode !== "asap" && { start: start.request }) }
      : null;
  const reservationInput =
    showSend &&
    selectedFile &&
    plateReady &&
    !feeds.invalid &&
    !feeds.loading &&
    selectedSpool &&
    choice?.spool_selection_target
      ? deliveryMode === "queue"
        ? placement && { ...placement, mode: "queue" as const, quantity }
        : startPrint &&
            explicitPrinter?.capabilities.can_start &&
            (!preparingModel || onlineCount === 1)
          ? {
              mode: "send" as const,
              file_id: selectedFile,
              plate_index: sliced ? plateIndex : undefined,
              strategy: "manual" as const,
              printer_id: explicitPrinter.id,
              feed_assignment: feeds.assignments[explicitPrinter.id],
              ...choice,
            }
          : null
      : null;
  const reservation = useReservationPreview(reservationInput);
  const draftKey =
    !showSend || selectedFile === null || !plateReady || feeds.loading || feeds.invalid
      ? null
      : JSON.stringify(
          deliveryMode === "queue"
            ? [deliveryMode, queueDraft, quantity]
            : [
                deliveryMode,
                selectedFile,
                plateIndex,
                startPrint,
                directSelection,
                feeds.assignments,
                choice,
              ],
        );
  const { draftIdentity, latestDraft } = useDraftIdentity(draftKey);
  const latestDialog = useRef<symbol | null>(null);
  const [requestKeys] = useState(createRequestKeys);
  useLayoutEffect(() => {
    latestDialog.current = showSend ? Symbol() : null;
    return () => {
      latestDialog.current = null;
      requestKeys.settle();
    };
  }, [requestKeys, showSend]);
  useLayoutEffect(() => {
    directRetryProofs.current.clear();
  }, [showSend, selectedFile, plateIndex]);
  const recordedSlotPrinter =
    preparingModel && showSend && explicitPrinter?.access.can_view ? explicitPrinter : undefined;
  const needsShown = plateReady && feeds.fields === null;

  function reportDelivery(fileId: number, message: string) {
    if (onDelivered) onDelivered(fileId, message);
    else toast.success(message);
  }

  function selectSpool(id: number | null) {
    directRetryProofs.current.clear();
    if (id === null) setSpoolChoice(null);
    else {
      const selected = spools.find((candidate) => candidate.id === id);
      if (!selected) return;
      const next = chooseSpool(selected);
      setSpoolChoice(next);
      setError(null);
      if (
        reservation.isEnabled &&
        choice?.spool_id === next.spool_id &&
        choice.spool_filament_id === next.spool_filament_id &&
        choice.spool_selection_target === next.spool_selection_target
      ) {
        void reservation.refetch();
      }
    }
  }

  function rejectSpoolTarget(choice: SpoolChoice | null) {
    setRejectedSpoolTarget(choice?.spool_selection_target);
    void spoolsQuery.refetch();
  }

  async function send(allowMismatch = false, review?: MismatchReview) {
    const submittedDraft = latestDraft.current;
    if (
      submittedDraft === null ||
      submitting.current !== null ||
      sending ||
      feeds.loading ||
      feeds.invalid ||
      (usesSpoolChoice && spoolChanged) ||
      (review && (review.draft !== submittedDraft || review.session !== getSessionVersion()))
    )
      return;
    const session = getSessionVersion();
    submitting.current = session;
    setSending(true);
    try {
      await deliver(allowMismatch, submittedDraft, session, review);
    } finally {
      if (submitting.current === session) submitting.current = null;
      if (session === getSessionVersion()) setSending(false);
    }
  }

  async function deliver(
    allowMismatch: boolean,
    submittedDraft: symbol,
    session: number,
    review?: MismatchReview,
  ) {
    if (
      !selectedFileDetails ||
      selectedFile === null ||
      !plateReady ||
      (deliveryMode === "queue" && !validQuantity)
    )
      return;
    const submittedDialog = latestDialog.current;
    const preview = reservationInput
      ? { input: reservationInput, refetch: reservation.refetch }
      : undefined;
    const targetPrinterIds =
      deliveryMode === "send"
        ? selectedPrinters.map((printer) => printer.id)
        : routingStrategy === "manual" && queuePrinter
          ? [queuePrinter.id]
          : [];
    const boundManual =
      !!choice?.spool_selection_target &&
      (deliveryMode === "queue" ? routingStrategy === "manual" : startPrint);
    function targetsStillCurrent() {
      if (latestDraft.current !== submittedDraft) return false;
      // Query may have newer plate or permission data than the rendered draft.
      if (plateIndex !== null) {
        const currentPlates = commandClient.getQueryState(
          gcodePlatesOptions(selectedFile).queryKey,
        );
        if (currentPlates?.status !== "success" || !currentPlates.data?.plates.includes(plateIndex))
          return false;
      }
      const current = commandClient.getQueryData<PrinterRead[]>(queryKeys.printers);
      return targetPrinterIds.every((id) =>
        current?.some(
          (printer) =>
            printer.id === id &&
            acceptsPrint(printer, selectedFileFormat) &&
            (deliveryMode !== "send" || !startPrint || printer.capabilities.can_start) &&
            (deliveryMode !== "send" || !preparingModel || online(printer)),
        ),
      );
    }
    const retryScope = (printerId: number) =>
      JSON.stringify([session, selectedFile, plateIndex, choice, feeds.assignments[printerId]]);
    let mismatches = review?.mismatches ?? [];
    if (!review && (boundManual || !allowMismatch) && targetPrinterIds.length > 0) {
      try {
        const report =
          plateIndex == null
            ? await commands.checkFleetCompatibility(selectedFile, targetPrinterIds)
            : await commands.checkFleetCompatibility(selectedFile, targetPrinterIds, plateIndex);
        requireSessionVersion(session);
        if (!targetsStillCurrent()) return;
        setCompatibility(report);
        if (boundManual) {
          const reviewed = reviewedMismatches(report, selectedFile, targetPrinterIds);
          if (!reviewed) {
            setError(uiText("Compatibility check failed"));
            return;
          }
          mismatches = reviewed;
        }
        const needsReview = boundManual
          ? mismatches.some((row) => {
              const retry = directRetryProofs.current.get(row.printer_id);
              return (
                deliveryMode === "queue" ||
                retry?.scope !== retryScope(row.printer_id) ||
                retry?.proof !== row.compatibility_confirmation
              );
            })
          : (deliveryMode === "queue" || startPrint) &&
            report.printers.some((row) => row.verdict === "mismatch");
        if (needsReview) {
          setMismatchReview({ draft: submittedDraft, session, mismatches });
          return;
        }
      } catch (e: any) {
        if (session !== getSessionVersion() || latestDraft.current !== submittedDraft) return;
        setError(userMessage(e));
        return;
      }
    }
    if (!targetsStillCurrent()) return;
    if (choice) {
      const stock = currentPickerStock(commandClient);
      // The picker already explains why this draft is blocked. Its warning
      // follows the next successful read, unlike a sticky send error.
      if (!stock || !currentSpool(choice, stock)) return;
    }
    if (deliveryMode === "queue") {
      if (!queueDraft) return;
      setError(null);
      try {
        const payload: QueueJobCreate = {
          ...queueDraft,
          compatibility_policy: allowMismatch ? "allow_mismatch" : "safe",
          ...(mismatches[0] && {
            compatibility_confirmation: mismatches[0].compatibility_confirmation,
          }),
        };
        const key = requestKeys.keyFor(JSON.stringify([session, queueDraft, quantity]));
        const rows =
          quantity > 1
            ? (await commands.createFleetBatch({ ...payload, quantity }, key)).jobs
            : [await commands.enqueueFleetJob(payload, key)];
        requestKeys.settle();
        requireSessionVersion(session);
        refreshFleet(commandClient, session);
        onJobs?.(rows.map((row) => row.id));
        const closesDraft = latestDraft.current === submittedDraft;
        if (choice?.spool_selection_target)
          void refreshReservations(commandClient, session, closesDraft ? preview : undefined);
        const message = rows.some((row) => row.stock_held)
          ? uiText("reservations.queuedHeld")
          : quantity > 1
            ? uiText("Created {value1}-copy batch", { value1: String(quantity) })
            : uiText("Added to fleet queue");
        if (closesDraft) {
          setShowSend(false);
          reportDelivery(selectedFile, message);
        } else toast.success(message);
      } catch (e: any) {
        if (parseApiError(e).code === "enqueue_request_conflict") requestKeys.settle();
        if (session !== getSessionVersion() || latestDraft.current !== submittedDraft) return;
        if (isSpoolSelectionTargetChanged(e)) rejectSpoolTarget(choice);
        else setError(userMessage(e));
        if (choice?.spool_selection_target) void refreshReservations(commandClient, session);
      }
      return;
    }
    if (
      selectedPrinters.length === 0 ||
      (preparingModel && onlineCount !== selectedPrinters.length)
    )
      return;
    if (startPrint && !selectedPrintersCanStart) {
      setError(uiText("One or more selected printers support upload only."));
      return;
    }
    const taskId = createTask({
      title: uiMessage("Send {value1}", { value1: selectedFileDetails.original_filename }),
      detail: uiMessage("printers.sending", {
        value1: String(selectedPrinters.length),
        count: Number(selectedPrinters.length),
      }),
      status: "running",
      progress: 5,
    });
    setError(null);
    const proofs = new Map(
      mismatches.map((row) => [row.printer_id, row.compatibility_confirmation]),
    );
    try {
      let completed = 0;
      const results = await Promise.allSettled(
        selectedPrinters.map(async (printer) => {
          const proof = proofs.get(printer.id);
          const job = await commands.sendToPrinter(printer.id, {
            file_id: selectedFile,
            plate_index: sliced ? plateIndex : undefined,
            start_print: startPrint,
            feed_assignment: feeds.assignments[printer.id]?.length
              ? feeds.assignments[printer.id]
              : undefined,
            ...spoolPayload,
            compatibility_policy: (boundManual ? proof : allowMismatch) ? "allow_mismatch" : "safe",
            ...(proof && { compatibility_confirmation: proof }),
          });
          requireSessionVersion(session);
          refreshFleet(commandClient, session);
          completed += 1;
          updateTask(taskId, {
            detail: uiMessage("{value1}/{value2} printers completed", {
              value1: String(completed),
              value2: String(selectedPrinters.length),
            }),
            status: "running",
            progress: 10 + (completed / selectedPrinters.length) * 85,
          });
          return { printer, job };
        }),
      );

      requireSessionVersion(session);
      const successes = results.filter((result) => result.status === "fulfilled");
      if (successes.length > 0) onJobs?.(successes.map(({ value }) => value.job.id));
      const failures = results
        .map((result, index) => ({ result, printer: selectedPrinters[index] }))
        .filter(
          (
            entry,
          ): entry is {
            result: PromiseRejectedResult;
            printer: (typeof selectedPrinters)[number];
          } => entry.result.status === "rejected",
        );

      if (failures.length > 0) {
        if (verifiedDirectStart) void refreshReservations(commandClient, session);
        let retired: number[] = [];
        const staleRecipients = failures.filter(({ result }) =>
          isSpoolSelectionTargetChanged(result.reason),
        );
        if (staleRecipients.length && latestDraft.current === submittedDraft)
          rejectSpoolTarget(choice);
        if (verifiedDirectStart) {
          retired = successes.map(({ value }) => value.printer.id);
          const retryProofs = new Map<number, { scope: string; proof: string }>();
          for (const { printer, result } of failures) {
            const error = parseApiError(result.reason);
            const needsNewReview =
              isSpoolSelectionTargetChanged(result.reason) ||
              compatibilityConfirmationRequired(error);
            const definitelyRefused =
              needsNewReview || reservationRefusalReason(error) || refusedBeforeStart(error);
            if (!definitelyRefused) retired.push(printer.id);
            const proof = proofs.get(printer.id);
            if (proof && definitelyRefused && !needsNewReview) {
              retryProofs.set(printer.id, { proof, scope: retryScope(printer.id) });
            }
          }
          if (latestDialog.current === submittedDialog) {
            setRetiredDirectIds((current) => [...current, ...retired]);
            setSelectedPrinterIds((current) => current.filter((id) => !retired.includes(id)));
          }
          if (latestDraft.current === submittedDraft) directRetryProofs.current = retryProofs;
        } else if (staleRecipients.length && latestDraft.current === submittedDraft) {
          // A stale admission refused before dispatch. Preserve only those
          // destinations for retry, never a success or an ambiguous delivery.
          setSelectedPrinterIds(staleRecipients.map(({ printer }) => printer.id));
        }
        const reasons = failures
          .map(({ printer, result }) => {
            const reason = reservationRefusalReason(parseApiError(result.reason));
            const failure = reason ? reservationReasonLabel(reason) : userMessage(result.reason);
            const needsReview = retired.includes(printer.id);
            return `${printer.name}: ${failure}${needsReview ? ` ${uiText("reservations.directReviewOutcome")}` : ""}`;
          })
          .join("; ");
        const outcome = uiMessage("{value1}/{value2} printers succeeded — {value3}", {
          value1: String(successes.length),
          value2: String(selectedPrinters.length),
          value3: String(reasons),
        });
        if (latestDraft.current === submittedDraft) setError(uiText(outcome.key, outcome.values));
        updateTask(taskId, {
          detail: outcome,
          status: successes.length > 0 ? "completed" : "failed",
          progress: 100,
        });
        toast.warning(uiText("Some sends failed"), reasons);
      } else {
        const closesDraft = latestDraft.current === submittedDraft;
        if (verifiedDirectStart) {
          void refreshReservations(commandClient, session, closesDraft ? preview : undefined);
          if (latestDialog.current === submittedDialog) {
            const completedIds = successes.map(({ value }) => value.printer.id);
            setRetiredDirectIds((current) => [...current, ...completedIds]);
            setSelectedPrinterIds((current) => current.filter((id) => !completedIds.includes(id)));
          }
        }
        updateTask(taskId, {
          detail: startPrint
            ? uiMessage("Print started on selected printers")
            : uiMessage("Sent to selected printers"),
          status: "completed",
          progress: 100,
        });
        const message = uiText(startPrint ? "printers.started" : "printers.sent", {
          value1: String(successes.length),
          count: successes.length,
        });
        if (closesDraft) {
          setShowSend(false);
          reportDelivery(selectedFile, message);
        } else toast.success(message);
      }
    } catch (e: any) {
      if (session !== getSessionVersion()) return;
      if (latestDraft.current === submittedDraft) setError(userMessage(e));
      updateTask(taskId, {
        // A failed task's detail is a code; the task list words it.
        detail: parseApiError(e).code,
        status: "failed",
        progress: 100,
      });
    }
  }

  const advice = useQueueAdvice(
    showSend &&
      deliveryMode === "queue" &&
      routingStrategy === "manual" &&
      queuePrinter &&
      selectedFileDetails &&
      (!sliced || plateIndex !== null)
      ? {
          fileId: selectedFileDetails.id,
          printerId: queuePrinter.id,
          plateIndex: sliced ? plateIndex : null,
          spoolFilamentId: selectedSpool?.filament_id ?? undefined,
        }
      : null,
  );
  const plateFacts = [
    advice?.estimate
      ? `${formatPlateEstimate("estimated_time_s", advice.estimate.corrected_seconds)} ${uiText("(corrected)")}`
      : estimate?.estimated_time_s == null
        ? null
        : formatPlateEstimate("estimated_time_s", estimate.estimated_time_s),
    estimate?.filament_weight_g == null
      ? null
      : formatPlateEstimate("filament_weight_g", estimate.filament_weight_g),
  ]
    .filter(Boolean)
    .join(" · ");
  // The selected spool belongs to one file or selected plate.
  const requiredWeightG = estimate?.filament_weight_g ?? null;
  const ready = compact ? printers.filter((printer) => printer.status === "ready").length : 0;
  const busy = compact
    ? printers.filter((printer) => printer.status === "printing" || printer.status === "paused")
        .length
    : 0;
  const unavailable = printers.length - ready - busy;
  const spoolCoverageWarning =
    usesSpoolChoice &&
    selectedSpool &&
    (!selectedSpool.selection_target || (deliveryMode === "send" && !startPrint))
      ? requiredWeightG == null
        ? uiText(
            sliced
              ? "materials.plateWeightUnknown"
              : "This revision's filament weight is unknown — can't verify it fits the selected spool.",
          )
        : selectedSpool.remaining_weight == null
          ? uiText(
              "The selected spool has no tracked remaining weight — can't verify it covers this print.",
            )
          : requiredWeightG > selectedSpool.remaining_weight
            ? uiText(
                sliced
                  ? "materials.plateWeightMismatch"
                  : "This revision needs ~{value1}; the selected spool has ~{value2} left.",
                {
                  value1: String(formatGrams(requiredWeightG)),
                  value2: String(formatGrams(selectedSpool.remaining_weight)),
                },
              )
            : null
      : null;

  const queuing = deliveryMode === "queue";
  const blockedReasonId = useId();
  // Say what is missing beside the disabled primary action instead of leaving it silent.
  const blockedReason = !selectedFile
    ? uiText("Choose a revision")
    : feeds.loading
      ? uiText("Loading AMS feeds…")
      : feeds.invalid
        ? uiText("Assign a feed for each filament.")
        : usesSpoolChoice && spoolChanged
          ? uiText("spoolman.selection.footer")
          : sliced && !plateReady
            ? platesQuery.isPending
              ? uiText("Loading sliced plates…")
              : platesQuery.isError
                ? uiText("Couldn’t load sliced plates")
                : uiText("modelDetail.chooseSlicedPlate")
            : queuing
              ? missingGroup
                ? uiText("Choose a target group to continue.")
                : routingStrategy === "manual" && !queuePrinter
                  ? uiText("modelDetail.chooseQueuePrinter")
                  : !validQuantity
                    ? uiText("Enter a whole number of copies, at least 1.")
                    : start.problem && uiText(start.problem)
              : selectedPrinters.length === 0
                ? uiText("modelDetail.choosePrinter")
                : preparingModel && onlineCount !== selectedPrinters.length
                  ? uiText("Choose online printers to send now.")
                  : occupied && (startPrint || !occupied.takesFile)
                    ? occupied.reason
                    : null;
  const queueDestination =
    routingStrategy === "manual"
      ? (queuePrinter?.name ?? uiText("Choose printer"))
      : preparingModel && targetGroup
        ? targetGroup
        : routingStrategy === "default"
          ? uiText("Default printer")
          : uiText("Least busy");
  const startsAt = plannedStart(start);
  const readyRevision = selectedFileDetails
    ? uiText("Rev {value1}", {
        value1: String(selectedFileDetails.gcode_revision_number ?? selectedFileDetails.version),
      })
    : null;
  const readySummary =
    blockedReason === null && readyRevision
      ? [
          readyRevision,
          sliced && plateIndex !== null
            ? uiText("Plate {value1}", { value1: String(plateIndex).padStart(2, "0") })
            : null,
        ]
          .filter(Boolean)
          .join(" · ") +
        ` → ${
          deliveryMode === "queue"
            ? String(queueDestination)
            : selectedPrinters.map((printer) => printer.name).join(", ")
        }${queuing && startsAt ? ` · ${uiText("fleet.start.starts", { when: startsAt })}` : ""}`
      : null;

  return (
    <Localized>
      <>
        <ConfirmModal
          open={mismatchReview !== null && mismatchReview.draft === draftIdentity}
          onClose={() => setMismatchReview(null)}
          onConfirm={() => {
            setMismatchReview(null);
            if (mismatchReview) void send(true, mismatchReview);
          }}
          title={uiText("Print with a known material mismatch?")}
          description={uiText(
            "The selected G-code material or nozzle does not match the printer’s known loaded state. Continuing records an audited override. Color differences alone do not block printing.",
          )}
          confirmLabel={uiText("Print anyway")}
        >
          {mismatchReview && mismatchReview.mismatches.length > 0 && selectedFileDetails && (
            <ul className="space-y-1 text-sm wrap-anywhere">
              {mismatchReviewFacts(
                `${revisionLabel(selectedFileDetails)} · ${selectedFileDetails.original_filename}`,
                plateIndex,
                mismatchReview.mismatches,
                (id) => printers.find((printer) => printer.id === id)?.name,
              ).map(({ key, text }) => (
                <li key={key}>{text}</li>
              ))}
            </ul>
          )}
        </ConfirmModal>
        {showPrinterStatus && (
          <div className={compact ? "detail-printer-status" : "space-y-3"}>
            {compact ? (
              <div className="detail-printer-summary">
                <strong>{uiText("Printer status")}</strong>
                {printersLoading ? (
                  <span>{uiText("Checking…")}</span>
                ) : printers.length === 0 ? (
                  <span>{uiText("No printers")}</span>
                ) : (
                  <>
                    <span data-status={ready > 0 ? "ready" : undefined}>
                      <i aria-hidden="true" />
                      {uiText("{count} ready", { count: ready })}
                    </span>
                    {busy > 0 && (
                      <span data-status="printing">
                        <i aria-hidden="true" />
                        {uiText("{count} in use", { count: busy })}
                      </span>
                    )}
                    {unavailable > 0 && (
                      <span>
                        <i aria-hidden="true" />
                        {uiText("{count} unavailable", { count: unavailable })}
                      </span>
                    )}
                  </>
                )}
              </div>
            ) : (
              <div className="flex items-center justify-between gap-3">
                <span className="font-mono text-xs uppercase tracking-wider text-muted-foreground">
                  {uiText("Printer status")}
                </span>
                <div className="flex items-center gap-1.5 rounded-md border border-border bg-background px-2 py-1">
                  {printersLoading ? (
                    <>
                      <Loader2 className="h-3 w-3 animate-spin text-muted-foreground" />
                      <span className="font-mono text-xs text-muted-foreground">
                        {uiText("Checking…")}
                      </span>
                    </>
                  ) : printers.length === 0 ? (
                    <>
                      <WifiOff className="h-3 w-3 text-muted-foreground" />
                      <span className="font-mono text-xs text-muted-foreground">
                        {uiText("No printers")}
                      </span>
                    </>
                  ) : selectedPrinters.length > 0 && onlineCount > 0 ? (
                    <>
                      <span className="h-2 w-2 rounded-full bg-success" />
                      <span className="font-mono text-xs font-bold tracking-wider text-success">
                        {uiText("{value1}/{value2} online", {
                          value1: String(onlineCount ?? ""),
                          value2: String(selectedPrinters.length ?? ""),
                        })}
                      </span>
                    </>
                  ) : (
                    <>
                      <WifiOff className="h-3 w-3 text-warning" />
                      <span className="font-mono text-xs capitalize text-warning">
                        {uiText("No selected printer online")}
                      </span>
                    </>
                  )}
                </div>
              </div>
            )}
            {displayError && !showSend && (
              <div className="rounded border border-error/30 bg-error-container/20 p-2 text-2xs text-error font-mono break-words">
                {displayError}
              </div>
            )}

            {compact ? (
              <Button asChild variant="ghost" size="sm">
                <Link href="/printers">{uiText("Manage printers")}</Link>
              </Button>
            ) : printers.length === 0 ? (
              <div className="space-y-2 rounded border border-outline-variant bg-surface-container-lowest p-3">
                <div className="flex items-center gap-2">
                  <WifiOff className="h-4 w-4 text-on-surface-variant" />
                  <span className="font-mono text-xs uppercase tracking-wider text-on-surface">
                    {uiText("No printers configured")}
                  </span>
                </div>
                <p className="font-mono text-2xs text-on-surface-variant leading-relaxed">
                  {uiText("Connect a supported printer to send files directly from the Vault.")}
                </p>
                <Button asChild size="sm" className="mt-1 w-full">
                  <Link href="/printers">
                    <Printer3D className="h-4 w-4" />
                    {uiText(" Configure printer")}
                  </Link>
                </Button>
              </div>
            ) : (
              <div className="flex flex-col gap-2">
                <Button
                  onClick={() => {
                    if (!auth.isAuthenticated) {
                      auth.showAuthRequiredToast();
                      return;
                    }
                    setShowSend(true);
                  }}
                  disabled={!auth.isAuthenticated}
                  className="w-full"
                >
                  {!auth.isAuthenticated ? (
                    <>
                      <Send className="h-4 w-4" />
                      {uiText(" Sign in to send")}
                    </>
                  ) : (
                    <>
                      <Send className="h-4 w-4" />
                      {uiText(" Send to printer")}
                    </>
                  )}
                </Button>
                <Button asChild variant="outline" size="sm" className="w-full">
                  <Link href="/printers">{uiText("Manage printers")}</Link>
                </Button>
              </div>
            )}
          </div>
        )}

        <Modal
          open={showSend}
          onClose={() => {
            if (!sending) setShowSend(false);
          }}
          title={
            dialogTitle
              ? dialogTitle
              : queuing
                ? uiText("Add to queue")
                : selectedFileDetails
                  ? uiText("Send Rev {value1} to printer", {
                      value1: String(
                        selectedFileDetails.gcode_revision_number ?? selectedFileDetails.version,
                      ),
                    })
                  : uiText("Send to printer")
          }
          description={
            dialogTitle && selectedFileDetails ? (
              <span className="wrap-anywhere">
                {uiText("Rev {value1}", {
                  value1: String(
                    selectedFileDetails.gcode_revision_number ?? selectedFileDetails.version,
                  ),
                })}
                {fileContext ? ` · ${fileContext}` : ""}
              </span>
            ) : fileContext ? (
              <span className="wrap-anywhere">{fileContext}</span>
            ) : undefined
          }
          dismissible={!sending}
          headerExtra={
            <fieldset className="shrink-0" disabled={sending}>
              <legend className="sr-only">{uiText("Action")}</legend>
              <div className="inline-flex max-w-full flex-wrap gap-1 rounded-md border border-border bg-muted p-1">
                {(
                  [
                    { value: "send", label: uiText("Send now") },
                    { value: "queue", label: uiText("Add to queue") },
                  ] as const
                ).map(({ value, label }) => (
                  <label key={value} className="relative">
                    <input
                      type="radio"
                      name={deliveryModeName}
                      checked={deliveryMode === value}
                      className="peer absolute inset-0 m-0 size-full cursor-action opacity-0"
                      onChange={(event) => {
                        const scrollBody = event.currentTarget
                          .closest<HTMLElement>("[role=dialog]")
                          ?.querySelector<HTMLDivElement>(".queue-compose-body");
                        if (scrollBody) scrollBody.scrollTop = 0;
                        directRetryProofs.current.clear();
                        setDeliveryMode(value);
                        if (value === "queue") {
                          setStartPrint(false);
                          if (!user?.is_superuser) setRoutingStrategy("manual");
                        }
                      }}
                    />
                    <span className="flex min-h-8 items-center gap-2 px-3 text-sm font-medium text-muted-foreground peer-checked:bg-accent peer-checked:text-accent-foreground peer-focus-visible:ring-2 peer-focus-visible:ring-inset peer-focus-visible:ring-ring">
                      {label}
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>
          }
          footer={
            queuing ? (
              <>
                {blockedReason === null && readySummary && (
                  <p className="me-auto text-sm text-muted-foreground">{readySummary}</p>
                )}
                {blockedReason && (
                  <p
                    id={blockedReasonId}
                    className="me-auto flex items-center gap-2 text-sm text-muted-foreground"
                  >
                    <Info className="size-4 shrink-0" aria-hidden />
                    {blockedReason}
                  </p>
                )}
                <QueueDialogActions
                  busy={sending}
                  canSubmit={blockedReason === null}
                  onClose={() => setShowSend(false)}
                  submit={{ onClick: () => void send(queueAllowMismatch) }}
                />
              </>
            ) : (
              <>
                {blockedReason === null && readySummary && (
                  <p className="me-auto text-sm text-muted-foreground">{readySummary}</p>
                )}
                {blockedReason && (
                  <p
                    id={blockedReasonId}
                    className="me-auto flex items-center gap-2 text-sm text-muted-foreground"
                  >
                    <Info className="size-4 shrink-0" aria-hidden />
                    {blockedReason}
                  </p>
                )}
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => setShowSend(false)}
                  disabled={sending}
                >
                  {uiText("Cancel")}
                </Button>
                <Button
                  size="sm"
                  onClick={() => void send()}
                  aria-describedby={blockedReason ? blockedReasonId : undefined}
                  loading={sending}
                  disabled={blockedReason !== null || (startPrint && !selectedPrintersCanStart)}
                >
                  {sending
                    ? uiText("Sending…")
                    : startPrint
                      ? uiText("Send & start print")
                      : uiText("Send to printer")}
                </Button>
              </>
            )
          }
          className={preparingModel ? "h-180 max-w-220" : "print-task-dialog max-w-240"}
          bodyClassName="queue-compose-body flex-1 p-0"
        >
          <div data-testid="send-dialog-scroll-region" className="flex min-h-full min-w-0 flex-col">
            <div className={queuing && !preparingModel ? "queue-compose flex-1" : "flex-1 p-6"}>
              <div
                className={
                  queuing && !preparingModel ? "queue-compose-fields" : "detail-delivery-layout"
                }
              >
                <div className="min-w-0 space-y-5">
                  <h3 className="prepare-group-heading">{uiText("What to print")}</h3>
                  <div className="space-y-4">
                    <QueueRevisionPanel>
                      <OptionPicker
                        label={uiText("Revision")}
                        searchPlaceholder={uiText("Search revisions")}
                        disabled={sending}
                        placeholder={uiText("Choose a revision")}
                        value={selectedFile}
                        onChange={(fileId) =>
                          setRevision({ ...revision, edited: true, fileId, plate: null })
                        }
                        options={gcodeFiles.map((file) => ({
                          value: file.id,
                          label: `${uiText("Rev ")}${file.gcode_revision_number ?? file.version}${file.revision_label ? ` · ${file.revision_label}` : ""}${file.is_recommended ? uiText(" · Recommended") : ""}`,
                          description:
                            [
                              file.original_filename,
                              file.metadata?.material_type,
                              file.metadata?.layer_height_mm != null
                                ? `${file.metadata.layer_height_mm} mm`
                                : null,
                              file.metadata?.nozzle_diameter_mm != null
                                ? `${file.metadata.nozzle_diameter_mm} mm ${uiText("Nozzle")}`
                                : null,
                            ]
                              .filter(Boolean)
                              .join(" · ") || file.original_filename,
                        }))}
                      />
                    </QueueRevisionPanel>
                    {printerFilesUnavailable && (
                      <ErrorState
                        title={uiText("Couldn't check which files are already on the printers.")}
                        message={userMessage(printerFilesUnavailable.error)}
                        retryLabel={uiText("Retry")}
                        onRetry={printerFilesUnavailable.retry}
                        retrying={printerFilesUnavailable.retrying}
                      />
                    )}
                    {preparingModel && selectedFileDetails && !sliced && (
                      <SinglePlate label={uiText("Single plate")} facts={plateFacts} />
                    )}
                    {sliced && (
                      <div className="space-y-2">
                        {platesQuery.isError ? (
                          <ReadFailure
                            title={uiText("Couldn’t load sliced plates")}
                            error={platesQuery.error}
                            onRetry={() => void platesQuery.refetch()}
                            retrying={platesQuery.isFetching}
                          />
                        ) : platesQuery.isPending ? (
                          <p role="status">{uiText("Loading sliced plates…")}</p>
                        ) : plates.length === 0 ? (
                          <p role="alert">
                            {uiText(
                              "This 3MF has no sliced G-code. Slice it in Bambu Studio or OrcaSlicer, then upload the sliced file.",
                            )}
                          </p>
                        ) : preparingModel && plates.length === 1 ? (
                          <SinglePlate
                            label={uiText("Plate {value1}", {
                              value1: String(plates[0]).padStart(2, "0"),
                            })}
                            facts={plateFacts}
                          />
                        ) : (
                          <ChoiceField
                            label={uiText("Sliced plate")}
                            value={plateIndex}
                            disabled={sending}
                            options={plates.map((index) => {
                              const number = uiText("Plate {value1}", {
                                value1: String(index).padStart(2, "0"),
                              });
                              const name = platesQuery.data?.identities?.find(
                                (plate) => plate.number === index,
                              )?.name;
                              const metadata = platesQuery.data?.plate_metadata?.find(
                                (plate) => plate.number === index,
                              )?.metadata;
                              const facts = [
                                metadata?.estimated_time_s == null
                                  ? null
                                  : formatPlateEstimate(
                                      "estimated_time_s",
                                      metadata.estimated_time_s,
                                    ),
                                metadata?.filament_weight_g == null
                                  ? null
                                  : formatPlateEstimate(
                                      "filament_weight_g",
                                      metadata.filament_weight_g,
                                    ),
                              ].filter(Boolean);
                              return {
                                value: index,
                                label: name ? `${number} · ${name}` : number,
                                description: [
                                  ...facts,
                                  ...(selectedFile === preselectFileId && index === preselectPlate
                                    ? [uiText("Selected in preview")]
                                    : []),
                                ].join(" · "),
                              };
                            })}
                            onChange={(plate) => setRevision({ ...revision, edited: true, plate })}
                          />
                        )}
                      </div>
                    )}
                    {recordedSlotPrinter && needsShown && (
                      <PrintFilaments
                        printer={recordedSlotPrinter}
                        fileId={selectedFile}
                        plate={plateFilaments}
                        fileWeightG={estimate?.filament_weight_g ?? null}
                        read={commands.checkFleetCompatibility}
                      />
                    )}
                    {spoolmanEnabled && spoolsQuery.isError && (
                      <ErrorState
                        title={uiText("Couldn't load Spoolman spools.")}
                        message={spoolmanErrorMessage(spoolsQuery.error)}
                        retryLabel={uiText("Retry")}
                        onRetry={() => void spoolsQuery.refetch()}
                        retrying={spoolsQuery.isFetching}
                      />
                    )}
                    {usesSpoolChoice && spoolChanged && spoolChoice && (
                      <div className="space-y-2">
                        <p role="status" className="text-sm text-muted-foreground">
                          {spoolAccessDenied
                            ? uiText("spoolman.selection.unavailable")
                            : uiText("spoolman.selection.changed", {
                                spool: spoolChoice.spool_name,
                                clear: uiText(
                                  canChooseSpools ? "No spool" : "spoolman.selection.clear",
                                ),
                              })}
                        </p>
                        {!canChooseSpools && (
                          <Button variant="outline" size="sm" onClick={() => selectSpool(null)}>
                            {uiText("spoolman.selection.clear")}
                          </Button>
                        )}
                      </div>
                    )}
                    {usesSpoolChoice && canChooseSpools && (
                      <SpoolPicker
                        label={uiText("Spool")}
                        value={selectedSpool?.id ?? null}
                        selectionChanged={spoolChanged}
                        onChange={selectSpool}
                        disabled={sending}
                        inventory={spools}
                      />
                    )}
                  </div>

                  {reservationInput && (
                    <ComposerReservationPreview
                      query={reservation}
                      printer={(id) => printers.find((printer) => printer.id === id)?.name}
                      group={deliveryMode === "queue" ? targetGroup || null : null}
                    />
                  )}
                  {deliveryMode === "send" &&
                    verifiedDirectStart &&
                    selectedSpool &&
                    selectedPrinters.length > 1 && (
                      <p className="text-xs text-muted-foreground">
                        {uiText("reservations.multiStart")}
                      </p>
                    )}
                  {spoolCoverageWarning && (
                    <div className="rounded-md border border-warning/30 bg-warning/10 p-3 text-sm text-warning">
                      {spoolCoverageWarning}
                    </div>
                  )}
                </div>
                <div className="min-w-0 space-y-5">
                  <h3 className="prepare-group-heading">
                    {uiText(deliveryMode === "queue" ? "Where to queue" : "Where to send")}
                  </h3>
                  {deliveryMode === "queue" && (
                    <div className="grid gap-4">
                      {preparingModel && user?.is_superuser && (
                        <ChoiceField<"manual" | "least_busy">
                          label={uiText("Destination")}
                          value={routingStrategy === "manual" ? "manual" : "least_busy"}
                          options={[
                            { value: "least_busy", label: uiText("Target group") },
                            { value: "manual", label: uiText("One printer") },
                          ]}
                          inline
                          disabled={sending}
                          onChange={(strategy) => {
                            setTargetGroup("");
                            setRoutingStrategy(strategy);
                          }}
                        />
                      )}
                      {!preparingModel && user?.is_superuser && (
                        <QueueRoutingField
                          value={routingStrategy}
                          onChange={setRoutingStrategy}
                          disabled={sending}
                        />
                      )}
                      <div className="grid gap-4 sm:grid-cols-2">
                        <div className="min-w-0 space-y-1">
                          <label
                            htmlFor={`${copiesErrorId}-input`}
                            className="block text-sm font-medium"
                          >
                            {uiText("Copies")}
                          </label>
                          <div className="flex items-center gap-1">
                            <Button
                              type="button"
                              variant="outline"
                              size="icon-sm"
                              aria-label={uiText("Fewer copies")}
                              disabled={sending || !(Number(copies) > 1)}
                              onClick={() =>
                                setCopies(String(Math.max(1, Math.floor(Number(copies)) - 1)))
                              }
                            >
                              <Minus className="size-4" aria-hidden />
                            </Button>
                            <Input
                              id={`${copiesErrorId}-input`}
                              type="number"
                              min={1}
                              step={1}
                              value={copies}
                              disabled={sending}
                              className="w-16 text-center"
                              aria-invalid={!validQuantity}
                              aria-describedby={!validQuantity ? copiesErrorId : undefined}
                              onChange={(event) => setCopies(event.target.value)}
                            />
                            <Button
                              type="button"
                              variant="outline"
                              size="icon-sm"
                              aria-label={uiText("More copies")}
                              disabled={sending || !validQuantity}
                              onClick={() => setCopies(String(Math.floor(Number(copies)) + 1))}
                            >
                              <Plus className="size-4" aria-hidden />
                            </Button>
                          </div>
                          {!validQuantity && (
                            <span id={copiesErrorId} className="block text-xs text-destructive">
                              {uiText("Enter a whole number of copies, at least 1.")}
                            </span>
                          )}
                        </div>
                        {preparingModel && routingStrategy !== "manual" && (
                          <OptionPicker
                            label={uiText("Target group")}
                            value={targetGroup || null}
                            options={groups.map((group) => ({ value: group, label: group }))}
                            onChange={setTargetGroup}
                            disabled={sending}
                          />
                        )}
                        {!preparingModel && (
                          <QueueTargetGroupField
                            groups={groups}
                            value={targetGroup}
                            onChange={(value) => {
                              setTargetGroup(value);
                              setQueuePrinterId(null);
                            }}
                            disabled={sending}
                          />
                        )}
                      </div>
                      {routingStrategy === "manual" && (
                        <OptionPicker
                          label={uiText(preparingModel ? "Printer" : "Destination")}
                          searchPlaceholder={uiText("Search printers")}
                          placeholder={uiText("Choose printer")}
                          value={queuePrinter?.id ?? null}
                          options={queuePrinters.map((printer) => ({
                            value: printer.id,
                            label: printer.name,
                            description: providerLabel(printer),
                          }))}
                          onChange={(id) => {
                            editDestination();
                            setQueuePrinterId(id);
                          }}
                          disabled={sending}
                        />
                      )}
                      {preparingModel && queuePrinter && (
                        <QueueHistoryAdvice
                          risk={advice?.risk ?? null}
                          printerId={queuePrinter.id}
                        />
                      )}
                      {feeds.fields}
                      <PrintSlots printer={recordedSlotPrinter} />
                      <QueuePriorityField
                        value={priority}
                        onChange={setPriority}
                        disabled={sending}
                      />
                      <QueueStartField
                        draft={startDraft}
                        schedule={start}
                        onChange={setStartDraft}
                        disabled={sending}
                      />
                      <QueueCompatibilityField
                        checked={queueAllowMismatch}
                        onChange={setQueueAllowMismatch}
                        disabled={sending}
                      />
                    </div>
                  )}

                  {deliveryMode === "send" && printers.length > 0 && (
                    <div className="space-y-3">
                      <OptionPicker
                        multiple
                        label={uiText("Destination")}
                        placeholder={uiText("Choose printers")}
                        searchPlaceholder={uiText("Search printers")}
                        value={directSelection}
                        onChange={(ids) => {
                          directRetryProofs.current.clear();
                          editDestination();
                          setSelectedPrinterIds(ids);
                        }}
                        disabled={sending}
                        options={printers.map((printer) => {
                          const allowed = availablePrinters.some(
                            (candidate) => candidate.id === printer.id,
                          );
                          const capability = !printer.access.can_print
                            ? uiText("No print access")
                            : !printer.capabilities.can_upload
                              ? uiText("Upload unsupported")
                              : !allowed
                                ? uiText("Format unsupported")
                                : printer.capabilities.can_start
                                  ? uiText("Upload + start")
                                  : uiText("Upload only");
                          const verdict = compatibility?.printers.find(
                            (row) => row.printer_id === printer.id,
                          )?.verdict;
                          return {
                            value: printer.id,
                            label: printer.name,
                            description: [
                              providerLabel(printer),
                              knownUiText(printer.status),
                              capability,
                              verdict ? knownUiText(verdict) : null,
                            ]
                              .filter(Boolean)
                              .join(" · "),
                            disabled:
                              !allowed ||
                              (retiredForStart && retiredDirectIds.includes(printer.id)),
                          };
                        })}
                      />
                      {selectedPrinters.length > 0 && (
                        <ul className="space-y-2">
                          {selectedPrinters.map((printer) => (
                            <li
                              key={printer.id}
                              className="flex min-w-0 items-center gap-3 rounded-md border border-border px-3 py-2"
                            >
                              <span
                                aria-hidden
                                className={`size-2 shrink-0 rounded-full ${printer.status === "ready" ? "bg-success" : "bg-muted-foreground"}`}
                              />
                              <span className="min-w-0 flex-1">
                                <span className="block wrap-anywhere text-sm font-medium">
                                  {printer.name}
                                </span>
                                <span className="block text-xs text-muted-foreground">
                                  {[providerLabel(printer), knownUiText(printer.status)]
                                    .filter(Boolean)
                                    .join(" · ")}
                                </span>
                              </span>
                              {preparingModel ? (
                                <Button
                                  size="icon-sm"
                                  variant="ghost"
                                  disabled={sending}
                                  aria-label={uiText("Remove {value1}", { value1: printer.name })}
                                  title={uiText("Remove")}
                                  onClick={() => {
                                    directRetryProofs.current.delete(printer.id);
                                    editDestination();
                                    setSelectedPrinterIds((ids) =>
                                      ids.filter((id) => id !== printer.id),
                                    );
                                  }}
                                >
                                  <X className="size-4" aria-hidden />
                                </Button>
                              ) : (
                                <Link
                                  href={`/printers/${printer.id}`}
                                  className="shrink-0 text-xs text-muted-foreground hover:underline"
                                >
                                  {uiText("Printer details")}
                                </Link>
                              )}
                            </li>
                          ))}
                        </ul>
                      )}
                      <p className="text-xs leading-relaxed text-muted-foreground">
                        {uiText(
                          "Based on the last recorded printer state. Unknown values don't block sending.",
                        )}
                      </p>
                    </div>
                  )}

                  {printersLoading && <p role="status">{uiText("Loading printers…")}</p>}
                  {selectedFileDetails &&
                    printersQuery.isSuccess &&
                    availablePrinters.length === 0 && (
                      <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-warning/30 bg-warning/10 p-3 text-sm text-warning">
                        {uiText(
                          deliveryMode === "queue" && routingStrategy !== "manual"
                            ? "This job can wait in the queue for an eligible printer."
                            : printers.length === 0
                              ? "No printers configured"
                              : "None of the configured printers can receive this file.",
                        )}
                        {printers.length === 0 &&
                          (deliveryMode === "send" || routingStrategy === "manual") && (
                            <Button asChild variant="outline" size="sm">
                              <Link
                                href="/printers"
                                target="_blank"
                                rel="noopener noreferrer"
                                title={uiText("Opens in a new tab")}
                              >
                                {uiText("Manage printers")}
                                <ExternalLink aria-hidden="true" className="size-3.5" />
                              </Link>
                            </Button>
                          )}
                      </div>
                    )}
                  {deliveryMode === "send" && (
                    <StartAfterUploadField
                      printers={selectedPrinters}
                      occupiedReason={occupied?.reason ?? null}
                      checked={startPrint}
                      disabled={sending}
                      onChange={(checked) => {
                        directRetryProofs.current.clear();
                        setStartPrint(checked);
                      }}
                    />
                  )}

                  {deliveryMode === "send" && feeds.fields}
                  {deliveryMode === "send" && <PrintSlots printer={recordedSlotPrinter} />}
                  {selectedUploads.length > 0 && (
                    <div className="border-t border-border pt-3 text-xs text-muted-foreground">
                      {uiText("Already uploaded to {value1}.", {
                        value1: new Intl.ListFormat(locale).format(
                          selectedUploads.map((upload) =>
                            uiText("modelDetail.uploadedFile", {
                              printer: upload.printer_name,
                              filename: upload.remote_filename,
                            }),
                          ),
                        ),
                      })}
                    </div>
                  )}
                </div>
              </div>
              {queuing && !preparingModel && (
                <QueueDispatchDetails
                  model={selectedFileDetails ? fileContext : undefined}
                  revision={selectedFileDetails ? revisionLabel(selectedFileDetails) : undefined}
                  destination={queueDestination}
                  destinationStatus={
                    routingStrategy === "manual" && queuePrinter
                      ? queuePrinter.drain_mode
                        ? uiText("Draining")
                        : knownUiText(queuePrinter.status)
                      : undefined
                  }
                  priority={priority}
                  start={startsAt}
                  policy={queueAllowMismatch ? "allow_mismatch" : "safe"}
                  plate={sliced ? plateIndex : null}
                  copies={validQuantity ? quantity : undefined}
                >
                  <div>
                    {selectedFileDetails && (
                      <dl aria-label={uiText("Queue details")}>
                        <dt>{uiText("Revision test status")}</dt>
                        <dd>{revisionStatusLabel(selectedFileDetails.revision_status)}</dd>
                        {(!sliced || plateIndex !== null) && (
                          <>
                            <dt>{uiText("Estimated time per copy")}</dt>
                            <dd className="tabular-nums">
                              {advice?.estimate ? (
                                <QueueCorrectedEstimate estimate={advice.estimate} />
                              ) : (
                                formatPlateEstimate("estimated_time_s", estimate?.estimated_time_s)
                              )}
                            </dd>
                            <dt>{uiText("Filament per copy")}</dt>
                            <dd className="tabular-nums">
                              {formatPlateEstimate(
                                "filament_weight_g",
                                estimate?.filament_weight_g,
                              )}
                            </dd>
                          </>
                        )}
                      </dl>
                    )}
                  </div>
                  {queuePrinter && (
                    <QueueHistoryAdvice risk={advice?.risk ?? null} printerId={queuePrinter.id} />
                  )}
                </QueueDispatchDetails>
              )}
            </div>
            {displayError && (
              <div
                role="alert"
                className="rounded-md border border-destructive/30 bg-destructive/10 p-3 text-sm text-destructive"
              >
                {displayError}
              </div>
            )}
          </div>
        </Modal>
      </>
    </Localized>
  );
}

/** The one plate a file has, shown as the same card a plate choice would use. */
function SinglePlate({ label, facts }: { label: string; facts: string }) {
  return (
    <fieldset className="detail-choice-field">
      <legend>{uiText("Sliced plate")}</legend>
      <div className="flex min-w-0 items-center justify-between gap-3 rounded-md border border-border px-3 py-2.5 text-sm">
        <span className="min-w-0 font-medium wrap-anywhere">{label}</span>
        {facts && <span className="shrink-0 text-xs text-muted-foreground">{facts}</span>}
      </div>
    </fieldset>
  );
}
