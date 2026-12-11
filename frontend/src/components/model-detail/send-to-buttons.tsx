"use client";

import { useProjectFeeds } from "@/components/project-feed-picker";
import { useQueueAdvice } from "@/lib/queries/insights";
import { ReadFailure } from "@/components/read-failure";
import { ErrorState } from "@/components/ui/error-state";
import { parseApiError, userMessage } from "@/lib/errors";
import { spoolmanErrorMessage } from "@/lib/spoolman-failures";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { gcodePlatesOptions } from "@/lib/queries/file-plates";
import { getPreparePrint } from "@/lib/api/printers";
import type { PreparePrintRead } from "@/types/printers";
import { LoadedSpoolReview } from "./loaded-spool-review";
import { formatSpoolWeight, loadedSpoolWeightWarnings } from "./loaded-spool-weight";
import { refreshFleet } from "@/features/printers/queries";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";

import { knownUiText } from "@/lib/locale";
import { uiMessage } from "@/lib/locale";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Link } from "@/lib/link";
import { ExternalLink, Info, Loader2, Minus, Plus, Send, WifiOff, X } from "lucide-react";
import { Printer3D } from "@/components/ui/printer-3d";

import {
  checkFleetCompatibility,
  createFleetBatch,
  enqueueFleetJob,
  sendToPrinter,
} from "@/lib/api";
import { usePrinters, useSpoolmanStatus, useSpools } from "@/lib/queries";
import { formatGrams } from "@/lib/format";
import { displayModelName } from "@/lib/display-name";
import { createTask, updateTask } from "@/lib/task-center";
import { toast } from "@/lib/toast";
import { useRequireAuth } from "@/lib/use-require-auth";
import { useAuth } from "@/lib/auth-context";
import {
  CompatibilityRead,
  FileRead,
  JobPriority,
  ModelPrinterFileRead,
  RoutingStrategy,
} from "@/types";
import { formatPlateEstimate } from "./format-plate-estimate";
import { revisionStatusLabel } from "./presentation";
import { ChoiceField } from "./choice-field";
import { QueueCorrectedEstimate, QueueHistoryAdvice } from "@/components/queue-advice";
import { revisionLabel } from "@/features/printers/saved-revision";
import {
  PrintConfirmationField,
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

function loadedSpoolPlan(setup: PreparePrintRead | undefined) {
  return (
    setup?.tools.flatMap(({ requirement, match }) => {
      const slot = match.slot;
      return match.state === "matched" && slot?.spool_id != null
        ? [
            {
              tool_index: requirement.tool_index,
              spool_id: slot.spool_id,
              spool_name: slot.spool_name,
              spool_filament_id: slot.spool_filament_id,
            },
          ]
        : [];
    }) ?? []
  );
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

const API_COMMANDS: SendToCommands = {
  checkFleetCompatibility,
  createFleetBatch,
  enqueueFleetJob,
  sendToPrinter,
};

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
  dialogTitle,
  onDelivered,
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
  /** Matches the entry action that opened the composer, e.g. "Prepare print". */
  dialogTitle?: string;
  onDelivered?: (fileId: number, message: string) => void;
}) {
  useUiLocale();
  const preparingModel = onDelivered !== undefined;
  const commandClient = useQueryClient();
  const auth = useRequireAuth();
  const { user } = useAuth();
  const [internalOpen, setInternalOpen] = useState(false);
  const showSend = open ?? internalOpen;
  const setShowSend = onOpenChange ?? setInternalOpen;
  const defaultFile = gcodeFiles.find((f) => f.is_recommended) ?? gcodeFiles[gcodeFiles.length - 1];
  const [selectedFile, setSelectedFile] = useState<number>(defaultFile?.id ?? 0);
  const selectedFileDetails = gcodeFiles.find((file) => file.id === selectedFile);
  const fileContext = modelName
    ? displayModelName(modelName)
    : selectedFileDetails?.original_filename;
  const selectedFileFormat = printArtifactFormat(selectedFileDetails?.original_filename ?? "");
  const sliced =
    selectedFileDetails?.original_filename.toLowerCase().endsWith(".gcode.3mf") === true;
  const platesQuery = useQuery(gcodePlatesOptions(showSend && sliced ? selectedFile : null));
  const [plateSelection, setPlateSelection] = useState<{ fileId: number; index: number } | null>(
    null,
  );
  useEffect(() => {
    if (showSend)
      setPlateSelection(
        preselectFileId != null && preselectPlate != null
          ? { fileId: preselectFileId, index: preselectPlate }
          : null,
      );
  }, [showSend, preselectFileId, preselectPlate]);
  const plates = platesQuery.data?.plates ?? [];
  const plateIndex = sliced
    ? plateSelection?.fileId === selectedFile && plates.includes(plateSelection.index)
      ? plateSelection.index
      : plates.length === 1
        ? plates[0]
        : null
    : null;
  const plateReady =
    !sliced || (!platesQuery.isPending && !platesQuery.isError && plateIndex !== null);

  useEffect(() => {
    if (showSend && preselectFileId) {
      setSelectedFile(preselectFileId);
      return;
    }
    // The selected revision may have been deleted while the panel was open
    // (or closed and reopened after a revision was trashed elsewhere) — fall
    // back to the current default instead of sending a stale/removed file id.
    if (!gcodeFiles.some((f) => f.id === selectedFile)) {
      setSelectedFile(defaultFile?.id ?? 0);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showSend, preselectFileId, gcodeFiles]);
  const [startPrint, setStartPrint] = useState(false);
  const [deliveryMode, setDeliveryMode] = useState<"send" | "queue">(initialDeliveryMode);
  useEffect(() => {
    if (showSend) setDeliveryMode(initialDeliveryMode);
  }, [showSend, initialDeliveryMode]);
  const [routingStrategy, setRoutingStrategy] = useState<RoutingStrategy>(
    preparingModel ? "manual" : "least_busy",
  );
  const [copies, setCopies] = useState("1");
  const quantity = Number(copies);
  const validQuantity = Number.isSafeInteger(quantity) && quantity > 0;
  const copiesErrorId = useId();
  const estimate = sliced
    ? platesQuery.data?.plate_metadata?.find((plate) => plate.number === plateIndex)?.metadata
    : selectedFileDetails?.metadata;
  const [priority, setPriority] = useState<JobPriority>("normal");
  const [queueAllowMismatch, setQueueAllowMismatch] = useState(false);
  const [targetGroup, setTargetGroup] = useState("");
  const [queuePrinterId, setQueuePrinterId] = useState<number | null>(null);
  const deliveryModeName = useId();
  const [compatibility, setCompatibility] = useState<CompatibilityRead | null>(null);
  const [confirmMismatch, setConfirmMismatch] = useState(false);
  const [confirmWeight, setConfirmWeight] = useState<{
    scope: string;
    allowMismatch: boolean;
    warnings: ReturnType<typeof loadedSpoolWeightWarnings>;
  } | null>(null);
  useEffect(() => {
    if (user && !user.is_superuser) setRoutingStrategy("manual");
  }, [user]);
  // Spoolman inventory — only surfaced when the integration is enabled.
  const canReadSpools = user?.is_superuser === true;
  const spoolmanStatus = useSpoolmanStatus({ enabled: canReadSpools });
  const spoolmanEnabled = canReadSpools && spoolmanStatus.data?.enabled === true;
  const spoolsQuery = useSpools({ enabled: spoolmanEnabled && showSend, staleTime: 0 });
  const spools = spoolsQuery.data ?? [];
  const [selectedSpoolId, setSelectedSpoolId] = useState<number | "">("");
  const printersQuery = usePrinters({ refetchOnWindowFocus: showSend ? "always" : true });
  // Stable ref so the default-select effect / memos below don't rerun each render.
  const printers = useMemo(() => printersQuery.data ?? [], [printersQuery.data]);
  const printersLoading = printersQuery.isLoading;
  const [selectedPrinterIds, setSelectedPrinterIds] = useState<number[]>([]);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Send failures live in local `error`; surface a printers load failure too.
  const displayError = error ?? (printersQuery.error ? userMessage(printersQuery.error) : null);

  // Default-select a capable printer once printers load (not gated on the panel
  // being open) so the collapsed "x/y online" indicator reflects a selection.
  useEffect(() => {
    setSelectedPrinterIds((current) => {
      const capableIds = printers
        .filter(
          (printer) =>
            printer.access.can_print &&
            printer.capabilities.can_upload &&
            printer.capabilities.accepted_print_formats.includes(selectedFileFormat),
        )
        .map((printer) => printer.id);
      if (capableIds.length === 0) return [];
      const kept = current.filter((id) => capableIds.includes(id));
      return kept.length > 0
        ? kept
        : preparingModel || (showSend && preselectPrinterId !== undefined)
          ? []
          : [capableIds[0]];
    });
  }, [printers, selectedFileFormat, showSend, preselectPrinterId, preparingModel]);

  const selectedPrinters = useMemo(
    () => printers.filter((printer) => selectedPrinterIds.includes(printer.id)),
    [printers, selectedPrinterIds],
  );
  const availablePrinters = useMemo(
    () =>
      printers.filter(
        (printer) =>
          printer.access.can_print &&
          printer.capabilities.can_upload &&
          printer.capabilities.accepted_print_formats.includes(selectedFileFormat),
      ),
    [printers, selectedFileFormat],
  );
  // Capture an inspector’s explicit target once per opening. Later user choices
  // remain theirs; a denied/format-incompatible requested target stays unselected.
  const appliedPrinterIntent = useRef<number | null>(null);
  useEffect(() => {
    if (!showSend) {
      appliedPrinterIntent.current = null;
      setQueueAllowMismatch(false);
      return;
    }
    if (
      preselectPrinterId === undefined ||
      printersLoading ||
      appliedPrinterIntent.current === preselectPrinterId
    )
      return;
    appliedPrinterIntent.current = preselectPrinterId;
    setSelectedPrinterIds(
      availablePrinters.some((printer) => printer.id === preselectPrinterId)
        ? [preselectPrinterId]
        : [],
    );
  }, [showSend, preselectPrinterId, printersLoading, availablePrinters]);
  const selectedPrintersCanStart = selectedPrinters.every(
    (printer) => printer.capabilities.can_start,
  );
  const onlineCount = selectedPrinters.filter(
    (printer) => printer.status !== "offline" && printer.status !== "unknown",
  ).length;
  const selectedUploads = printerFiles.filter(
    (row) =>
      row.file_id === selectedFile &&
      selectedPrinterIds.includes(row.printer_id) &&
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
  const reviewPrinterId =
    deliveryMode === "send" && selectedPrinters.length === 1
      ? selectedPrinters[0]?.id
      : deliveryMode === "queue" && routingStrategy === "manual"
        ? queuePrinter?.id
        : undefined;
  const setup = useQuery({
    queryKey: ["prepare-print", reviewPrinterId, selectedFile, plateIndex],
    queryFn: ({ signal }) =>
      getPreparePrint(reviewPrinterId!, selectedFile, plateIndex, { signal }),
    enabled: preparingModel && showSend && Boolean(reviewPrinterId && selectedFile) && plateReady,
    staleTime: 0,
    refetchOnMount: "always",
    retry: false,
  });
  const setupScope = `${reviewPrinterId}:${selectedFile}:${plateIndex}`;
  const [manualSpoolScope, setManualSpoolScope] = useState<string>();
  const missingGroup =
    preparingModel && routingStrategy !== "manual" && !groups.includes(targetGroup);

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
  const feeds = useProjectFeeds(
    `${selectedFile}/${plateIndex}`,
    feedTargets,
    plateIndex == null ? [] : (platesQuery.data?.filaments_by_plate?.[plateIndex] ?? []),
  );

  const hasSelectedFeeds =
    reviewPrinterId !== undefined && Boolean(feeds.assignments[reviewPrinterId]?.length);
  const proposedPlan = hasSelectedFeeds ? [] : loadedSpoolPlan(setup.data);
  const useLoadedPlan =
    spoolmanEnabled &&
    (deliveryMode === "send" || quantity === 1) &&
    manualSpoolScope !== setupScope &&
    setup.isSuccess &&
    proposedPlan.length > 0 &&
    proposedPlan.length === setup.data?.tools.length;
  const loadedPlan = useLoadedPlan ? proposedPlan : undefined;
  const checkingSpools = Boolean(
    preparingModel && reviewPrinterId && selectedFile && plateReady && setup.isFetching,
  );

  function reportDelivery(message: string) {
    if (onDelivered) onDelivered(selectedFile, message);
    else toast.success(message);
  }

  async function send(allowMismatch = false, acceptedWarnings?: string) {
    if (sending || checkingSpools || feeds.invalid || feeds.loading) return;
    const session = getSessionVersion();
    if (!selectedFile || !plateReady || (deliveryMode === "queue" && !validQuantity)) return;
    const targetPrinterIds =
      deliveryMode === "send"
        ? selectedPrinters.map((printer) => printer.id)
        : routingStrategy === "manual" && queuePrinter
          ? [queuePrinter.id]
          : [];
    if (!allowMismatch && targetPrinterIds.length > 0) {
      try {
        const report =
          plateIndex == null
            ? await commands.checkFleetCompatibility(selectedFile, targetPrinterIds)
            : await commands.checkFleetCompatibility(selectedFile, targetPrinterIds, plateIndex);
        requireSessionVersion(session);
        setCompatibility(report);
        if (
          report.printers.some((row) => row.verdict === "mismatch") &&
          (deliveryMode === "queue" || startPrint)
        ) {
          setConfirmMismatch(true);
          return;
        }
      } catch (e: any) {
        if (session !== getSessionVersion()) return;
        setError(userMessage(e));
        return;
      }
    }
    const checkLoadedWeight = deliveryMode === "send" && proposedPlan.length > 0;
    if (loadedPlan || checkLoadedWeight) {
      setSending(true);
      try {
        const current = await setup.refetch();
        requireSessionVersion(session);
        if (
          current.isError ||
          JSON.stringify(loadedSpoolPlan(current.data)) !== JSON.stringify(proposedPlan)
        ) {
          setError(uiText("Loaded spools changed. Review the plate before sending."));
          return;
        }
        if (checkLoadedWeight) {
          const warnings = loadedSpoolWeightWarnings(current.data);
          if (warnings.length > 0 && JSON.stringify(warnings) !== acceptedWarnings) {
            setConfirmWeight({ scope: setupScope, allowMismatch, warnings });
            return;
          }
        }
      } catch (e: unknown) {
        if (session === getSessionVersion()) setError(userMessage(e));
        return;
      } finally {
        if (session === getSessionVersion()) setSending(false);
      }
    }
    if (deliveryMode === "queue") {
      if (missingGroup || (routingStrategy === "manual" && !queuePrinter)) return;
      const spool =
        selectedSpoolId !== ""
          ? spools.find((candidate) => candidate.id === selectedSpoolId)
          : undefined;
      setSending(true);
      setError(null);
      try {
        const payload = {
          file_id: selectedFile,
          plate_index: sliced ? plateIndex : undefined,
          strategy: routingStrategy,
          printer_id: routingStrategy === "manual" ? queuePrinter?.id : undefined,
          spool_id: loadedPlan || selectedSpoolId === "" ? null : selectedSpoolId,
          spool_plan: loadedPlan,
          spool_name: spool
            ? spool.filament_name ||
              spool.name ||
              uiText("Spool {value1}", { value1: String(spool.id) })
            : null,
          spool_filament_id: spool?.filament_id ?? null,
          feed_assignment:
            queuePrinter && feeds.assignments[queuePrinter.id]?.length
              ? feeds.assignments[queuePrinter.id]
              : undefined,
          priority,
          target_group: targetGroup.trim() || null,
          compatibility_policy: allowMismatch ? ("allow_mismatch" as const) : ("safe" as const),
        };
        if (quantity > 1) {
          const batch = { ...payload, quantity };
          // An auto-routed batch spreads copies over printers the user never
          // picked, so a spool chosen for one of them cannot travel with it.
          if (routingStrategy !== "manual") {
            batch.spool_id = null;
            batch.spool_name = null;
            batch.spool_filament_id = null;
          }
          await commands.createFleetBatch(batch);
        } else await commands.enqueueFleetJob(payload);
        requireSessionVersion(session);
        refreshFleet(commandClient, session);
        setShowSend(false);
        reportDelivery(
          quantity > 1
            ? uiText("Created {value1}-copy batch", { value1: String(quantity) })
            : uiText("Added to fleet queue"),
        );
      } catch (e: any) {
        if (session !== getSessionVersion()) return;
        setError(userMessage(e));
      } finally {
        if (session === getSessionVersion()) setSending(false);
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
    const file = gcodeFiles.find((candidate) => candidate.id === selectedFile);
    const taskId = createTask({
      title: uiMessage("Send {value1}", { value1: String(file?.original_filename ?? "G-code") }),
      detail: uiMessage("printers.sending", {
        value1: String(selectedPrinters.length),
        count: Number(selectedPrinters.length),
      }),
      status: "running",
      progress: 5,
    });
    setSending(true);
    setError(null);
    try {
      let completed = 0;
      const results = await Promise.allSettled(
        selectedPrinters.map(async (printer) => {
          const spool =
            selectedSpoolId !== "" ? spools.find((s) => s.id === selectedSpoolId) : undefined;
          const job = await commands.sendToPrinter(printer.id, {
            file_id: selectedFile,
            plate_index: sliced ? plateIndex : undefined,
            start_print: startPrint,
            feed_assignment: feeds.assignments[printer.id]?.length
              ? feeds.assignments[printer.id]
              : undefined,
            spool_id: loadedPlan || selectedSpoolId === "" ? null : selectedSpoolId,
            spool_plan: loadedPlan,
            spool_name: spool
              ? spool.filament_name ||
                spool.name ||
                uiText("Spool {value1}", { value1: String(spool.id) })
              : null,
            spool_filament_id: spool ? spool.filament_id : null,
            compatibility_policy: allowMismatch ? "allow_mismatch" : "safe",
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
        const reasons = failures
          .map(({ printer, result }) => `${printer.name}: ${userMessage(result.reason)}`)
          .join("; ");
        const outcome = uiMessage("{value1}/{value2} printers succeeded — {value3}", {
          value1: String(successes.length),
          value2: String(selectedPrinters.length),
          value3: String(reasons),
        });
        setError(uiText(outcome.key, outcome.values));
        updateTask(taskId, {
          detail: outcome,
          status: successes.length > 0 ? "completed" : "failed",
          progress: 100,
        });
        toast.warning(uiText("Some sends failed"), reasons);
      } else {
        updateTask(taskId, {
          detail: startPrint
            ? uiMessage("Print started on selected printers")
            : uiMessage("Sent to selected printers"),
          status: "completed",
          progress: 100,
        });
        setShowSend(false);
        reportDelivery(
          startPrint
            ? uiText("printers.started", {
                value1: String(successes.length),
                count: Number(successes.length),
              })
            : uiText("printers.sent", {
                value1: String(successes.length),
                count: Number(successes.length),
              }),
        );
      }
    } catch (e: any) {
      if (session !== getSessionVersion()) return;
      setError(userMessage(e));
      updateTask(taskId, {
        // A failed task's detail is a code; the task list words it.
        detail: parseApiError(e).code,
        status: "failed",
        progress: 100,
      });
    } finally {
      if (session === getSessionVersion()) setSending(false);
    }
  }

  const selectedSpool =
    selectedSpoolId !== "" ? spools.find((spool) => spool.id === selectedSpoolId) : undefined;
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
  const requiredWeightG = selectedFileDetails?.metadata?.filament_weight_g ?? null;
  const ready = compact ? printers.filter((printer) => printer.status === "ready").length : 0;
  const busy = compact
    ? printers.filter((printer) => printer.status === "printing" || printer.status === "paused")
        .length
    : 0;
  const unavailable = printers.length - ready - busy;
  const spoolCoverageWarning = selectedSpool
    ? requiredWeightG == null
      ? uiText(
          "This revision's filament weight is unknown — can't verify it fits the selected spool.",
        )
      : selectedSpool.remaining_weight == null
        ? uiText(
            "The selected spool has no tracked remaining weight — can't verify it covers this print.",
          )
        : requiredWeightG > selectedSpool.remaining_weight
          ? uiText("This revision needs ~{value1}; the selected spool has ~{value2} left.", {
              value1: String(formatGrams(requiredWeightG)),
              value2: String(formatGrams(selectedSpool.remaining_weight)),
            })
          : null
    : null;

  const queuing = deliveryMode === "queue";
  const blockedReasonId = useId();
  // Say what is missing beside the disabled primary action instead of leaving it silent.
  const blockedReason = checkingSpools
    ? uiText("Checking loaded spools…")
    : !selectedFile
      ? uiText("Choose revision")
      : feeds.loading
        ? uiText("Loading AMS feeds…")
        : feeds.invalid
          ? uiText("Assign a feed for each filament.")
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
                    : null
              : selectedPrinters.length === 0
                ? uiText("modelDetail.choosePrinter")
                : preparingModel && onlineCount !== selectedPrinters.length
                  ? uiText("Choose online printers to send now.")
                  : null;
  const queueDestination =
    routingStrategy === "manual"
      ? (queuePrinter?.name ?? uiText("Choose printer"))
      : preparingModel && targetGroup
        ? targetGroup
        : routingStrategy === "default"
          ? uiText("Default printer")
          : uiText("Least busy");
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
        }`
      : null;

  const weightWarning = showSend && confirmWeight?.scope === setupScope ? confirmWeight : null;

  return (
    <Localized>
      <>
        <ConfirmModal
          open={confirmMismatch}
          onClose={() => setConfirmMismatch(false)}
          onConfirm={() => {
            setConfirmMismatch(false);
            void send(true);
          }}
          title={uiText("Print with a known material mismatch?")}
          description={uiText(
            "The selected G-code material or nozzle does not match the printer’s known loaded state. Continuing records an audited override. Color differences alone do not block printing.",
          )}
          confirmLabel={uiText("Print anyway")}
        />
        <ConfirmModal
          open={weightWarning !== null}
          onClose={() => setConfirmWeight(null)}
          onConfirm={() => {
            if (!weightWarning) return;
            setConfirmWeight(null);
            void send(weightWarning.allowMismatch, JSON.stringify(weightWarning.warnings));
          }}
          title={
            weightWarning?.warnings.some(({ missing }) => missing !== null)
              ? uiText("Not enough filament")
              : uiText("Could not verify filament weight")
          }
          description={uiText("Check the loaded spools before sending this plate.")}
          confirmLabel={uiText("Send anyway")}
        >
          <ul className="space-y-2 text-sm">
            {weightWarning?.warnings.map(({ id, label, usage, remaining, missing }) => (
              <li key={id}>
                <div className="font-medium">{[selectedPrinters[0]?.name, label].join(" · ")}</div>
                <div className="text-muted-foreground">
                  {missing === null || usage === null || remaining === null
                    ? uiText("Estimated usage or remaining weight is unknown.")
                    : uiText("Need {value1} · Remaining {value2} · Short by {value3}", {
                        value1: formatSpoolWeight(usage),
                        value2: formatSpoolWeight(remaining),
                        value3: formatSpoolWeight(missing),
                      })}
                </div>
              </li>
            ))}
          </ul>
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
                        value={selectedFile}
                        onChange={(fileId) => {
                          setSelectedFile(fileId);
                          setPlateSelection(null);
                        }}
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
                    {preparingModel && !sliced && (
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
                            onChange={(index) => setPlateSelection({ fileId: selectedFile, index })}
                          />
                        )}
                      </div>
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
                    {setup.isSuccess && (
                      <LoadedSpoolReview
                        setup={setup.data}
                        stock={
                          spoolmanEnabled
                            ? !setup.isFetching && spoolsQuery.isSuccess && !spoolsQuery.isFetching
                              ? spools
                              : null
                            : undefined
                        }
                      />
                    )}
                    {reviewPrinterId && setup.isError && (
                      <p className="text-sm text-muted-foreground">
                        {uiText("Slot state unavailable")}
                      </p>
                    )}
                    {useLoadedPlan && (
                      <Button
                        type="button"
                        size="xs"
                        variant="outline"
                        onClick={() => {
                          setSelectedSpoolId("");
                          setManualSpoolScope(setupScope);
                        }}
                      >
                        {uiText("Choose a spool manually")}
                      </Button>
                    )}
                    {!useLoadedPlan && spoolmanEnabled && spools.length > 0 && (
                      <ChoiceField<number | "">
                        label={uiText("Spool")}
                        inline
                        value={selectedSpoolId}
                        onChange={setSelectedSpoolId}
                        options={[
                          { value: "", label: uiText("No spool") },
                          ...spools.map((spool) => ({
                            value: spool.id,
                            label:
                              spool.filament_name ||
                              spool.name ||
                              uiText("Spool {value1}", { value1: String(spool.id) }),
                            description: [
                              spool.vendor_name,
                              spool.location,
                              spool.remaining_weight != null
                                ? uiText(" ({value1} left)", {
                                    value1: formatGrams(spool.remaining_weight),
                                  })
                                : null,
                            ]
                              .filter(Boolean)
                              .join(" · "),
                          })),
                        ]}
                      />
                    )}
                  </div>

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
                          onChange={setQueuePrinterId}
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
                      <QueuePriorityField
                        value={priority}
                        onChange={setPriority}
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
                        value={selectedPrinterIds}
                        onChange={setSelectedPrinterIds}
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
                            disabled: !allowed,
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
                                  onClick={() =>
                                    setSelectedPrinterIds((ids) =>
                                      ids.filter((id) => id !== printer.id),
                                    )
                                  }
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
                          "Loaded material and nozzle come from recorded printer state. This is not a G-code safety check, and unknown state does not block sending.",
                        )}
                      </p>
                    </div>
                  )}

                  {printersLoading && <p role="status">{uiText("Loading printers…")}</p>}
                  {printersQuery.isSuccess && availablePrinters.length === 0 && (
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
                    <PrintConfirmationField
                      label={uiText("Start after upload")}
                      ariaLabel={uiText("Start print immediately")}
                      checked={startPrint}
                      onChange={setStartPrint}
                      disabled={!selectedPrinters.length || !selectedPrintersCanStart || sending}
                    >
                      <span className="block text-xs leading-relaxed text-muted-foreground">
                        {uiText(
                          "Off by default. When enabled, selected printers begin printing after upload.",
                        )}
                      </span>
                      {!selectedPrintersCanStart && selectedPrinters.length > 0 && (
                        <span className="block text-xs text-warning">
                          {uiText("Remove upload-only printers to enable this option.")}
                        </span>
                      )}
                    </PrintConfirmationField>
                  )}

                  {deliveryMode === "send" && feeds.fields}
                  {selectedUploads.length > 0 && (
                    <div className="border-t border-border pt-3 text-xs text-muted-foreground">
                      {uiText("Already uploaded to {value1}.", {
                        value1: String(
                          selectedUploads
                            .map((upload) => `${upload.printer_name} as ${upload.remote_filename}`)
                            .join(", ") ?? "",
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
