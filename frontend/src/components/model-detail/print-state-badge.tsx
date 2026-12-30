import { Badge } from "@/components/ui/badge";
import { uiText } from "@/lib/locale";
import type { PrintJobState } from "@/types";

import { PRINT_JOB_PRESENTATION } from "./presentation";

const STATE_DOT = new Map<PrintJobState, string>([
  ["completed", "bg-success"],
  ["failed", "bg-destructive"],
  ["cancelled", "bg-warning"],
]);

/** The state colour alone; the word beside it carries the meaning. */
export function PrintStateDot({ state }: { state: PrintJobState }) {
  return (
    <span
      aria-hidden
      className={`size-2 shrink-0 rounded-full ${STATE_DOT.get(state) ?? "bg-muted-foreground"}`}
    />
  );
}

export function PrintStateBadge({
  state,
  className = "",
}: {
  state: PrintJobState;
  className?: string;
}) {
  return (
    <Badge variant="outline" className={`gap-1.5 text-sm ${className}`}>
      <PrintStateDot state={state} />
      {state === "completed" ? uiText("Success") : PRINT_JOB_PRESENTATION[state].label}
    </Badge>
  );
}
