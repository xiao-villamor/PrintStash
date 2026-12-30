import { RadioOption } from "@/components/ui/radio-option";
import { printReviewLabel } from "@/features/printers/outcomes";
import { parseApiInstant } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";
import type { ModelPrintJobRead } from "@/types";

import { PrintStateBadge } from "../print-state-badge";
import type { RunChoice } from "./run-choice";

function runTime(run: ModelPrintJobRead): string {
  const started = parseApiInstant(run.started_at);
  const finished = parseApiInstant(run.finished_at);
  const format = new Intl.DateTimeFormat(currentLocale(), {
    dateStyle: "medium",
    timeStyle: "short",
  });
  if (started && finished && started <= finished) return format.formatRange(started, finished);
  return format.format(finished ?? started ?? new Date(run.created_at));
}

function runDetails(run: ModelPrintJobRead): string {
  const spools = run.planned_spools.map((spool) => spool.spool_name ?? `#${spool.spool_id}`);
  return [runTime(run), ...spools].join(" · ");
}

export function RecordedRunField({
  name,
  runs,
  value,
  onChange,
  disabled,
}: {
  name: string;
  runs: readonly ModelPrintJobRead[];
  value: RunChoice | null;
  onChange: (choice: RunChoice) => void;
  disabled: boolean;
}) {
  return (
    <fieldset className="min-w-0" disabled={disabled}>
      <legend className="mb-1.5 text-field font-medium">{uiText("Which print was it?")}</legend>
      <div className="divide-y divide-border rounded-lg border border-border">
        <div className="max-h-60 overflow-y-auto p-1">
          {runs.map((run) => (
            <RadioOption
              key={run.id}
              name={name}
              checked={value === run.id}
              disabled={!run.can_review}
              onChange={() => onChange(run.id)}
            >
              <span className="flex items-start justify-between gap-3">
                <span className="min-w-0">
                  {run.printer_name}
                  {run.plate_index !== null &&
                    ` · ${uiText("Plate {plate}", { plate: run.plate_index })}`}
                  <span className="block text-muted-foreground tabular-nums">
                    {runDetails(run)}
                  </span>
                  {run.review && (
                    <span className="block text-muted-foreground">
                      {printReviewLabel(run.review)}
                    </span>
                  )}
                </span>
                <PrintStateBadge state={run.state} className="shrink-0" />
              </span>
            </RadioOption>
          ))}
        </div>
        <div className="p-1">
          <RadioOption
            name={name}
            checked={value === "unlisted"}
            onChange={() => onChange("unlisted")}
          >
            {uiText("Another print that is not listed")}
          </RadioOption>
        </div>
      </div>
    </fieldset>
  );
}
