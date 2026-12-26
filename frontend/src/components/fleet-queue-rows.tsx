import { memo } from "react";
import { ArrowDown, ArrowUp, FileBox, Layers3, Pencil, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Localized } from "@/components/ui/localized";
import { Printer3D } from "@/components/ui/printer-3d";
import type { updateFleetJob } from "@/lib/api";
import { dispatchName } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { knownUiText, uiText } from "@/lib/locale";
import { queueHoldLabel, RESTORED_FROM_BACKUP } from "@/lib/queue-holds";
import type { visibleQueue } from "@/lib/queue-lanes";
import type { PrintJobRead } from "@/types";

/** The waiting jobs. Live progress of an active print must not redraw them. */
export const WaitingJobs = memo(function WaitingJobs({
  emptyState,
  emptyAction,
  queue,
  printerNames,
  busy,
  releaseAction,
  stockAction,
  mutate,
  updateJob,
  onEdit,
  onDelete,
}: {
  emptyState: string;
  emptyAction: React.ReactNode;
  queue: ReturnType<typeof visibleQueue>;
  printerNames: Map<number, string>;
  busy: number | null;
  releaseAction: (job: PrintJobRead) => React.ReactNode;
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
      emptyAction={emptyAction}
      title={uiText("Queued")}
      jobs={queue.jobs}
      printerNames={printerNames}
      busy={busy}
      actions={(job, index) => {
        const laneIndex = queue.indices[index];
        const laneSize = queue.sizes[job.priority ?? "normal"];
        const name = { value1: String(job.remote_filename) };
        return (
          <>
            <div className="flex basis-full justify-end empty:hidden">{releaseAction(job)}</div>
            {stockAction(job)}
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={uiText("Move {value1} up", name)}
              disabled={busy === job.id || laneIndex === 0}
              onClick={() => move(job, laneIndex)}
            >
              <ArrowUp className="h-3.5 w-3.5" />
            </Button>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={uiText("Move {value1} down", name)}
              disabled={busy === job.id || laneIndex === laneSize - 1}
              onClick={() => move(job, laneIndex + 2)}
            >
              <ArrowDown className="h-3.5 w-3.5" />
            </Button>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={uiText("Edit {value1}", name)}
              disabled={busy === job.id}
              onClick={() => onEdit(job)}
            >
              <Pencil className="h-3.5 w-3.5" />
            </Button>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={uiText("Delete {value1}", name)}
              disabled={busy === job.id}
              onClick={() => onDelete(job)}
            >
              <Trash2 className="h-3.5 w-3.5" />
            </Button>
          </>
        );
      }}
    />
  );
});

export function QueueSection({
  title,
  emptyState,
  emptyAction,
  jobs,
  printerNames,
  busy,
  actions,
  focusRow,
}: {
  title: string;
  emptyState: string;
  emptyAction: React.ReactNode;
  jobs: PrintJobRead[];
  printerNames: Map<number, string>;
  busy: number | null;
  actions?: (job: PrintJobRead, index: number) => React.ReactNode;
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
  const row = (job: PrintJobRead, index: number) => (
    <div
      key={job.id}
      ref={focusRow}
      tabIndex={focusRow ? -1 : undefined}
      className="queue-register-row"
    >
      <div className="queue-register-name">
        <span className="queue-file-mark">
          <FileBox size={17} />
        </span>
        <div>
          <strong title={job.remote_filename}>
            {dispatchName(job.remote_filename)}
            {job.copy_index != null
              ? uiText(" · copy {value1}", { value1: String(job.copy_index) })
              : ""}
          </strong>
          <small>
            {job.state === "queued"
              ? uiText("Position {value1}", { value1: String(job.queue_position) })
              : "#" + job.id}{" "}
            · {knownUiText(job.priority ?? "normal")}
            {job.plate_index != null && " · " + uiText("Sliced plate") + " " + job.plate_index}
          </small>
        </div>
      </div>
      <div className="queue-register-destination">
        <Printer3D size={15} />
        <div>
          <strong>
            {job.printer_id
              ? (printerNames.get(job.printer_id) ??
                uiText("Printer {value1}", { value1: String(job.printer_id) }))
              : uiText("Unassigned")}
          </strong>
          <small>
            {knownUiText(job.routing_strategy)}
            {job.target_group && " · " + job.target_group}
          </small>
        </div>
      </div>
      <div
        className="queue-register-state"
        data-state={
          job.stock_held ||
          job.hold_reason ||
          job.blocked_reason ||
          job.operator_gate_state === "pending"
            ? "held"
            : job.state
        }
      >
        <strong>
          <i />
          {knownUiText(job.state)}
        </strong>
        {job.stock_held && <small>{uiText("fleet.reservations.held")}</small>}
        {job.hold_reason && <small>{queueHoldLabel(job.hold_reason)}</small>}
        {job.blocked_reason && <small>{knownUiText(job.blocked_reason)}</small>}
        {job.error === "dispatch_outcome_unknown" && (
          <small>{uiText("Print outcome unknown")}</small>
        )}
        {job.feed_assignment?.some((feed) => feed.spool_replaced) && (
          <small>{uiText("Spool replaced")}</small>
        )}
        {job.operator_gate_state === "pending" && <small>{uiText("release needed")}</small>}
        {["printing", "paused"].includes(job.state) && (
          <div className="queue-register-progress">
            <progress aria-label={uiText("Progress")} max={1} value={job.progress} />
            <span>{Math.round(job.progress * 100)}%</span>
          </div>
        )}
      </div>
      <div
        className={
          job.stock_held || job.hold_reason === RESTORED_FROM_BACKUP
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
              <span>{uiText("Revision")}</span>
              <span>{uiText("Destination")}</span>
              <span>{uiText("Status")}</span>
              <span>{uiText("Actions")}</span>
            </div>
          ) : (
            <div className="queue-register-empty">
              <Layers3 size={22} />
              <strong>{emptyState}</strong>
              {emptyAction}
            </div>
          )}
          {groups.map(([key, entries]) =>
            entries[0].job.batch_id == null ? (
              row(entries[0].job, entries[0].index)
            ) : (
              <section key={key} className="border-b border-border last:border-b-0">
                <h4 className="bg-muted/30 px-4 py-3 text-sm font-semibold text-foreground">
                  {uiText("Batch #{value1} · {value2} copies", {
                    value1: String(entries[0].job.batch_id ?? ""),
                    value2: String(entries.length ?? ""),
                  })}
                </h4>
                {entries.map(({ job, index }) => row(job, index))}
              </section>
            ),
          )}
        </div>
      </section>
    </Localized>
  );
}
