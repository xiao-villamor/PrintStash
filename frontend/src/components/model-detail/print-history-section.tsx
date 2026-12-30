"use client";

import { lazy, Suspense, useState } from "react";

import { Button } from "@/components/ui/button";
import { inputClasses } from "@/components/ui/input";
import { Localized } from "@/components/ui/localized";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { FileRead, ModelPrintJobRead } from "@/types";

import { PrintDetailDialog } from "./print-detail-dialog";
import { PrintHistoryRow } from "./print-history-row";
import type { RecordMode } from "./record-result/record-result-dialog";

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
  const [detail, setDetail] = useState<{ jobId: number; open: boolean } | null>(null);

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
  const detailJob = showHistory && detail ? jobs.find((job) => job.id === detail.jobId) : undefined;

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
              <ul aria-label={uiText("Print history")}>
                {visibleJobs.map((job) => (
                  <PrintHistoryRow
                    key={job.id}
                    job={job}
                    showRevision={gcodeFiles.length > 1 && revisionFilter === null}
                    onOpen={() => setDetail({ jobId: job.id, open: true })}
                  />
                ))}
              </ul>
            )}
          </div>
        )}
        {detailJob && (
          <PrintDetailDialog
            key={detailJob.id}
            open={detail?.open === true}
            onClose={() => setDetail({ jobId: detailJob.id, open: false })}
            job={detailJob}
            modelId={modelId}
            onCategorySaved={onCategorySaved}
            onOpenRevision={
              onOpenRevision && gcodeFiles.some((file) => file.id === detailJob.file_id)
                ? () => onOpenRevision(detailJob.file_id)
                : undefined
            }
          />
        )}
      </section>
    </Localized>
  );
}
