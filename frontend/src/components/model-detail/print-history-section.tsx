"use client";

import { getErrorMessage } from "@/lib/errors";
import { isMessageKey, knownUiText, uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";

import { lazy, Suspense, useState } from "react";

import { usePrinters } from "@/lib/queries";
import { formatCost, timeAgo } from "@/lib/format";
import type { FileRead, ModelPrintJobRead } from "@/types";
import { PrintFailureCategoryControl } from "@/components/print-failure-category";
import { PrintJobReproducibility } from "@/components/print-job-reproducibility";
import { AttemptHistoryAction } from "@/features/printers/attempts";
import { useObservedText } from "@/features/printers/observed/text";
import { finishPhotoOf, PrintPhoto, PrintReviewControl } from "@/features/printers/outcomes";
import { PrintJobCost } from "@/components/print-job-cost";
import { PrintJobSpools } from "@/components/print-job-spools";
import { printJobArtifactLabel } from "@/lib/print-job-reproducibility";

import { formatPlateEstimate } from "./format-plate-estimate";
import { PrintStateBadge } from "./print-state-badge";
import type { RecordMode } from "./record-result/record-result-dialog";
import { Button } from "@/components/ui/button";
import { inputClasses } from "@/components/ui/input";
import { Localized } from "@/components/ui/localized";

const QueueAgain = lazy(() =>
  import("@/components/fleet-add-job").then((module) => ({
    default: module.FleetQueueAgainAction,
  })),
);

const RecordResultDialog = lazy(() =>
  import("./record-result/record-result-dialog").then((module) => ({
    default: module.RecordResultDialog,
  })),
);

interface RecordSession {
  id: number;
  mode: RecordMode;
  fileId: number | null;
  asked: "completed" | "failed" | null;
}

function printJobErrorText(job: ModelPrintJobRead, error: string): string {
  if (job.source === "manual") return error;
  const key = `printHistory.error.${error}`;
  if (isMessageKey(key)) return uiText(key);
  if (/^\d+$/.test(error)) return uiText("printHistory.printerError", { code: error });
  // Printer history can carry a recorded diagnostic sentence or a stable code.
  return /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/.test(error) ? getErrorMessage(error) : error;
}

function JobError({ job, error }: { job: ModelPrintJobRead; error: string }) {
  const t = useObservedText();
  const { fault } = job;
  return (
    <p className="break-words text-sm text-error">
      {fault ? (
        <>
          {t?.(`fault.${fault.cause ?? fault.part ?? "printer"}`)}{" "}
          <span className="font-mono text-xs">{fault.code}</span>
        </>
      ) : (
        printJobErrorText(job, error)
      )}
    </p>
  );
}

function JobOutcome({ job }: { job: ModelPrintJobRead }) {
  return (
    <div className="flex flex-col items-start gap-2">
      <PrintStateBadge job={job} className="min-w-24" />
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
  const [record, setRecord] = useState<RecordSession | null>(() =>
    initialEntry
      ? { id: 0, mode: "manual", fileId: initialEntry.fileId, asked: initialEntry.state }
      : null,
  );
  const [recordOpen, setRecordOpen] = useState(record !== null);
  const printers = usePrinters().data ?? [];

  function openRecord(mode: RecordMode) {
    setRecord({
      id: (record?.id ?? 0) + 1,
      mode,
      fileId: revisionFilter ?? gcodeFiles[0]?.id ?? null,
      asked: null,
    });
    setRecordOpen(true);
  }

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
                  <Button size="sm" variant="ghost" onClick={() => openRecord("auto")}>
                    {uiText("Import from printer")}
                  </Button>
                  <Button size="sm" variant="outline" onClick={() => openRecord("manual")}>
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
        {record && (
          <Suspense fallback={null}>
            <RecordResultDialog
              key={record.id}
              open={recordOpen}
              onClose={() => {
                setRecordOpen(false);
                onDraftClosed?.();
              }}
              initialMode={record.mode}
              initialFileId={record.fileId}
              asked={record.asked}
              jobs={jobs}
              modelId={modelId}
              modelName={modelName}
              gcodeFiles={gcodeFiles}
              onJobCreated={onJobCreated}
              onViewActivity={onViewActivity}
            />
          </Suspense>
        )}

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
                        {!job.is_print && job.finished_at !== null
                          ? ` · ${uiText("No print start recorded")}`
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
                      {job.is_print && job.failure_category && !job.review && (
                        <PrintFailureCategoryControl
                          jobId={job.id}
                          category={job.failure_category}
                          onSaved={onCategorySaved}
                        />
                      )}
                      {job.error && <JobError job={job} error={job.error} />}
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
