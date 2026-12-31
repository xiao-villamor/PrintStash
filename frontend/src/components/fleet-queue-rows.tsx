import { EmptyState } from "@/components/ui/empty-state";
import { memo } from "react";
import { ArrowDown, ArrowUp, FileBox, Layers3, Pencil, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Localized } from "@/components/ui/localized";
import { Printer3D } from "@/components/ui/printer-3d";
import type { updateFleetJob } from "@/lib/api";
import { useUiLocale } from "@/lib/i18n";
import { recordedDate } from "@/features/printers/attempts/presentation";
import { printErrorText } from "@/features/printers/print-error";
import { upcomingStart, waitsForStart } from "@/features/printers/start-schedule";
import { knownUiText, uiText } from "@/lib/locale";
import { isFileRefusal, queueHoldLabel, RESTORED_FROM_BACKUP } from "@/lib/queue-holds";
import {
  OUTCOME_LABELS,
  overruledReport,
  shownOutcome,
  type ShownOutcome,
} from "@/features/printers/outcomes";
import { blockedReasonText, queuedWait } from "@/features/printers/routing-hold";
import { jobsToTellApart, jobTitle } from "@/lib/queue-job-name";
import { placeInLine, type visibleQueue } from "@/lib/queue-lanes";
import { Link } from "@/lib/link";
import type { EarlierAttemptRead, PrinterRead, PrintJobRead } from "@/types";

/** The waiting jobs. Live progress of an active print must not redraw them. */
export const WaitingJobs = memo(function WaitingJobs({
  emptyState,
  emptyHelp,
  emptyAction,
  queue,
  printers,
  busy,
  releaseAction,
  startAction,
  stockAction,
  mutate,
  updateJob,
  onEdit,
  onDelete,
}: {
  emptyState: string;
  emptyHelp?: string;
  emptyAction: React.ReactNode;
  queue: ReturnType<typeof visibleQueue>;
  printers: Map<number, PrinterRead>;
  busy: number | null;
  releaseAction: (job: PrintJobRead) => React.ReactNode;
  startAction: (job: PrintJobRead) => React.ReactNode;
  stockAction: (job: PrintJobRead) => React.ReactNode;
  mutate: (jobId: number, action: () => ReturnType<typeof updateFleetJob>) => Promise<boolean>;
  updateJob: typeof updateFleetJob;
  onEdit: (job: PrintJobRead) => void;
  onDelete: (job: PrintJobRead) => void;
}) {
  useUiLocale();
  const move = (job: PrintJobRead, position: number) =>
    void mutate(job.id, () =>
      updateJob(job.id, { queue_position: position, expected_updated_at: job.updated_at }),
    );
  return (
    <QueueSection
      emptyState={emptyState}
      emptyHelp={emptyHelp}
      emptyAction={emptyAction}
      title={uiText("Queued")}
      jobs={queue.jobs}
      printers={printers}
      busy={busy}
      batchAction={startAction}
      place={(job, index) => placeInLine(queue.indices[index] + 1, job.id === queue.first)}
      actions={(job, index) => {
        const laneIndex = queue.indices[index];
        const laneSize = queue.sizes[job.priority ?? "normal"];
        const name = { value1: jobTitle(job) };
        return (
          <>
            <div className="queue-register-decisions">
              {releaseAction(job)}
              {job.batch_id == null && startAction(job)}
            </div>
            {stockAction(job)}
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={uiText("Move {value1} up", name)}
              disabled={busy === job.id || laneIndex === 0}
              onClick={() => move(job, laneIndex)}
            >
              <ArrowUp className="h-4 w-4" />
            </Button>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={uiText("Move {value1} down", name)}
              disabled={busy === job.id || laneIndex === laneSize - 1}
              onClick={() => move(job, laneIndex + 2)}
            >
              <ArrowDown className="h-4 w-4" />
            </Button>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={uiText("Edit {value1}", name)}
              disabled={busy === job.id}
              onClick={() => onEdit(job)}
            >
              <Pencil className="h-4 w-4" />
            </Button>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={uiText("Delete {value1}", name)}
              disabled={busy === job.id}
              onClick={() => onDelete(job)}
            >
              <Trash2 className="h-4 w-4" />
            </Button>
          </>
        );
      }}
    />
  );
});

/** Drops the schedule. On a batch it starts every waiting copy, as the server does. */
export function StartNowButton({
  job,
  disabled,
  onClick,
}: {
  job: PrintJobRead;
  disabled: boolean;
  onClick: () => void;
}) {
  return (
    <Button
      variant="outline"
      size="sm"
      aria-label={
        job.batch_id == null
          ? uiText("fleet.start.nowNamed", { name: jobTitle(job) })
          : uiText("fleet.start.nowBatch", { id: job.batch_id })
      }
      disabled={disabled}
      onClick={onClick}
    >
      {uiText("fleet.start.now")}
    </Button>
  );
}

const ENDED: ReadonlySet<ShownOutcome> = new Set([
  "completed",
  "failed",
  "cancelled",
  "unknown",
  "sent",
]);

function earlierAttemptText(attempt: EarlierAttemptRead): string {
  return [
    uiText("queue.earlierAttempt", {
      printer:
        attempt.printer_name ?? uiText("Printer {value1}", { value1: attempt.printer_id ?? "" }),
      reason: attempt.error ? printErrorText(attempt.error) : uiText("queue.failureUnknown"),
    }),
    recordedDate(attempt.failed_at),
  ].join(" · ");
}

function batchHeading(entries: readonly { job: PrintJobRead }[]): string {
  const { batch_id, batch_quantity } = entries[0].job;
  if (batch_quantity != null && batch_quantity !== entries.length)
    return uiText("queue.batchCopies", {
      id: batch_id ?? "",
      shown: entries.length,
      total: batch_quantity,
    });
  return uiText("Batch #{value1} · {value2} copies", {
    value1: String(batch_id ?? ""),
    value2: String(entries.length),
  });
}

function QueueJobState({ job, printer }: { job: PrintJobRead; printer: PrinterRead | undefined }) {
  const waiting = job.state === "queued" && !job.hold_reason ? queuedWait(job, printer) : null;
  const shown = shownOutcome(job);
  const reported = overruledReport(job);
  return (
    <div
      className="queue-register-state"
      data-state={
        job.stock_held ||
        job.hold_reason ||
        job.blocked_reason ||
        waiting ||
        job.operator_gate_state === "pending"
          ? "held"
          : shown
      }
    >
      <strong>
        <i />
        <span className="first-letter:uppercase">
          {ENDED.has(shown)
            ? uiText(OUTCOME_LABELS[shown])
            : (waiting?.title ?? knownUiText(job.state))}
        </span>
      </strong>
      {reported && <small>{reported}</small>}
      {job.state === "queued" && upcomingStart(job.scheduled_start_at) && (
        <small>{upcomingStart(job.scheduled_start_at)}</small>
      )}
      {job.stock_held && <small>{uiText("fleet.reservations.held")}</small>}
      {job.hold_reason && <small>{queueHoldLabel(job.hold_reason)}</small>}
      {waiting ? (
        <small>{waiting.detail}</small>
      ) : (
        job.blocked_reason && (
          <small>{blockedReasonText(job.blocked_reason, printer?.status)}</small>
        )
      )}
      {job.error && (job.state === "failed" || isFileRefusal(job.error)) && (
        <small className="wrap-anywhere">{printErrorText(job.error)}</small>
      )}
      {job.state === "failed" && shown === "failed" && !job.error && (
        <small>
          {uiText("queue.failureUnknown")}
          {job.printer_id !== null && (
            <>
              {" "}
              <Link href={`/printers/${job.printer_id}`} className="underline underline-offset-2">
                {uiText("Open printer")}
              </Link>
            </>
          )}
        </small>
      )}
      {job.earlier_attempts?.map((attempt, index) => (
        <small key={index} className="wrap-anywhere">
          {earlierAttemptText(attempt)}
        </small>
      ))}
      {job.feed_assignment?.some((feed) => feed.spool_replaced) && (
        <small>{uiText("Spool replaced")}</small>
      )}
      {job.operator_gate_state === "pending" && <small>{uiText("printers.hold.part")}</small>}
      {["printing", "paused"].includes(job.state) && (
        <div className="queue-register-progress">
          <progress aria-label={uiText("Progress")} max={1} value={job.progress} />
          <span>{Math.round(job.progress * 100)}%</span>
        </div>
      )}
    </div>
  );
}

export function QueueSection({
  title,
  emptyState,
  emptyHelp,
  emptyAction,
  jobs,
  printers,
  busy,
  actions,
  batchAction,
  place,
  focusRow,
}: {
  title: string;
  emptyState: string;
  emptyHelp?: string;
  emptyAction: React.ReactNode;
  jobs: PrintJobRead[];
  printers: Map<number, PrinterRead>;
  busy: number | null;
  actions?: (job: PrintJobRead, index: number) => React.ReactNode;
  batchAction?: (firstWaiting: PrintJobRead) => React.ReactNode;
  place?: (job: PrintJobRead, index: number) => string;
  focusRow?: (element: HTMLDivElement | null) => void;
}) {
  useUiLocale();
  const groups = Array.from(
    jobs.reduce((result, job, index) => {
      const key = job.batch_id == null ? `job-${job.id}` : `batch-${job.batch_id}`;
      const current = result.get(key) ?? [];
      current.push({ job, index });
      result.set(key, current);
      return result;
    }, new Map<string, Array<{ job: PrintJobRead; index: number }>>()),
  );
  const sameModel = jobsToTellApart(jobs);
  const row = (job: PrintJobRead, index: number) => (
    <div
      key={job.id}
      ref={focusRow}
      tabIndex={focusRow ? -1 : undefined}
      className="queue-register-row"
    >
      <div className="queue-register-name">
        <span className="queue-file-mark">
          <FileBox className="size-4" />
        </span>
        <div>
          <strong title={job.display_name}>
            {jobTitle(job)}
            {job.copy_index != null
              ? uiText(" · copy {value1}", { value1: String(job.copy_index) })
              : ""}
          </strong>
          <small>
            {place ? place(job, index) : "#" + job.id}
            {job.priority && job.priority !== "normal" && ` · ${knownUiText(job.priority)}`}
            {job.plate_index != null && " · " + uiText("Sliced plate") + " " + job.plate_index}
            {sameModel.has(job.id) && ` · ${job.display_name}`}
          </small>
        </div>
      </div>
      <div className="queue-register-destination">
        <Printer3D className="size-4" />
        <div>
          <strong>
            {job.printer_id
              ? (printers.get(job.printer_id)?.name ??
                uiText("Printer {value1}", { value1: String(job.printer_id) }))
              : uiText("Unassigned")}
          </strong>
          <small className="first-letter:uppercase empty:hidden">
            {[
              job.routing_strategy !== "manual" && knownUiText(job.routing_strategy),
              job.target_group,
            ]
              .filter(Boolean)
              .join(" · ")}
          </small>
        </div>
      </div>
      <QueueJobState
        job={job}
        printer={job.printer_id == null ? undefined : printers.get(job.printer_id)}
      />
      <div
        className={
          job.stock_held ||
          job.hold_reason === RESTORED_FROM_BACKUP ||
          (job.batch_id == null && waitsForStart(job))
            ? "queue-register-actions flex-wrap"
            : "queue-register-actions"
        }
        aria-busy={busy === job.id}
      >
        {actions?.(job, index)}
      </div>
    </div>
  );
  return (
    <Localized>
      <section
        className="space-y-2"
        aria-label={uiText("{value1} print jobs", { value1: String(title) })}
      >
        <div className="queue-register-entries">
          {jobs.length ? (
            <div className="queue-register-columns" aria-hidden="true">
              <span>{uiText("Model")}</span>
              <span>{uiText("Destination")}</span>
              <span>{uiText("Status")}</span>
              <span>{uiText("Actions")}</span>
            </div>
          ) : (
            <EmptyState
              icon={Layers3}
              title={emptyState}
              description={emptyHelp}
              action={emptyAction}
              className="py-10"
            />
          )}
          {groups.map(([key, entries]) =>
            entries[0].job.batch_id == null ? (
              row(entries[0].job, entries[0].index)
            ) : (
              <section key={key} className="border-b border-border last:border-b-0">
                <div className="flex min-h-11 flex-wrap items-center justify-between gap-2 bg-muted/30 px-4 py-1.5">
                  <h4 className="text-sm font-semibold text-foreground">{batchHeading(entries)}</h4>
                  {batchAction?.(entries[0].job)}
                </div>
                {entries.map(({ job, index }) => row(job, index))}
              </section>
            ),
          )}
        </div>
      </section>
    </Localized>
  );
}
