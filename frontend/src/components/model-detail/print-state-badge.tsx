import { Badge } from "@/components/ui/badge";
import { uiText } from "@/lib/locale";
import { hasUnknownOutcome } from "@/lib/print-outcome";
import type { ModelPrintJobRead, PrintJobState } from "@/types";

import { PRINT_JOB_PRESENTATION } from "./presentation";

const STATE_DOT = new Map<PrintJobState, string>([
  ["completed", "bg-success"],
  ["failed", "bg-destructive"],
  ["cancelled", "bg-warning"],
]);

/** The state colour alone; the word beside it carries the meaning. */
export function PrintStateDot({ state }: { state: PrintJobState | "unknown" }) {
  return (
    <span
      aria-hidden
      className={`size-2 shrink-0 rounded-full ${(state !== "unknown" && STATE_DOT.get(state)) || "bg-muted-foreground"}`}
    />
  );
}

function stateLabel(state: PrintJobState): string {
  return state === "completed" ? uiText("Success") : PRINT_JOB_PRESENTATION[state].label;
}

export function PrintStateBadge({
  job,
  className = "",
}: {
  job: Pick<ModelPrintJobRead, "state" | "error">;
  className?: string;
}) {
  const unknown = hasUnknownOutcome(job);
  return (
    <Badge variant="outline" className={`gap-1.5 text-sm ${className}`}>
      <PrintStateDot state={unknown ? "unknown" : job.state} />
      {unknown ? uiText("Print outcome unknown") : stateLabel(job.state)}
    </Badge>
  );
}
