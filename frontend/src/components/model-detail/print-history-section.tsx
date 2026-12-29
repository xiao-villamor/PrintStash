"use client";

import { ReadFailure } from "@/components/read-failure";
import { ErrorState } from "@/components/ui/error-state";
import { spoolmanErrorMessage } from "@/lib/spoolman-failures";
import { getErrorMessage } from "@/lib/errors";
import { isMessageKey, knownUiText, uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { lazy, Suspense, useId, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, CircleAlert, XCircle } from "lucide-react";

import { createManualPrintJob, getModelPrintJobs, importPrintJobsFromPrinter } from "@/lib/api";
import { currentPickerStock, usePrinters, useSpoolmanStatus, useSpools } from "@/lib/queries";
import { useAuth } from "@/lib/auth-context";
import { formatCost, timeAgo } from "@/lib/format";
import { chooseSpool, currentSpool, type SpoolChoice } from "@/features/printers/spool-plan";
import { SpoolPicker } from "@/components/spool-picker";
import { toast } from "@/lib/toast";
import { cn } from "@/lib/utils";
import type { FailureCategory, FileRead, ModelPrintJobRead } from "@/types";
import {
  OptionalFailureCategoryField,
  PrintFailureCategoryControl,
  PrintFailureCategoryField,
} from "@/components/print-failure-category";
import { PrintJobReproducibility } from "@/components/print-job-reproducibility";
import { AttemptHistoryAction } from "@/features/printers/attempts";
import {
  finishPhotoOf,
  PrintPhoto,
  PrintReviewControl,
  suggestedVerdict,
  useReviewPrint,
} from "@/features/printers/outcomes";
import { PrintJobCost } from "@/components/print-job-cost";
import { PrintJobSpools } from "@/components/print-job-spools";
import { printJobArtifactLabel } from "@/lib/print-job-reproducibility";

import { formatPlateEstimate } from "./format-plate-estimate";
import { PrintStateBadge, RecordedRunField } from "./recorded-runs";
import { defaultRunChoice, recordedRuns, type RunChoice } from "./run-choice";
import { Modal } from "@/components/ui/modal";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input, inputClasses } from "@/components/ui/input";
import { OptionPicker } from "@/components/ui/option-picker";
import { Localized } from "@/components/ui/localized";

const QueueAgain = lazy(() =>
  import("@/components/fleet-add-job").then((module) => ({
    default: module.FleetQueueAgainAction,
  })),
);

type PrintHistoryMode = "manual" | "auto";
type RecordOutcome = "completed" | "failed" | "cancelled";

const RECORD_OUTCOMES: readonly { value: RecordOutcome; label: string }[] = [
  {
    value: "completed",
    get label() {
      return uiText("Success");
    },
  },
  {
    value: "failed",
    get label() {
      return uiText("Failed");
    },
  },
  {
    value: "cancelled",
    get label() {
      return uiText("Cancelled");
    },
  },
];

function printJobErrorText(job: ModelPrintJobRead, error: string): string {
  if (job.source === "manual") return error;
  const key = `printHistory.error.${error}`;
  if (isMessageKey(key)) return uiText(key);
  // Printer history can carry a recorded diagnostic sentence or a stable code.
  return /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/.test(error) ? getErrorMessage(error) : error;
}

const VERDICT_OUTCOME = { good: "completed", bad: "failed" } as const;

function suggestedOutcome(
  run: ModelPrintJobRead | undefined,
  asked: RecordOutcome | null,
): RecordOutcome | null {
  const verdict = run ? suggestedVerdict(run) : null;
  return verdict ? VERDICT_OUTCOME[verdict] : asked;
}

function JobOutcome({ job }: { job: ModelPrintJobRead }) {
  return (
    <div className="flex flex-col items-start gap-2">
      <PrintStateBadge state={job.state} className="min-w-24" />
      <PrintPhoto
        photo={finishPhotoOf(job, job.printer_id, printJobArtifactLabel(job))}
        className="w-24"
      />
    </div>
  );
}

export function PrintHistorySection({
  jobs,
  modelName,
  modelId,
  gcodeFiles,
  onJobCreated,
  onCategorySaved,
  initialEntry,
  revisionFilter = null,
  onRevisionFilter,
  onAddRevision,
  onOpenRevision,
  onViewActivity,
  onDraftClosed,
  showHistory = true,
}: {
  jobs: ModelPrintJobRead[];
  modelName?: string;
  modelId: number;
  gcodeFiles: FileRead[];
  onJobCreated: (job: ModelPrintJobRead) => void;
  onCategorySaved: () => void;
  initialEntry?: { fileId: number; state: "completed" | "failed" } | null;
  revisionFilter?: number | null;
  onRevisionFilter?: (fileId: number | null) => void;
  onAddRevision?: () => void;
  onOpenRevision?: (fileId: number) => void;
  onViewActivity?: () => void;
  onDraftClosed?: () => void;
  showHistory?: boolean;
}) {
  useUiLocale();
  const formId = useId();
  const [showAdd, setShowAdd] = useState(!!initialEntry);
  const [mode, setMode] = useState<PrintHistoryMode>("manual");

  // Manual form state
  const printersQuery = usePrinters();
  const printers = printersQuery.data ?? [];
  const importPrinters = printers.filter((printer) => printer.capabilities.can_import_history);
  // `null` is "nothing selected"; the empty-string the <select> needs for that is
  // produced at the JSX boundary, so the ids stay numbers everywhere else.
  const [selectedPrinterId, setSelectedPrinterId] = useState<number | null>(null);
  const [runCause, setRunCause] = useState<FailureCategory | null | undefined>(undefined);
  // When the printer isn't a registered one, log against this free-text name.
  const [adhocPrinter, setAdhocPrinter] = useState(false);
  const [adhocPrinterName, setAdhocPrinterName] = useState("");
  const [selectedFileId, setSelectedFileId] = useState<number | null>(
    initialEntry?.fileId ?? revisionFilter ?? gcodeFiles[0]?.id ?? null,
  );
  const [runChoice, setRunChoice] = useState<RunChoice | null>(() =>
    defaultRunChoice(recordedRuns(jobs, selectedFileId)),
  );
  const selectedRevision = gcodeFiles.find((file) => file.id === selectedFileId);
  const estimatedFilament = selectedRevision?.metadata?.filament_weight_g;
  const [selectedSpool, setSelectedSpool] = useState<SpoolChoice | null>(null);
  const [chosenOutcome, setChosenOutcome] = useState<RecordOutcome | null>(null);
  const [startedAt, setStartedAt] = useState("");
  const [finishedAt, setFinishedAt] = useState("");
  const [jobError, setJobError] = useState("");
  const [failureCategory, setFailureCategory] = useState<FailureCategory>("unknown");
  const [submitting, setSubmitting] = useState(false);

  const runs = recordedRuns(jobs, selectedFileId);
  const run = runs.find((candidate) => candidate.id === runChoice);
  const chosenRun = runChoice === "unlisted" ? runChoice : (run?.id ?? null);
  const reviewPrint = useReviewPrint(modelId);
  const jobState = chosenOutcome ?? suggestedOutcome(run, initialEntry?.state ?? null);
  const cause = runCause === undefined ? (run?.review?.failure_category ?? null) : runCause;
  const onlyPrinterId = printers.length === 1 ? printers[0].id : null;
  const manualPrinterId = adhocPrinter ? null : (selectedPrinterId ?? onlyPrinterId);

  // Spoolman inventory — only surfaced when the integration is enabled.
  const client = useQueryClient();
  const administrator = useAuth().user?.is_superuser === true;
  const spoolmanStatus = useSpoolmanStatus({ enabled: administrator });
  const spoolmanEnabled = administrator && spoolmanStatus.data?.enabled === true;
  const spoolsQuery = useSpools({ enabled: spoolmanEnabled });
  const spools = spoolsQuery.data ?? [];
  const needsSpoolReview = selectedSpool !== null && !currentSpool(selectedSpool, spools);

  // Auto mode state
  const [importing, setImporting] = useState(false);
  const [importResults, setImportResults] = useState<
    { filename: string; startTime: number | null; imported: boolean }[]
  >([]);
  const [importDone, setImportDone] = useState(false);

  function chooseRun(choice: RunChoice | null) {
    setRunChoice(choice);
    setChosenOutcome(null);
    setRunCause(undefined);
  }

  function chooseRevision(fileId: number | null) {
    setSelectedFileId(fileId);
    chooseRun(defaultRunChoice(recordedRuns(jobs, fileId)));
  }

  function openAdd() {
    setShowAdd(true);
    setMode("manual");
    setSelectedPrinterId(null);
    setAdhocPrinter(false);
    setAdhocPrinterName("");
    chooseRevision(revisionFilter ?? gcodeFiles[0]?.id ?? null);
    setSelectedSpool(null);
    setStartedAt("");
    setFinishedAt("");
    setJobError("");
    setFailureCategory("unknown");
    setImportResults([]);
    setImportDone(false);
    // Printers come from the shared usePrinters() cache — no fetch needed here.
  }

  const manualPrinterReady = adhocPrinter
    ? adhocPrinterName.trim().length > 0
    : manualPrinterId !== null;

  // The first unmet requirement, in the order the dialog asks for them.
  const blockedReason =
    chosenRun === null
      ? uiText("Choose the print.")
      : jobState === null
        ? uiText("Choose the observed outcome.")
        : run
          ? null
          : !selectedFileId
            ? uiText("Choose revision")
            : !manualPrinterReady
              ? uiText("Choose the printer that ran it.")
              : needsSpoolReview
                ? uiText("spoolman.selection.footer")
                : null;

  function closeRecord() {
    setShowAdd(false);
    onDraftClosed?.();
  }

  async function submitResult() {
    if (submitting || blockedReason !== null || jobState === null) return;
    await (run ? submitReview(run.id, jobState) : submitManual(jobState));
  }

  async function submitReview(jobId: number, outcome: RecordOutcome) {
    setSubmitting(true);
    try {
      await reviewPrint(
        jobId,
        outcome === "completed"
          ? { verdict: "good" }
          : { verdict: "bad", ...(cause !== null && { failure_category: cause }) },
      );
      closeRecord();
      toast.success(uiText("Result saved"));
    } catch (error) {
      toast.error(error);
    } finally {
      setSubmitting(false);
    }
  }

  async function submitManual(outcome: RecordOutcome) {
    if (!selectedFileId) return;
    if (selectedSpool && !currentSpool(selectedSpool, currentPickerStock(client) ?? [])) return;
    setSubmitting(true);
    try {
      const job = await createManualPrintJob(modelId, {
        printer_id: manualPrinterId,
        printer_name: adhocPrinter ? adhocPrinterName.trim() : null,
        file_id: selectedFileId,
        state: outcome,
        spool_id: selectedSpool?.spool_id ?? null,
        spool_name: selectedSpool?.spool_name ?? null,
        spool_filament_id: selectedSpool?.spool_filament_id ?? null,
        started_at: startedAt || null,
        finished_at: finishedAt || null,
        error: outcome === "completed" ? null : jobError.trim() || null,
        ...(outcome === "failed" && { failure_category: failureCategory }),
      });
      onJobCreated(job);
      closeRecord();
      if (onViewActivity)
        toast.successAction(
          uiText("Print record added"),
          `${uiText("View activity")} ›`,
          onViewActivity,
        );
      else toast.success(uiText("Print record added"));
    } catch (e) {
      toast.error(e);
    } finally {
      setSubmitting(false);
    }
  }

  async function runAutoImport() {
    if (!selectedPrinterId) return;
    setImporting(true);
    setImportResults([]);
    setImportDone(false);
    try {
      const results = await importPrintJobsFromPrinter(modelId, selectedPrinterId);
      setImportResults(
        results.map((r) => ({
          filename: r.filename,
          startTime: r.start_time ?? null,
          imported: r.imported,
        })),
      );
      setImportDone(true);
      const imported = results.filter((r) => r.imported).length;
      if (imported > 0) {
        const refreshed = await getModelPrintJobs(modelId);
        refreshed.forEach((j) => onJobCreated(j));
        toast.success(
          uiText("jobs.imported", { value1: String(imported), count: Number(imported) }),
        );
      } else {
        toast.success(uiText("No new jobs to import"));
      }
    } catch (e) {
      toast.error(e);
    } finally {
      setImporting(false);
    }
  }

  const outcomeOptions = run
    ? RECORD_OUTCOMES.filter((outcome) => outcome.value !== "cancelled")
    : RECORD_OUTCOMES;

  const visibleJobs =
    revisionFilter === null ? jobs : jobs.filter((job) => job.file_id === revisionFilter);

  return (
    <Localized>
      <section>
        {showHistory && (
          <>
            <div className="flex min-h-8 flex-wrap items-center justify-between gap-3 px-0.5">
              <h2 className="text-sm font-medium text-muted-foreground">
                {uiText("Print history")} · {visibleJobs.length}
              </h2>
              {gcodeFiles.length > 0 ? (
                <div className="flex flex-wrap gap-1.5">
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => {
                      openAdd();
                      setMode("auto");
                    }}
                  >
                    {uiText("Import from printer")}
                  </Button>
                  <Button size="sm" variant="outline" onClick={openAdd}>
                    {uiText("modelDetail.recordResult")}
                  </Button>
                </div>
              ) : (
                onAddRevision && (
                  <Button size="sm" onClick={onAddRevision}>
                    {uiText("Add revision")}
                  </Button>
                )
              )}
            </div>

            {onRevisionFilter && (gcodeFiles.length > 1 || revisionFilter !== null) && (
              <label className="flex flex-wrap items-center gap-2 text-sm">
                {uiText("G-code Revision")}
                <select
                  className={inputClasses}
                  value={revisionFilter ?? ""}
                  onChange={(event) => {
                    onRevisionFilter(
                      gcodeFiles.find((file) => file.id === Number(event.target.value))?.id ?? null,
                    );
                  }}
                >
                  <option value="">{uiText("modelDetail.allRevisions")}</option>
                  {gcodeFiles.map((file) => (
                    <option key={file.id} value={file.id}>
                      {uiText("Rev {value1}", {
                        value1: String(file.gcode_revision_number ?? file.version),
                      })}
                      {file.revision_label && ` · ${file.revision_label}`}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </>
        )}
        {/* Add record panel */}
        <Modal
          open={showAdd}
          onClose={() => {
            if (!submitting && !importing) closeRecord();
          }}
          title={
            mode === "manual" ? uiText("modelDetail.recordResult") : uiText("Import from printer")
          }
          description={mode === "manual" ? modelName : undefined}
          dismissible={!submitting && !importing}
          className={mode === "manual" ? "max-w-170" : undefined}
          bodyClassName={mode === "manual" ? "p-0" : undefined}
          footer={
            <>
              {mode === "manual" && blockedReason && (
                <p
                  id={`${formId}-reason`}
                  className="me-auto flex items-center gap-2 text-sm text-muted-foreground"
                >
                  <CircleAlert className="size-4 shrink-0 text-warning" aria-hidden />
                  {blockedReason}
                </p>
              )}
              <Button
                variant="outline"
                size="sm"
                disabled={submitting || importing}
                onClick={closeRecord}
              >
                {uiText("Cancel")}
              </Button>
              {mode === "manual" ? (
                <Button
                  size="sm"
                  onClick={submitResult}
                  loading={submitting}
                  disabled={blockedReason !== null}
                  aria-describedby={blockedReason ? `${formId}-reason` : undefined}
                >
                  {uiText(run ? "Save" : "Save record")}
                </Button>
              ) : (
                <Button
                  size="sm"
                  onClick={runAutoImport}
                  loading={importing}
                  disabled={!selectedPrinterId}
                >
                  {uiText("Fetch & Import")}
                </Button>
              )}
            </>
          }
        >
          <div
            className="space-y-4"
            onKeyDown={(event) => {
              if (
                event.defaultPrevented ||
                event.nativeEvent.isComposing ||
                event.repeat ||
                event.altKey ||
                event.shiftKey ||
                !(event.ctrlKey || event.metaKey) ||
                event.key !== "Enter" ||
                mode !== "manual"
              )
                return;
              event.preventDefault();
              void submitResult();
            }}
          >
            {mode === "manual" ? (
              <div className="space-y-5 px-6 py-5">
                <div className="flex justify-end">
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => {
                      setMode("auto");
                      setSelectedPrinterId(null);
                    }}
                  >
                    {uiText("Import from printer")}
                  </Button>
                </div>
                <OptionPicker
                  label={uiText("G-code Revision")}
                  searchPlaceholder={uiText("Search revisions")}
                  value={selectedFileId}
                  options={gcodeFiles.map((file) => ({
                    value: file.id,
                    label: `${uiText("Rev ")}${file.gcode_revision_number ?? file.version}${file.revision_label ? ` · ${file.revision_label}` : ""}`,
                    description: file.original_filename,
                  }))}
                  onChange={chooseRevision}
                />
                {runs.length > 0 && (
                  <RecordedRunField
                    name={`${formId}-run`}
                    runs={runs}
                    value={chosenRun}
                    onChange={chooseRun}
                    disabled={submitting}
                  />
                )}
                {chosenRun !== null && (
                  <fieldset className="min-w-0">
                    <legend className="mb-1.5 text-sm font-medium">
                      {uiText("Observed outcome")}
                    </legend>
                    <div className={cn("grid gap-2", run ? "grid-cols-2" : "grid-cols-3")}>
                      {outcomeOptions.map((outcome) => (
                        <label
                          key={outcome.value}
                          className="flex min-h-11 cursor-action items-center gap-3 rounded-lg border border-border bg-card px-3 text-sm hover:bg-muted has-checked:border-muted-foreground has-checked:bg-accent has-focus-visible:outline-2 has-focus-visible:outline-ring"
                        >
                          <input
                            type="radio"
                            name={`${formId}-outcome`}
                            className="size-4 shrink-0 accent-primary"
                            checked={jobState === outcome.value}
                            onChange={() => setChosenOutcome(outcome.value)}
                          />
                          {outcome.label}
                        </label>
                      ))}
                    </div>
                  </fieldset>
                )}
                {run && jobState === "failed" && (
                  <OptionalFailureCategoryField
                    value={cause}
                    onChange={setRunCause}
                    disabled={submitting}
                  />
                )}
                {chosenRun === "unlisted" && (
                  <>
                    <OptionPicker
                      label={uiText("Printer")}
                      searchPlaceholder={uiText("Search printers")}
                      value={manualPrinterId}
                      placeholder={uiText("Choose printer")}
                      options={printers.map((printer) => ({
                        value: printer.id,
                        label: printer.name,
                      }))}
                      onChange={(printerId) => {
                        setAdhocPrinter(false);
                        setSelectedPrinterId(printerId);
                      }}
                      other={{
                        label: uiText("Other (not listed)…"),
                        selected: adhocPrinter,
                        onSelect: () => {
                          setAdhocPrinter(true);
                          setSelectedPrinterId(null);
                        },
                      }}
                    />
                    {adhocPrinter && (
                      <div>
                        <label className="mb-1.5 block text-sm font-medium" htmlFor={`${formId}-3`}>
                          {uiText("Printer name")}
                        </label>
                        <Input
                          id={`${formId}-3`}
                          value={adhocPrinterName}
                          onChange={(e) => setAdhocPrinterName(e.target.value)}
                          maxLength={128}
                          placeholder={uiText("e.g. Garage Prusa MK4")}
                        />
                      </div>
                    )}
                    <div className="grid gap-3 md:grid-cols-2">
                      <FormField label={uiText("Started")} htmlFor={`${formId}-6`} optional>
                        <Input
                          id={`${formId}-6`}
                          type="datetime-local"
                          value={startedAt}
                          onChange={(e) => setStartedAt(e.target.value)}
                        />
                      </FormField>
                      <FormField label={uiText("Finished")} htmlFor={`${formId}-7`} optional>
                        <Input
                          id={`${formId}-7`}
                          type="datetime-local"
                          value={finishedAt}
                          onChange={(e) => setFinishedAt(e.target.value)}
                        />
                      </FormField>
                    </div>
                    {estimatedFilament != null && (
                      <p className="text-sm text-muted-foreground">
                        {uiText("Filament estimate")} ·{" "}
                        {formatPlateEstimate("filament_weight_g", estimatedFilament)} ·{" "}
                        {uiText("G-code estimate")}
                      </p>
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
                    {spoolmanEnabled && spools.length > 0 && (
                      <SpoolPicker
                        label={`${uiText("Spool")} ${uiText("(optional)")}`}
                        inventory={spools}
                        value={selectedSpool?.spool_id ?? null}
                        selectionChanged={needsSpoolReview}
                        onChange={(value) => {
                          const choice =
                            value === null ? null : spools.find((spool) => spool.id === value);
                          if (choice !== undefined)
                            setSelectedSpool(choice ? chooseSpool(choice) : null);
                        }}
                        disabled={submitting}
                      />
                    )}
                    {needsSpoolReview &&
                      (spools.length ? (
                        <p role="status" className="text-sm text-muted-foreground">
                          {uiText("spoolman.selection.required")}
                        </p>
                      ) : (
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          onClick={() => setSelectedSpool(null)}
                        >
                          {uiText("spoolman.selection.clear")}
                        </Button>
                      ))}
                    {(jobState === "failed" || jobState === "cancelled") && (
                      <div>
                        <label className="mb-1.5 block text-sm font-medium" htmlFor={`${formId}-8`}>
                          {uiText("What went wrong")}
                        </label>
                        <textarea
                          id={`${formId}-8`}
                          rows={3}
                          maxLength={1024}
                          className={`${inputClasses} h-auto resize-none py-2`}
                          ref={(node) => {
                            if (initialEntry?.state === "failed")
                              node?.setAttribute("autofocus", "");
                          }}
                          value={jobError}
                          onChange={(e) => setJobError(e.target.value)}
                          placeholder={uiText("Describe what went wrong…")}
                        />
                        <p className="mt-1.5 text-sm text-muted-foreground">
                          {uiText("Saved with the record and shown in Activity.")}
                        </p>
                      </div>
                    )}
                    {jobState === "failed" && (
                      <PrintFailureCategoryField
                        value={failureCategory}
                        onChange={setFailureCategory}
                        disabled={submitting}
                      />
                    )}
                  </>
                )}
              </div>
            ) : (
              <div className="space-y-2">
                <p className="text-xs text-on-surface-variant">
                  {uiText(
                    "Read the print history a printer keeps and import the runs of this model's G-code files.",
                  )}
                </p>
                {printersQuery.isPending ? (
                  <p role="status">{uiText("Loading printers…")}</p>
                ) : printersQuery.isError ? (
                  <ReadFailure
                    title={uiText("Couldn’t load printers.")}
                    error={printersQuery.error}
                    onRetry={() => void printersQuery.refetch()}
                    retrying={printersQuery.isFetching}
                  />
                ) : importPrinters.length === 0 ? (
                  <div className="space-y-3 border-t border-border pt-3">
                    <p className="text-sm">
                      {uiText("No printer that keeps a print history is available.")}
                    </p>
                    <Button variant="outline" size="sm" onClick={openAdd}>
                      {uiText("Add record manually")}
                    </Button>
                  </div>
                ) : (
                  <OptionPicker
                    label={uiText("Printer")}
                    searchPlaceholder={uiText("Search printers")}
                    placeholder={uiText("Choose printer")}
                    value={selectedPrinterId}
                    options={importPrinters.map((printer) => ({
                      value: printer.id,
                      label: printer.name,
                    }))}
                    onChange={(value) => {
                      setSelectedPrinterId(value);
                      setImportResults([]);
                      setImportDone(false);
                    }}
                  />
                )}
                {importDone && importResults.length > 0 && (
                  <div className="space-y-1">
                    {importResults.map((r) => (
                      <div
                        key={`${r.filename}:${r.startTime ?? ""}`}
                        className="flex items-center gap-2 text-xs"
                      >
                        {r.imported ? (
                          <CheckCircle2 className="h-3.5 w-3.5 text-success shrink-0" />
                        ) : (
                          <XCircle className="h-3.5 w-3.5 text-on-surface-variant shrink-0" />
                        )}
                        <span
                          className={r.imported ? "text-on-surface" : "text-on-surface-variant"}
                        >
                          {r.filename}
                        </span>
                        <span className="opacity-50">
                          {r.imported ? uiText("imported") : uiText("already exists")}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
                {importDone && importResults.length === 0 && (
                  <p className="text-xs text-on-surface-variant">
                    {uiText("No matching jobs found on this printer.")}
                  </p>
                )}
              </div>
            )}
          </div>
        </Modal>

        {showHistory && (
          <div className="mt-2 overflow-hidden rounded-lg border border-border bg-card">
            {visibleJobs.length === 0 ? (
              <div className="space-y-2.5 px-3.5 py-4 text-sm/5">
                <p>
                  {gcodeFiles.length === 0
                    ? uiText("modelDetail.historyNeedsRevision")
                    : revisionFilter === null
                      ? uiText("No print history yet.")
                      : uiText("modelDetail.noRevisionActivity")}
                </p>
                {gcodeFiles.length > 0 && revisionFilter === null && (
                  <p className="text-muted-foreground">
                    {uiText(
                      "Record a result after each print, or import past jobs from a connected printer.",
                    )}
                  </p>
                )}
              </div>
            ) : (
              visibleJobs.map((job) => {
                const revision = gcodeFiles.find((file) => file.id === job.file_id);
                const printer = printers.find((candidate) => candidate.id === job.printer_id);
                return (
                  <article
                    key={job.id}
                    className="flex flex-wrap items-start gap-3 border-t border-border px-3.5 py-3 text-sm first:border-t-0"
                  >
                    <JobOutcome job={job} />
                    <div className="flex min-w-0 flex-1 basis-52 flex-col gap-1 wrap-anywhere">
                      <div className="flex flex-wrap items-baseline justify-between gap-2">
                        <span className="break-words">
                          {job.source === "external"
                            ? printJobArtifactLabel(job)
                            : uiText("Rev {value1}", {
                                value1: String(job.gcode_revision_number ?? "—"),
                              })}
                          {" · "}
                          {job.printer_name}
                        </span>
                        <span className="flex flex-wrap items-center gap-1.5">
                          <AttemptHistoryAction jobId={job.id} />
                          {printer && (
                            <Suspense fallback={null}>
                              <QueueAgain job={{ ...job, model_id: modelId }} printer={printer} />
                            </Suspense>
                          )}
                          {revision && onOpenRevision && (
                            <Button
                              size="xs"
                              variant="ghost"
                              onClick={() => onOpenRevision(revision.id)}
                            >
                              {uiText("modelDetail.viewRevision")}
                            </Button>
                          )}
                        </span>
                      </div>
                      <p className="text-sm text-muted-foreground tabular-nums">
                        {timeAgo(job.finished_at ?? job.started_at ?? job.created_at)}
                        {job.material_type ? ` · ${job.material_type}` : ""}
                        {job.actual_duration_s != null
                          ? ` · ${formatPlateEstimate("estimated_time_s", job.actual_duration_s)}`
                          : ""}
                        {job.filament_used_g != null
                          ? ` · ${formatPlateEstimate("filament_weight_g", job.filament_used_g)}`
                          : ""}
                        {job.filament_cost != null && job.production_cost == null
                          ? ` · ${formatCost(job.filament_cost)}`
                          : ""}
                      </p>
                      {job.source === "external" && (
                        <p className="text-xs uppercase tracking-wider text-muted-foreground">
                          {knownUiText(job.artifact_evidence)}
                        </p>
                      )}
                      <PrintJobReproducibility
                        job={job}
                        previewHref={`/models/${modelId}`}
                        presentation="history"
                      />
                      {job.production_cost && <PrintJobCost cost={job.production_cost} />}
                      <PrintJobSpools planned={job.planned_spools} reported={job.reported_spools} />
                      <div className="self-start empty:hidden">
                        <PrintReviewControl job={job} modelId={modelId} variant="compact" />
                      </div>
                      {job.failure_category && !job.review && (
                        <PrintFailureCategoryControl
                          jobId={job.id}
                          category={job.failure_category}
                          onSaved={onCategorySaved}
                        />
                      )}
                      {job.error && (
                        <p className="break-words text-sm text-error">
                          {printJobErrorText(job, job.error)}
                        </p>
                      )}
                    </div>
                  </article>
                );
              })
            )}
          </div>
        )}
      </section>
    </Localized>
  );
}
