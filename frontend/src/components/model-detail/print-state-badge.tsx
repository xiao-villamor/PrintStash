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
  const dot = unknown ? undefined : STATE_DOT.get(job.state);
  return (
    <Badge variant="outline" className={`gap-1.5 text-sm ${className}`}>
      <span
        aria-hidden
        className={`size-2 shrink-0 rounded-full ${dot ?? "bg-muted-foreground"}`}
      />
      {unknown ? uiText("Print outcome unknown") : stateLabel(job.state)}
    </Badge>
  );
}
