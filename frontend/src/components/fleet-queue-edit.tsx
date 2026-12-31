import type { ReactNode } from "react";
import type { QueueEditDraft } from "@/components/fleet-queue-draft";
import { MismatchAdvice } from "@/components/mismatch-advice";
import { Input, inputClasses } from "@/components/ui/input";
import { QueueStartField } from "@/features/printers/start-field";
import type { StartSchedule } from "@/features/printers/start-schedule";
import { knownUiText, uiText } from "@/lib/locale";
import { queueHoldLabel } from "@/lib/queue-holds";
import type {
  CompatibilityPolicy,
  JobPriority,
  PrinterRead,
  PrintJobRead,
  RoutingStrategy,
} from "@/types";

function parseRoutingStrategy(value: string): RoutingStrategy | null {
  return value === "manual" || value === "default" || value === "least_busy" ? value : null;
}

function parseJobPriority(value: string): JobPriority | null {
  return value === "low" || value === "normal" || value === "rush" ? value : null;
}

function parseCompatibilityPolicy(value: string): CompatibilityPolicy | null {
  return value === "safe" || value === "allow_mismatch" ? value : null;
}

function QueueRoutingFields({
  draft,
  destinations,
  assigned,
  onChange,
}: {
  draft: QueueEditDraft;
  destinations: PrinterRead[];
  assigned: PrinterRead | undefined;
  onChange: (draft: QueueEditDraft) => void;
}) {
  const unavailable = destinations.some((printer) => printer.id === assigned?.id)
    ? undefined
    : assigned;
  return (
    <fieldset className="space-y-4 border-t border-border pt-4">
      <legend className="pr-3 text-sm font-semibold">{uiText("Routing")}</legend>
      <label className="field-label">
        {uiText("Routing")}
        <select
          className={inputClasses}
          value={draft.strategy}
          onChange={(event) => {
            const strategy = parseRoutingStrategy(event.target.value);
            if (strategy) onChange({ ...draft, strategy });
          }}
        >
          <option value="manual">{uiText("Choose printer")}</option>
          <option value="default">{uiText("Default printer")}</option>
          <option value="least_busy">{uiText("Least busy")}</option>
        </select>
      </label>
      {draft.strategy === "manual" && (
        <label className="field-label">
          {uiText("Printer")}
          <select
            className={inputClasses}
            aria-label={uiText("Printer")}
            value={draft.printerId}
            onChange={(event) => onChange({ ...draft, printerId: event.target.value })}
          >
            <option value="">{uiText("Choose printer")}</option>
            {unavailable && (
              <option value={unavailable.id} disabled>
                {unavailable.name}
              </option>
            )}
            {destinations.map((printer) => (
              <option key={printer.id} value={printer.id}>
                {printer.name}
              </option>
            ))}
          </select>
          {draft.printerId === String(unavailable?.id) && (
            <span className="block font-normal text-muted-foreground">
              {unavailable?.start_block
                ? knownUiText(unavailable.start_block)
                : uiText("queue.printerTakesNoJobs")}
            </span>
          )}
        </label>
      )}
      <label className="field-label">
        {uiText("Target group")}
        <Input
          value={draft.targetGroup}
          disabled={draft.strategy === "manual"}
          onChange={(event) => onChange({ ...draft, targetGroup: event.target.value })}
          placeholder={uiText("Any group")}
        />
      </label>
    </fieldset>
  );
}

export function QueueEditForm({
  job,
  draft,
  destinations,
  assigned,
  feedFields,
  start,
  startChanged,
  onChange,
}: {
  job: PrintJobRead;
  draft: QueueEditDraft;
  destinations: PrinterRead[];
  assigned: PrinterRead | undefined;
  feedFields: ReactNode;
  start: StartSchedule;
  startChanged: boolean;
  onChange: (draft: QueueEditDraft) => void;
}) {
  const destination =
    draft.strategy === "manual"
      ? destinations.find((printer) => String(printer.id) === draft.printerId)
      : undefined;
  return (
    <div className="space-y-5">
      <dl className="grid grid-cols-[110px_minmax(0,1fr)] gap-4 bg-plate p-4 text-field">
        <dt className="text-muted-foreground">{uiText("Revision")}</dt>
        <dd className="break-all font-medium">{job.display_name}</dd>
      </dl>
      <QueueRoutingFields
        draft={draft}
        destinations={destinations}
        assigned={assigned}
        onChange={onChange}
      />
      {job.hold_reason && <p className="text-sm text-warning">{queueHoldLabel(job.hold_reason)}</p>}
      {feedFields}
      <div className="space-y-2 border-t border-border pt-4">
        <QueueStartField
          draft={draft.start}
          schedule={start}
          onChange={(next) => onChange({ ...draft, start: next })}
        />
        {startChanged && job.batch_id != null && (
          <p className="text-sm text-muted-foreground">{uiText("fleet.start.batch")}</p>
        )}
      </div>
      <fieldset className="space-y-4 border-t border-border pt-4">
        <legend className="pr-3 text-sm font-semibold">{uiText("Queue settings")}</legend>
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="field-label">
            {uiText("Priority")}
            <select
              className={inputClasses}
              value={draft.priority}
              onChange={(event) => {
                const priority = parseJobPriority(event.target.value);
                if (priority) onChange({ ...draft, priority });
              }}
            >
              <option value="low">{uiText("Low")}</option>
              <option value="normal">{uiText("Normal")}</option>
              <option value="rush">{uiText("Rush")}</option>
            </select>
          </label>
          <label className="field-label">
            {uiText("Queue position")}
            <Input
              type="number"
              min={1}
              step={1}
              value={draft.queuePosition}
              onChange={(event) => onChange({ ...draft, queuePosition: event.target.value })}
            />
          </label>
        </div>
        {destination && (
          <MismatchAdvice
            fileId={job.file_id}
            printerId={destination.id}
            plateIndex={job.plate_index ?? null}
          />
        )}
        <label className="field-label">
          {uiText("Material compatibility")}
          <select
            className={inputClasses}
            value={draft.compatibilityPolicy}
            onChange={(event) => {
              const compatibilityPolicy = parseCompatibilityPolicy(event.target.value);
              if (compatibilityPolicy)
                onChange({
                  ...draft,
                  compatibilityPolicy,
                  reselectedOverride: compatibilityPolicy === "allow_mismatch",
                });
            }}
          >
            <option value="safe">{uiText("Require compatible material")}</option>
            <option value="allow_mismatch">{uiText("Allow mismatch")}</option>
          </select>
        </label>
      </fieldset>
    </div>
  );
}
