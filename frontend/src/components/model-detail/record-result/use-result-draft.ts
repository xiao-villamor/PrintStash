import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { readWeight, refreshInventory, useInventory } from "@/features/inventory";
import type { Spool } from "@/types/inventory";
import { suggestedCause, suggestedVerdict, useReviewPrint } from "@/features/printers/outcomes";
import { currentSpool, type SpoolChoice } from "@/features/printers/spool-plan";
import { createManualPrintJob } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import { uiText } from "@/lib/locale";
import { currentPickerStock, usePrinters, useSpoolmanStatus, useSpools } from "@/lib/queries";
import { toast } from "@/lib/toast";
import type { FailureCategory, ModelPrintJobRead } from "@/types";

import { defaultRunChoice, recordedRuns, type RunChoice } from "./run-choice";

export type RecordOutcome = "completed" | "failed" | "cancelled";

interface UnlistedPrint {
  printerId: number | null;
  otherPrinter: boolean;
  otherPrinterName: string;
  startedAt: string;
  finishedAt: string;
  spool: SpoolChoice | null;
  local: Spool | null;
  used: string;
  error: string;
  category: FailureCategory;
}

const BLANK_PRINT: UnlistedPrint = {
  printerId: null,
  otherPrinter: false,
  otherPrinterName: "",
  startedAt: "",
  finishedAt: "",
  spool: null,
  local: null,
  used: "",
  error: "",
  category: "unknown",
};

const VERDICT_OUTCOME = { good: "completed", bad: "failed" } as const;

function suggestedOutcome(
  run: ModelPrintJobRead | undefined,
  asked: RecordOutcome | null,
): RecordOutcome | null {
  const verdict = run ? suggestedVerdict(run) : null;
  return verdict ? VERDICT_OUTCOME[verdict] : asked;
}

function useUnlistedPrint() {
  const [print, setPrint] = useState(BLANK_PRINT);
  const printers = usePrinters().data ?? [];
  const administrator = useAuth().user?.is_superuser === true;
  const spoolman = useSpoolmanStatus({ enabled: administrator });
  const spoolmanEnabled = administrator && spoolman.data?.enabled === true;
  const spoolsQuery = useSpools({ enabled: spoolmanEnabled });
  const spools = spoolsQuery.data ?? [];
  const localEnabled = administrator && spoolman.data?.enabled === false;
  const inventory = useInventory(localEnabled);
  const rolls =
    localEnabled && inventory.isSuccess && inventory.data.source === "local"
      ? inventory.data.spools.filter((roll) => !roll.archived)
      : [];
  const selected = print.local;
  const weight = readWeight(print.used);
  const grams = "grams" in weight ? weight.grams : null;
  const localChanged =
    selected !== null &&
    !rolls.some(
      (roll) => roll.label_ref === selected.label_ref && roll.revision === selected.revision,
    );
  const onlyPrinterId = printers.length === 1 ? printers[0].id : null;
  return {
    print,
    rolls,
    grams,
    localChanged,
    update: (change: Partial<UnlistedPrint>) => setPrint((current) => ({ ...current, ...change })),
    printers,
    printerId: print.otherPrinter ? null : (print.printerId ?? onlyPrinterId),
    spoolmanEnabled,
    spoolsQuery,
    spools,
    needsSpoolReview: print.spool !== null && !currentSpool(print.spool, spools),
  };
}

export type UnlistedPrintDraft = ReturnType<typeof useUnlistedPrint>;

function unlistedBlockedReason({
  print,
  printerId,
  needsSpoolReview,
  localChanged,
  grams,
}: UnlistedPrintDraft) {
  if (print.otherPrinter ? print.otherPrinterName.trim() === "" : printerId === null)
    return uiText("Choose the printer that ran it.");
  if (localChanged) return uiText("materials.error.changed");
  if (print.local && (grams === null || grams <= 0 || grams > print.local.remaining_g))
    return uiText("materials.usageRange");
  return needsSpoolReview ? uiText("spoolman.selection.footer") : null;
}

function manualRecord(
  { print, printerId, grams }: UnlistedPrintDraft,
  fileId: number,
  outcome: RecordOutcome,
) {
  return {
    printer_id: printerId,
    printer_name: print.otherPrinter ? print.otherPrinterName.trim() : null,
    file_id: fileId,
    state: outcome,
    ...(print.local &&
      grams !== null && {
        local_usage: {
          spool_id: print.local.id,
          revision: print.local.revision,
          label_ref: print.local.label_ref,
          grams,
        },
      }),
    spool_id: print.spool?.spool_id ?? null,
    spool_name: print.spool?.spool_name ?? null,
    spool_filament_id: print.spool?.spool_filament_id ?? null,
    started_at: print.startedAt || null,
    finished_at: print.finishedAt || null,
    error: outcome === "completed" ? null : print.error.trim() || null,
    ...(outcome === "failed" && { failure_category: print.category }),
  };
}

/** The result being recorded: which print it is about, and how that print came out. */
export function useResultDraft({
  jobs,
  modelId,
  initialFileId,
  asked,
  onJobCreated,
  onViewActivity,
  onSaved,
}: {
  jobs: ModelPrintJobRead[];
  modelId: number;
  initialFileId: number | null;
  asked: RecordOutcome | null;
  onJobCreated: (job: ModelPrintJobRead) => void;
  onViewActivity?: () => void;
  onSaved: () => void;
}) {
  const client = useQueryClient();
  const reviewPrint = useReviewPrint(modelId);
  const unlisted = useUnlistedPrint();
  const [fileId, setFileId] = useState(initialFileId);
  const [choice, setChoice] = useState<RunChoice | null>(() =>
    defaultRunChoice(recordedRuns(jobs, initialFileId)),
  );
  const [chosenOutcome, setOutcome] = useState<RecordOutcome | null>(null);
  const [chosenCause, setCause] = useState<FailureCategory | null | undefined>(undefined);
  const [submitting, setSubmitting] = useState(false);

  const runs = recordedRuns(jobs, fileId);
  const run = runs.find((candidate) => candidate.id === choice);
  const chosenRun = choice === "unlisted" ? choice : (run?.id ?? null);
  const outcome = chosenOutcome ?? suggestedOutcome(run, asked);
  const cause = chosenCause === undefined ? (run ? suggestedCause(run) : null) : chosenCause;

  function chooseRun(next: RunChoice | null) {
    setChoice(next);
    setOutcome(null);
    setCause(undefined);
  }

  function chooseRevision(next: number) {
    setFileId(next);
    chooseRun(defaultRunChoice(recordedRuns(jobs, next)));
  }

  function firstBlockedReason(): string | null {
    if (chosenRun === null) return uiText("Choose the print.");
    if (outcome === null) return uiText("Choose the observed outcome.");
    if (run) return null;
    return fileId === null ? uiText("Choose revision") : unlistedBlockedReason(unlisted);
  }
  const blockedReason = firstBlockedReason();

  async function judge(jobId: number, result: RecordOutcome) {
    await reviewPrint(
      jobId,
      result === "completed"
        ? { verdict: "good" }
        : { verdict: "bad", ...(cause !== null && { failure_category: cause }) },
    );
    onSaved();
    toast.success(uiText("Result saved"));
  }

  async function record(file: number, result: RecordOutcome) {
    try {
      onJobCreated(await createManualPrintJob(modelId, manualRecord(unlisted, file, result)));
    } finally {
      if (unlisted.print.local) void refreshInventory(client);
    }
    onSaved();
    const message = uiText("Print record added");
    if (onViewActivity)
      toast.successAction(message, `${uiText("View activity")} ›`, onViewActivity);
    else toast.success(message);
  }

  async function submit() {
    if (submitting || blockedReason !== null || outcome === null || fileId === null) return;
    const { spool } = unlisted.print;
    if (!run && spool && !currentSpool(spool, currentPickerStock(client) ?? [])) return;
    setSubmitting(true);
    try {
      await (run ? judge(run.id, outcome) : record(fileId, outcome));
    } catch (error) {
      toast.error(error);
    } finally {
      setSubmitting(false);
    }
  }

  return {
    fileId,
    chooseRevision,
    runs,
    run,
    chosenRun,
    chooseRun,
    outcome,
    setOutcome,
    cause,
    setCause,
    unlisted,
    blockedReason,
    submitting,
    submit,
  };
}

export type ResultDraft = ReturnType<typeof useResultDraft>;
