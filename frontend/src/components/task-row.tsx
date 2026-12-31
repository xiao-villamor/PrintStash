import { MultipartExportDownload } from "@/components/multipart-export-download";
import { Button } from "@/components/ui/button";
import { JobRetry } from "@/components/job-retry";
import { StagedInputRecovery } from "@/components/staged-input-recovery";

import { formatBytes, formatDuration } from "@/lib/format";
import { cancelArchiveTransfer, isArchiveTransferActive } from "@/lib/archive-upload";
import { uiMessage, uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";
import { toast } from "@/lib/toast";
import {
  isArtifactUploadActive,
  isTaskUploadRunning,
  pauseArtifactUpload,
} from "@/lib/upload-activity";

import { AlertTriangle, CheckCircle2, Loader2, XCircle, MinusCircle, WifiOff } from "lucide-react";
import { Link } from "@/lib/link";
import { ImportedGuides } from "@/components/imported-guides";
import { TaskFailedItems } from "@/components/task-failed-items";
import { useAuth } from "@/lib/auth-context";

import type { TaskItem } from "@/lib/task-center";
import {
  finishedPartially,
  needsArchiveReview,
  resumeRetriedJob,
  retryRoute,
  taskTitle,
  taskDetail,
  updateTask,
} from "@/lib/task-center";
import { knownUiText } from "@/lib/locale";
import { requestArchiveReview } from "@/lib/archive-review-events";

function withoutProgress(task: TaskItem): boolean {
  return (
    task.jobKind === "backups.create" ||
    task.jobKind === "backups.automatic" ||
    task.jobKind === "library.multipart_export"
  );
}

export function TaskRow({ task, onNavigate }: { task: TaskItem; onNavigate?: () => void }) {
  useUiLocale();
  const { user } = useAuth();
  const active = (task.status === "pending" || task.status === "running") && !task.uploadPaused;
  const partial = finishedPartially(task);
  const retry = retryRoute(task);
  return (
    <div className="px-4 py-3">
      <div className="flex items-start gap-3">
        <div className="mt-0.5">
          {active && task.uploadWaiting ? (
            <WifiOff className="h-4 w-4 text-warning" aria-hidden />
          ) : active ? (
            <Loader2 className="h-4 w-4 animate-spin text-primary" />
          ) : task.jobReason === "derivative_group_disabled" ? (
            <MinusCircle className="h-4 w-4 text-muted-foreground" />
          ) : partial ? (
            <AlertTriangle className="h-4 w-4 text-warning" aria-hidden />
          ) : task.status === "completed" ? (
            <CheckCircle2 className="h-4 w-4 text-success" />
          ) : (
            <XCircle className="h-4 w-4 text-destructive" />
          )}
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-center justify-between gap-3">
            <p className="truncate text-sm font-medium text-foreground">{taskTitle(task)}</p>
            <span className="shrink-0 text-xs capitalize text-muted-foreground">
              {task.jobReason === "derivative_group_disabled"
                ? uiText("Processing disabled")
                : task.uploadPaused
                  ? uiText("Paused")
                  : active && task.uploadWaiting
                    ? uiText("uploads.waiting")
                    : needsArchiveReview(task)
                      ? uiText("Ready")
                      : partial
                        ? uiText("tasks.partial")
                        : knownUiText(task.status)}
            </span>
          </div>
          {(task.detail || task.stage) && (
            <p
              className={`mt-0.5 text-xs text-muted-foreground ${task.ambient ? "" : "line-clamp-2"}`}
            >
              {taskDetail(task)}
            </p>
          )}
          {task.status === "completed" && task.uploadedModel && (
            <div className="mt-2 space-y-1 text-xs">
              <p className="text-muted-foreground">
                {uiText(
                  task.uploadedModel.created
                    ? "Created a new Model."
                    : "Saved to an existing Model. Open it to review files and revisions.",
                )}
              </p>
              <Link
                href={`/models/${task.uploadedModel.id}`}
                onClick={onNavigate}
                className="inline-flex rounded px-2 py-1 font-medium text-primary underline underline-offset-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                {uiText("Open Model")}
              </Link>
            </div>
          )}
          {task.status === "completed" && task.multipartModelId !== undefined && (
            <Link
              href={`/multipart-models/${task.multipartModelId}`}
              onClick={onNavigate}
              className="mt-2 inline-block text-xs text-primary underline underline-offset-2"
            >
              {uiText("Open Multipart Model")}
            </Link>
          )}
          {task.status === "completed" && task.multipartExport && (
            <MultipartExportDownload file={task.multipartExport} />
          )}
          <ImportedGuides task={task} onNavigate={onNavigate} />
          {task.archiveUploading && task.archiveSizeBytes !== undefined && (
            <div className="mt-1 space-y-0.5 text-xs text-muted-foreground">
              <p>
                {task.archiveTransferredBytes === undefined
                  ? uiText("Uploading {size}. Keep this browser tab open.", {
                      size: formatBytes(task.archiveSizeBytes),
                    })
                  : task.archiveTransferredBytes >= task.archiveSizeBytes
                    ? uiText("Sent {total} from this browser (100%)", {
                        total: formatBytes(task.archiveSizeBytes),
                      })
                    : uiText("Uploaded {sent} of {total} ({percent}%)", {
                        sent: formatBytes(task.archiveTransferredBytes),
                        total: formatBytes(task.archiveSizeBytes),
                        percent: String(
                          task.archiveSizeBytes > 0
                            ? Math.min(
                                100,
                                Math.round(
                                  (task.archiveTransferredBytes / task.archiveSizeBytes) * 100,
                                ),
                              )
                            : 0,
                        ),
                      })}
              </p>
              {task.archiveSpeedBytesPerSecond !== undefined &&
                task.archiveEtaSeconds !== undefined && (
                  <p>
                    {uiText("{speed}/s · about {time} remaining", {
                      speed: formatBytes(task.archiveSpeedBytesPerSecond),
                      time: formatDuration(Math.ceil(task.archiveEtaSeconds)),
                    })}
                  </p>
                )}
              <p>{uiText("Keep this browser tab open during upload.")}</p>
            </div>
          )}
          {active &&
            task.total == null &&
            !task.archiveUploading &&
            task.similarityRunId === undefined &&
            !withoutProgress(task) && (
              <p className="mt-1 text-xs text-muted-foreground">
                {task.jobId || task.jobIds?.length
                  ? uiText("Discovering total… Safe to close this view.")
                  : uiText("Keep this browser tab open until this task finishes.")}
              </p>
            )}
          {task.jobReason !== "derivative_group_disabled" &&
            (task.similarityRunId === undefined || task.status === "completed") &&
            !withoutProgress(task) && (
              <div
                role="progressbar"
                aria-label={uiText("Progress")}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={task.progress}
                className="mt-2 h-1.5 overflow-hidden rounded bg-muted"
              >
                <div
                  className={`h-full w-full origin-left transition-transform duration-slow ease-linear ${task.status === "failed" ? "bg-destructive" : "bg-primary"}`}
                  style={{ transform: `scaleX(${Math.min(100, task.progress) / 100})` }}
                />
              </div>
            )}
          <TaskFailedItems task={task} onNavigate={onNavigate} />
          {task.jobId && task.staging && (
            <StagedInputRecovery
              jobId={task.jobId}
              staging={task.staging}
              onDiscard={() => updateTask(task.id, { staging: null, retryable: false })}
            />
          )}
          {task.jobId && retry === "job" && (
            <JobRetry jobId={task.jobId} onRetried={(job) => resumeRetriedJob(task.id, job)} />
          )}
          {retry === "pending-imports" && (
            <Link
              href="/inbox"
              onClick={onNavigate}
              className="mt-2 inline-block rounded border border-border px-2 py-1 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {uiText("Review and retry")}
            </Link>
          )}
          {task.status !== "completed" && <UploadControls task={task} />}
          {isArchiveTransferActive(task.id) && (
            <button
              type="button"
              onClick={() => cancelArchiveTransfer(task.id)}
              className="mt-2 rounded border border-border px-2 py-1 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {uiText("Cancel upload")}
            </button>
          )}
          {needsArchiveReview(task) && (
            <Button
              type="button"
              size="xs"
              className="mt-2"
              onClick={() => {
                if (task.jobId) requestArchiveReview(task.jobId);
              }}
            >
              {uiText("Choose ZIP files")}
            </Button>
          )}
          {task.similarityRunId !== undefined && (
            <Link
              href="/library/similar"
              className="mt-2 inline-block text-xs font-medium text-primary underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              {uiText("similarity.viewAnalysis")}
            </Link>
          )}
          {task.jobKind === "ingestion.library_import" &&
            task.status === "completed" &&
            user?.is_superuser && (
              <Link
                href="/settings?section=work"
                className="mt-2 inline-block text-xs font-medium text-primary underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                {uiText("View preview activity")}
              </Link>
            )}
        </div>
      </div>
    </div>
  );
}

const uploadWorkflow = () => import("@/lib/model-upload-workflow");

function UploadControls({ task }: { task: TaskItem }) {
  const sessionId = task.uploadSessionId;
  const transferring =
    sessionId !== undefined && isArtifactUploadActive(sessionId) && !task.uploadPaused;
  const resumable =
    sessionId !== undefined &&
    !transferring &&
    (task.uploadPaused === true || task.status === "failed");
  const withoutSession =
    sessionId === undefined &&
    isTaskUploadRunning(task.id) &&
    (task.uploadWaiting === true || !task.jobIds?.length);
  if (!transferring && !resumable && !withoutSession) return null;

  const pause = () => {
    if (sessionId === undefined || !pauseArtifactUpload(sessionId)) return;
    updateTask(task.id, {
      uploadPaused: true,
      uploadWaiting: false,
      detail: uiMessage("Paused"),
      retryable: true,
    });
  };

  const resume = async (file: File, uploadSessionId: string) => {
    const { resumeModelUpload } = await uploadWorkflow();
    await resumeModelUpload({ id: task.id, uploadSessionId }, file);
  };
  const cancel = async () => {
    const { cancelModelUpload } = await uploadWorkflow();
    await cancelModelUpload(task);
  };

  return (
    <div className="mt-2 flex flex-wrap gap-2">
      {transferring && (
        <button
          type="button"
          onClick={pause}
          className="rounded border border-border px-2 py-1 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {uiText("Pause upload")}
        </button>
      )}
      {resumable && (
        <label className="cursor-action rounded border border-border px-2 py-1 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-within:outline-none focus-within:ring-2 focus-within:ring-ring">
          {uiText("Resume upload")}
          <input
            type="file"
            className="sr-only"
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) resume(file, sessionId).catch(toast.error);
              event.target.value = "";
            }}
          />
        </label>
      )}
      <button
        type="button"
        onClick={() => void cancel().catch(toast.error)}
        className="rounded border border-border px-2 py-1 text-xs font-medium text-foreground transition-colors hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        {uiText("Cancel upload")}
      </button>
    </div>
  );
}
